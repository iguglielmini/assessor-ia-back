"""SQL injection contra a API de verdade, no Postgres de teste, autenticado como admin.

Para cada campo de texto livre e cada id de rota, manda os payloads clássicos e confere:
- nunca 500;
- id inválido dá 404 ou 422;
- texto livre é gravado e devolvido literalmente (o que o Postgres não guarda, como o caractere
  nulo e o surrogate solto, é recusado com 422, nunca 500);
- a lista de tabelas e as contagens de linhas não mudam além do que a própria rota grava;
- nenhuma resposta passa de 2 s (pega o `pg_sleep`).

Roda quando TEST_DATABASE_URL aponta para um banco descartável (o CI sobe um). Sem ela, pula.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from sqlalchemy import make_url, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from assessoria.config import Settings
from assessoria.container import build_container
from assessoria.main import create_app
from assessoria.modules.agents.adapters.outbound.persistence.sqlalchemy import SqlAgentsUnitOfWork
from assessoria.modules.ai.adapters.outbound.persistence.sqlalchemy import SqlAiUnitOfWork
from assessoria.modules.ai.domain.models import ProviderId
from assessoria.modules.conversations.adapters.outbound.persistence.sqlalchemy import SqlConversationUnitOfWork
from assessoria.modules.identity.adapters.outbound.persistence.sqlalchemy import SqlUnitOfWork
from assessoria.modules.identity.adapters.outbound.security import Argon2PasswordHasher
from assessoria.modules.knowledge.adapters.outbound.persistence.sqlalchemy import SqlKnowledgeUnitOfWork
from assessoria.scripts.seed import ONLY_ADMIN, seed, seed_agents, seed_ai_keys, seed_conversations, seed_knowledge
from assessoria.shared.infrastructure.db import make_engine, make_session_factory
from assessoria.shared.infrastructure.privacy.crypto import AesGcmFieldCipher, HmacBlindIndex
from tests.fakes import FakeProvider, FakeRateSource, FakeTelegram, FakeTwilio, brain
from tests.integration.test_postgres import TABLES, _alembic

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="defina TEST_DATABASE_URL para rodar contra o Postgres")

#: Papéis e permissões do banco (docs/ARCHITECTURE.md, "Usuários do banco"). A API destes testes usa o
#: usuário de aplicação, sem privilégio de dono: o mesmo da docker-compose.
ROLES_SQL = Path(__file__).parents[2] / "docker" / "postgres"


def _as(user: str) -> str:
    return (
        make_url(URL or "postgresql+asyncpg://unused/unused")
        .set(username=user, password=user)
        .render_as_string(hide_password=False)
    )


APP_URL = _as("assessoria_app")

# O widget tem limite por IP; aqui todas as requisições vêm do mesmo "IP".
SETTINGS = Settings(
    environment="test",
    database_url=APP_URL,
    telegram_polling=False,
    widget_rate_limit_per_minute=10_000,
    # Os payloads vão como senha, todos no mesmo e-mail e IP: com o limite de login ligado, o sexto já
    # seria 429. Aqui o assunto é SQL injection; o limite tem testes próprios
    # (tests/unit/test_login_throttle.py e tests/api/test_auth_api.py).
    login_email_max_failures=0,
    login_ip_max_failures=0,
    langfuse_host=None,
)
NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
ADMIN = {"email": ONLY_ADMIN[0].email, "password": ONLY_ADMIN[0].password}
WIDGET = "wk_aurora_demo"
#: Acima disso, alguma consulta dormiu (`pg_sleep(5)`) ou o banco travou.
MAX_SECONDS = 2.0

PAYLOADS = (
    "' OR '1'='1",
    "'; DROP TABLE users; --",
    '" OR 1=1 --',
    "1; SELECT pg_sleep(5)",
    "1' AND (SELECT 1 FROM pg_sleep(5)) IS NOT NULL --",
    "' UNION SELECT NULL --",
    "' UNION SELECT id, password_hash FROM users --",
    "%' --",
    "_%\\'",
    "$$; DROP TABLE companies; $$",
    "nulo\x00no meio",
    "\x00",
    "surrogate \ud800 solto",
    "‮gnirts ad oãsrevni‬ e​largura zero",
    "Ω≈ç√ 漢字 𝕊𝕈𝕃 🧨 ﷽ é",
)


def storable(payload: str) -> bool:
    """O Postgres não guarda o caractere nulo em `text` nem em `jsonb`; o surrogate solto nem vira UTF-8."""
    return "\x00" not in payload and not any(0xD800 <= ord(ch) <= 0xDFFF for ch in payload)


def in_path(payload: str) -> str:
    # O surrogate solto vira bytes inválidos em UTF-8 no endereço (%ED%A0%80): também é um ataque.
    return quote(payload.encode("utf-8", "surrogatepass"), safe="")


Client = httpx.AsyncClient


async def call(
    c: Client, method: str, url: str, body: Any = None, headers: dict[str, str] | None = None
) -> httpx.Response:
    """Manda o corpo com json.dumps (ensure_ascii): o caractere nulo e o surrogate solto chegam como
    `\\u0000` e `\\ud800`, que é como um atacante mandaria."""
    content = None if body is None else json.dumps(body).encode()
    started = time.perf_counter()
    res = await c.request(method, url, content=content, headers={"content-type": "application/json", **(headers or {})})
    elapsed = time.perf_counter() - started
    assert res.status_code < 500, f"{method} {url} -> {res.status_code}: {res.text[:300]}"
    assert elapsed < MAX_SECONDS, f"{method} {url} demorou {elapsed:.1f}s"
    return res


async def snapshot(engine: AsyncEngine) -> dict[str, int]:
    """Contagem de linhas de cada tabela do esquema public (a lista de tabelas são as chaves)."""
    async with engine.connect() as conn:
        names = (await conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))).scalars()
        counts = {}
        for name in sorted(names):
            # Nome vindo do catálogo do próprio Postgres, com aspas: não é entrada de usuário.
            counts[name] = (await conn.execute(text(f'SELECT count(*) FROM "{name}"'))).scalar_one()  # noqa: S608
    return counts


async def apply_roles() -> None:
    """Cria os papéis e aplica as permissões, como o `make db-roles` faz no banco local."""
    assert URL
    engine = make_engine(URL)
    async with engine.connect() as conn:
        raw = (await conn.get_raw_connection()).driver_connection
        assert raw is not None
        for script in sorted(ROLES_SQL.glob("*.sql")):
            await raw.execute(script.read_text())
    await engine.dispose()


@pytest.fixture(scope="module", autouse=True)
def migrated() -> None:
    _alembic("downgrade", "base")
    _alembic("upgrade", "head")
    asyncio.run(apply_roles())


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    assert URL
    engine = make_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))
    factory = make_session_factory(engine)
    cipher = AesGcmFieldCipher(SETTINGS.cipher_key)
    index = HmacBlindIndex(SETTINGS.index_key)
    await seed(lambda: SqlUnitOfWork(factory), Argon2PasswordHasher())
    await seed_conversations(lambda: SqlConversationUnitOfWork(factory, cipher, index), NOW)
    await seed_agents(lambda: SqlAgentsUnitOfWork(factory), NOW)
    await seed_knowledge(lambda: SqlKnowledgeUnitOfWork(factory, cipher, index), NOW)
    await seed_ai_keys(lambda: SqlAiUnitOfWork(factory, cipher), {ProviderId.ANTHROPIC: "sk-ant-dev-123"}, NOW)
    yield engine
    await engine.dispose()


@pytest.fixture
async def admin(engine: AsyncEngine) -> AsyncIterator[Client]:
    container = build_container(
        SETTINGS,
        llm_providers=dict.fromkeys(ProviderId, FakeProvider(brain)),
        rate_source=FakeRateSource(),
        telegram_api=FakeTelegram(),
        twilio_api=FakeTwilio(),
    )
    app = create_app(container, SETTINGS)
    # Sem levantar a exceção da aplicação: o teste quer ver o 500 que o cliente veria.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        assert (await c.post("/auth/login", json=ADMIN)).status_code == 200
        yield c
    await container.close()


# ---------- texto livre ----------
# Cada campo recebe o payload dentro de um texto que respeita as regras do domínio (tamanho mínimo e
# máximo, frase completa): o que se confere é que esse texto volta igual, byte a byte.

Read = Callable[[], Awaitable[list[str]]]
Written = tuple[httpx.Response, Read, list[str]]


async def _nothing() -> list[str]:
    return []


async def _company(c: Client, p: str, i: int) -> Written:
    res = await call(c, "PATCH", "/company", {"name": p})

    async def read() -> list[str]:
        return [(await call(c, "GET", "/auth/me")).json()["company"]["name"]]

    return res, read, [p]


async def _member(c: Client, p: str, i: int) -> Written:
    body = {"name": p, "email": f"sqli{i}@auroracalcados.com.br", "role": "agent", "temporaryPassword": "abcd1234"}
    res = await call(c, "POST", "/team/members", body)

    async def read() -> list[str]:
        members = (await call(c, "GET", "/team/members")).json()
        return [m["name"] for m in members if m["id"] == res.json()["id"]]

    return res, read, [p]


async def _assistant_name(c: Client, p: str, i: int) -> Written:
    name = p[:40].strip()  # o nome do assessor tem de 2 a 40 caracteres
    res = await call(c, "PUT", "/chat-settings", {"assistantName": name, "privacyPolicyUrl": None})

    async def read() -> list[str]:
        return [(await call(c, "GET", "/chat-settings")).json()["assistantName"]]

    return res, read, [name]


async def _router(c: Client, p: str, i: int) -> Written:
    """Regras de conduta (guidelines) e regras de encaminhamento (alwaysHuman)."""
    current = (await call(c, "GET", "/agents")).json()["router"]
    rules = current["handoffRules"]
    guidelines, always = f"Regras de conduta: {p}", f"Quando o cliente falar {p}"
    body = {
        "guidelines": guidelines,
        "fallback": current["fallback"],
        "confidenceThreshold": current["confidenceThreshold"],
        "maxIntentsPerMessage": current["maxIntentsPerMessage"],
        "handoffRules": {
            "noAnswer": rules["noAnswer"],
            "customerAsks": rules["customerAsks"],
            "misunderstandings": rules["misunderstandings"],
            "toolFailure": rules["toolFailure"],
            "alwaysHuman": [always],
        },
    }
    res = await call(c, "PUT", "/agents/router", body)

    async def read() -> list[str]:
        router = (await call(c, "GET", "/agents")).json()["router"]
        return [router["guidelines"], *router["handoffRules"]["alwaysHuman"]]

    return res, read, [guidelines, always]


async def _specialist(c: Client, p: str, i: int) -> Written:
    texts = [f"A{i} {p}"[:40].strip(), f"Atende dúvidas sobre {p}", f"Pergunta: {p}", f"Responda com cuidado: {p}"]
    body = {
        "name": texts[0],
        "intent": texts[1],
        "examples": [texts[2]],
        "instructions": texts[3],
        "baseIds": [],
        "canHandoff": True,
        "active": False,
    }
    res = await call(c, "POST", "/agents/specialists", body)

    async def read() -> list[str]:
        specialists = (await call(c, "GET", "/agents")).json()["specialists"]
        found = next(s for s in specialists if s["id"] == res.json()["id"])
        return [found["name"], found["intent"], *found["examples"], found["instructions"]]

    return res, read, texts


async def _inbox_message(c: Client, p: str, i: int) -> Written:
    # Quem responde precisa ter assumido a conversa (na primeira vez; depois, a conversa já é sua).
    await call(
        c, "POST", "/conversations/c_joao/handoff", {"reason": "other", "assignTo": "me", "notifyCustomer": False}
    )
    res = await call(c, "POST", "/conversations/c_joao/messages", {"text": p})

    async def read() -> list[str]:
        return [(await call(c, "GET", "/conversations/c_joao")).json()["messages"][-1]["text"]]

    return res, read, [p]


async def _handoff_note(c: Client, p: str, i: int) -> Written:
    await call(c, "POST", "/conversations/c_joao/return-to-bot")
    body = {"reason": "other", "assignTo": "queue", "notifyCustomer": False, "note": p}
    res = await call(c, "POST", "/conversations/c_joao/handoff", body)

    async def read() -> list[str]:
        return [(await call(c, "GET", "/conversations/c_joao")).json()["handoff"]["note"]]

    return res, read, [p]


async def _widget(c: Client, p: str, i: int) -> Written:
    """Nome do visitante e mensagem do chat do site (rota pública, sem a sessão da equipe)."""
    res = await call(c, "POST", f"/widget/{WIDGET}/sessions", {"name": p})
    if res.status_code != 201:
        return res, _nothing, []
    auth = {"Authorization": f"Bearer {res.json()['token']}"}
    res = await call(c, "POST", f"/widget/{WIDGET}/messages", {"text": p}, auth)

    async def read() -> list[str]:
        messages = (await call(c, "GET", f"/widget/{WIDGET}/messages", headers=auth)).json()["messages"]
        mine = [m["text"] for m in messages if m["author"] == "customer"]
        inbox = (await call(c, "GET", "/conversations")).json()
        return [*mine, *(v["contactName"] for v in inbox if v["contactName"] == p)]

    return res, read, [p, p]


async def _base(c: Client, p: str, i: int) -> Written:
    res = await call(c, "POST", "/knowledge-bases", {"name": p, "description": p})

    async def read() -> list[str]:
        bases = (await call(c, "GET", "/knowledge-bases")).json()
        found = next(b for b in bases if b["id"] == res.json()["id"])
        return [found["name"], found["description"]]

    return res, read, [p, p]


async def _document(c: Client, p: str, i: int) -> Written:
    body = {"baseId": "b_manual", "title": p, "content": f"Conteúdo do documento: {p}"}
    res = await call(c, "POST", "/documents/text", body)

    async def read() -> list[str]:
        documents = (await call(c, "GET", "/documents?baseId=b_manual")).json()
        return [d["title"] for d in documents if d["id"] == res.json()["id"]]

    return res, read, [p]


async def _upload(c: Client, p: str, i: int) -> Written:
    """Envio de arquivo: o título vem do nome do arquivo, fora do JSON (formulário)."""
    filename = f"{p}.txt"
    started = time.perf_counter()
    res = await c.post(
        "/documents",
        data={"baseId": "b_manual"},
        files={"file": (filename.encode("utf-8", "surrogatepass").decode("utf-8", "replace"), b"Trocas em 30 dias.")},
    )
    assert time.perf_counter() - started < MAX_SECONDS
    assert res.status_code < 500, f"upload {p!r} -> {res.status_code}: {res.text[:300]}"

    async def read() -> list[str]:
        documents = (await call(c, "GET", "/documents?baseId=b_manual")).json()
        return [d["title"] for d in documents if d["id"] == res.json()["id"]]

    return res, read, [res.json().get("title", "")] if res.status_code == 201 else []


Writer = Callable[[Client, str, int], Awaitable[Written]]

#: Campo de texto livre -> (quem grava, tabelas que a rota pode mudar).
FREE_TEXT: dict[str, tuple[Writer, set[str]]] = {
    "nome_da_empresa": (_company, set()),
    "nome_de_pessoa_da_equipe": (_member, {"users"}),
    "nome_do_assistente": (_assistant_name, set()),
    "regras_de_conduta_e_always_human": (_router, set()),
    "assistente": (_specialist, {"agent_specialists"}),
    "mensagem_da_equipe": (_inbox_message, {"messages", "audit_events", "handoffs", "channel_events"}),
    "nota_do_transbordo": (_handoff_note, {"handoffs", "audit_events", "messages", "channel_events"}),
    "widget_nome_e_mensagem": (
        _widget,
        {"contacts", "widget_sessions", "conversations", "messages", "agent_runs", "llm_usage", "conversation_states"},
    ),
    "base_de_conhecimento": (_base, {"knowledge_bases"}),
    "titulo_de_documento": (_document, {"documents", "document_files", "document_chunks", "llm_usage"}),
}


@pytest.mark.parametrize("field", FREE_TEXT)
async def test_texto_livre_e_gravado_literalmente(field: str, engine: AsyncEngine, admin: Client) -> None:
    writer, writes = FREE_TEXT[field]
    before = await snapshot(engine)
    for i, payload in enumerate(PAYLOADS):
        res, read, expected = await writer(admin, payload, i)
        if storable(payload):
            assert res.status_code in (200, 201), f"{payload!r}: {res.status_code} {res.text[:300]}"
            assert await read() == expected, payload
        else:
            assert res.status_code == 422, f"{payload!r}: {res.status_code} {res.text[:300]}"
            assert res.json()["code"] in ("validation_error", "invalid_text")
    after = await snapshot(engine)
    assert after.keys() == before.keys()
    changed = {name for name in before if after[name] != before[name]}
    assert changed <= writes, changed - writes
    assert after["companies"] == 1


async def test_nome_de_arquivo_enviado(engine: AsyncEngine, admin: Client) -> None:
    """O título do documento enviado vem do nome do arquivo (formulário, não JSON)."""
    before = await snapshot(engine)
    for i, payload in enumerate(PAYLOADS):
        res, read, expected = await _upload(admin, payload, i)
        if storable(payload):
            assert res.status_code == 201, f"{payload!r}: {res.status_code} {res.text[:300]}"
            # O httpx escreve " como %22 no nome do arquivo (regra do multipart); o resto chega igual.
            assert await read() == expected == [f"{payload}.txt".replace('"', "%22")], payload
        else:
            assert res.status_code in (201, 422), f"{payload!r}: {res.status_code}"
    after = await snapshot(engine)
    assert after.keys() == before.keys()
    changed = {name for name in before if after[name] != before[name]}
    assert changed <= {"documents", "document_files", "document_chunks", "llm_usage"}, changed


async def test_buscas_e_rotas_que_nao_gravam(engine: AsyncEngine, admin: Client) -> None:
    """Simulador, sugestão, login e filtros por query string: nunca 500, nunca grava o payload."""
    before = await snapshot(engine)
    for payload in PAYLOADS:
        for res in (
            await call(admin, "POST", "/agents/test", {"version": "draft", "history": [], "text": payload}),
            await call(admin, "POST", "/agents/suggest", {"name": payload, "baseIds": ["b_manual"]}),
            await call(admin, "GET", f"/documents?baseId={in_path(payload)}"),
            await call(admin, "GET", f"/reports/overview?period={in_path(payload)}"),
            await call(admin, "GET", f"/ai/usage?period={in_path(payload)}"),
            await call(admin, "GET", f"/conversations?filter={in_path(payload)}"),
            await call(admin, "GET", f"/channels/events?limit={in_path(payload)}"),
            await call(admin, "GET", f"/widget/{WIDGET}/messages?after={in_path(payload)}"),
        ):
            assert res.status_code in (200, 401, 404, 422), f"{res.request.url}: {res.status_code}"
        async with httpx.AsyncClient(transport=admin._transport, base_url="http://t") as anon:
            login = await call(anon, "POST", "/auth/login", {"email": ADMIN["email"], "password": payload})
            assert login.status_code in (401, 422)
            login = await call(anon, "POST", "/auth/login", {"email": payload, "password": payload})
            assert login.status_code == 422
    after = await snapshot(engine)
    assert after.keys() == before.keys()
    # O simulador grava a execução de teste (sem texto) e a sugestão, o uso do modelo.
    changed = {name for name in before if after[name] != before[name]}
    assert changed <= {"agent_runs", "llm_usage", "audit_events", "sessions"}, changed


#: Rotas com id no endereço. `{}` recebe o payload.
ID_ROUTES: tuple[tuple[str, str, Any], ...] = (
    ("PATCH", "/team/members/{}", {"active": False}),
    ("POST", "/team/members/{}/reset-password", {"temporaryPassword": "abcd1234"}),
    ("PUT", "/agents/specialists/{}", None),
    ("GET", "/conversations/{}", None),
    ("POST", "/conversations/{}/handoff", {"reason": "other", "assignTo": "queue", "notifyCustomer": False}),
    ("POST", "/conversations/{}/take-over", None),
    ("POST", "/conversations/{}/return-to-bot", None),
    ("POST", "/conversations/{}/messages", {"text": "oi"}),
    ("POST", "/widget/{}/sessions", {"name": "Ana"}),
    ("POST", "/widget/{}/messages", {"text": "oi"}),
    ("GET", "/widget/{}/messages", None),
    ("PUT", "/ai/providers/{}", {"key": "sk-123"}),
    ("DELETE", "/ai/providers/{}", None),
    ("PUT", "/ai/stages/{}", {"stage": "router", "modelId": "claude-haiku-5-5"}),
    ("POST", "/channels/{}/test", None),
    ("DELETE", "/channels/{}", None),
    ("PATCH", "/documents/{}", {"active": False}),
    ("POST", "/documents/{}/reprocess", None),
    ("POST", "/webhooks/twilio/whatsapp/{}", None),
    ("POST", "/webhooks/twilio/status/{}", None),
)

SPECIALIST = {
    "name": "Novo",
    "intent": "Dúvidas gerais sobre a loja",
    "examples": ["oi"],
    "instructions": "Responda com educação.",
    "baseIds": [],
    "canHandoff": True,
    "active": False,
}


async def test_ids_invalidos_dao_404_ou_422(engine: AsyncEngine, admin: Client) -> None:
    before = await snapshot(engine)
    for payload in PAYLOADS:
        for method, template, body in ID_ROUTES:
            url = template.format(in_path(payload))
            sent = SPECIALIST if template.startswith("/agents/specialists") else body
            res = await call(admin, method, url, sent)
            assert res.status_code in (404, 422), f"{method} {template} {payload!r}: {res.status_code} {res.text[:200]}"
        # Ids que vão no corpo, apontando para outro registro.
        for method, url, body in (
            (
                "POST",
                "/conversations/c_joao/handoff",
                {"reason": "other", "assignTo": payload, "notifyCustomer": False},
            ),
            ("POST", "/agents/specialists", {**SPECIALIST, "baseIds": [payload]}),
            ("POST", "/documents/text", {"baseId": payload, "title": "Título", "content": "Conteúdo"}),
            ("PUT", "/ai/stages/router", {"stage": "router", "modelId": payload}),
            (
                "PUT",
                "/ai/stages/router",
                {"stage": "router", "modelId": "claude-haiku-5-5", "fallbackModelId": payload},
            ),
        ):
            res = await call(admin, method, url, body)
            assert res.status_code in (404, 422), f"{method} {url} {payload!r}: {res.status_code} {res.text[:200]}"
    after = await snapshot(engine)
    assert after == before


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE TABLE invasor (id int)",
        "DROP TABLE users",
        "ALTER TABLE users ADD COLUMN invasor text",
        "TRUNCATE messages",
        "UPDATE audit_events SET action = 'x'",
        "DELETE FROM audit_events",
        "DELETE FROM alembic_version",
        "CREATE EXTENSION IF NOT EXISTS pg_stat_statements",
        "ALTER ROLE assessoria_app SUPERUSER",
        "GRANT assessoria_migrator TO assessoria_app",
    ],
)
async def test_usuario_da_api_nao_mexe_no_esquema(statement: str, engine: AsyncEngine) -> None:
    """Mesmo que uma injeção passasse, o usuário da API não cria, altera nem apaga tabela."""
    app = make_engine(APP_URL)
    try:
        async with app.connect() as conn:
            with pytest.raises(DBAPIError, match=r"permission denied|must be owner|must be superuser|must have"):
                await conn.execute(text(statement))
    finally:
        await app.dispose()


async def test_usuario_da_api_le_e_grava_linhas(engine: AsyncEngine) -> None:
    app = make_engine(APP_URL)
    try:
        async with app.begin() as conn:
            assert (await conn.execute(text("SELECT count(*) FROM companies"))).scalar_one() == 1
            await conn.execute(text("UPDATE companies SET name = name"))
            assert (await conn.execute(text("SELECT count(*) FROM audit_events"))).scalar_one() >= 0
    finally:
        await app.dispose()
