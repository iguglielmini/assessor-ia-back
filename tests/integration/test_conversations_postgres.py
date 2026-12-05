"""Conversas no Postgres de verdade: dado pessoal cifrado em repouso, índice cego, auditoria só de
inserção e o fluxo completo do widget até a caixa da equipe.

Roda quando TEST_DATABASE_URL aponta para um banco descartável (o CI sobe um). Sem ela, pula.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from assessoria.config import Settings
from assessoria.container import build_container
from assessoria.main import create_app
from assessoria.modules.conversations.adapters.outbound.persistence.sqlalchemy import SqlConversationUnitOfWork
from assessoria.modules.conversations.application.ports import InboxQuery
from assessoria.modules.conversations.domain.models import Channel, Mode
from assessoria.modules.identity.adapters.outbound.persistence.sqlalchemy import SqlUnitOfWork
from assessoria.modules.identity.adapters.outbound.security import Argon2PasswordHasher
from assessoria.scripts.seed import seed, seed_conversations
from assessoria.shared.domain.memory import ConversationState, Product, StateUpdate, Topic, apply, with_order
from assessoria.shared.domain.privacy import AuditAction, AuditEvent
from assessoria.shared.infrastructure.db import make_engine, make_session_factory
from assessoria.shared.infrastructure.privacy.audit import SqlAuditLog
from assessoria.shared.infrastructure.privacy.crypto import AesGcmFieldCipher, HmacBlindIndex
from tests.fakes import FakeRateSource

from .test_postgres import TABLES, _alembic

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="defina TEST_DATABASE_URL para rodar contra o Postgres")

SETTINGS = Settings(environment="test", database_url=URL or "postgresql+asyncpg://unused/unused")
CIPHER = AesGcmFieldCipher(SETTINGS.cipher_key)
INDEX = HmacBlindIndex(SETTINGS.index_key)


@pytest.fixture(scope="module", autouse=True)
def migrated() -> None:
    _alembic("downgrade", "base")
    _alembic("upgrade", "head")


@dataclass
class Db:
    engine: AsyncEngine
    sessions: async_sessionmaker[AsyncSession]

    def uow(self) -> SqlConversationUnitOfWork:
        return SqlConversationUnitOfWork(self.sessions, CIPHER, INDEX)

    async def all(self, sql: str) -> str:
        """Tudo o que uma consulta crua devolve, como texto (o que alguém com acesso ao banco veria)."""
        async with self.engine.connect() as conn:
            return repr((await conn.execute(text(sql))).all())


@pytest.fixture
async def db() -> AsyncIterator[Db]:
    assert URL
    engine = make_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))
    sessions = make_session_factory(engine)
    await seed(lambda: SqlUnitOfWork(sessions), Argon2PasswordHasher())
    database = Db(engine, sessions)
    await seed_conversations(database.uow)
    yield database
    await engine.dispose()


async def test_dado_pessoal_nao_fica_em_claro(db: Db) -> None:
    dump = " ".join(
        [
            await db.all("SELECT * FROM contacts"),
            await db.all("SELECT * FROM messages"),
            await db.all("SELECT * FROM handoffs"),
        ]
    )
    for secret in ("Larissa", "5583999884471", "4471", "@joaopedro", "sola descolando", "pedido 1187", "ferramenta"):
        assert secret not in dump
    assert "v1:" in dump

    async with db.uow() as uow:
        larissa = await uow.contacts.get("ct_larissa")
        assert larissa is not None and larissa.name == "Larissa Costa" and larissa.handle == "+5583999884471"
        thread = await uow.messages.thread("c_larissa")
        assert thread[0].text.startswith("Oi! Comprei a sandália Brisa 37")
        latest = await uow.handoffs.latest_for(["c_larissa", "c_rafael"])
        assert latest["c_larissa"].note == "O agente não tem ferramenta para consultar pedidos."
        assert latest["c_rafael"].note is None


async def test_estado_da_conversa_cifrado_e_preso_a_conversa(db: Db) -> None:
    """Memória da conversa: o estado inteiro fica num campo cifrado, amarrado à conversa dele."""
    now = datetime.now(UTC)
    learned = StateUpdate(
        Topic("a_vendas", "Vendas"), Product("Trilha Pro", (("cor", "grafite"),)), promises=("ligar",)
    )
    state = with_order(apply(None, learned, now), "784512", now)
    async with db.uow() as uow:
        assert await uow.states.get("c_joao") is None
        await uow.states.save("c_aurora", "c_joao", state)
        await uow.commit()
    async with db.uow() as uow:
        assert await uow.states.get("c_joao") == state
        # Gravar de novo substitui (uma linha por conversa).
        newer = with_order(state, "990011", now)
        await uow.states.save("c_aurora", "c_joao", newer)
        await uow.states.save("c_aurora", "c_rafael", ConversationState())
        await uow.commit()
    async with db.uow() as uow:
        assert await uow.states.get("c_joao") == newer
        assert await uow.states.get("c_rafael") == ConversationState()
    dump = await db.all("SELECT * FROM conversation_states")
    for secret in ("784512", "990011", "Trilha", "grafite", "ligar"):
        assert secret not in dump
    async with db.engine.begin() as conn:
        # Copiar o estado de uma conversa para outra não funciona: a cifra amarra o valor à conversa.
        await conn.execute(
            text(
                "UPDATE conversation_states SET data_enc = (SELECT data_enc FROM conversation_states "
                "WHERE conversation_id = 'c_joao') WHERE conversation_id = 'c_rafael'"
            )
        )
    async with db.uow() as uow:
        with pytest.raises(Exception, match="decifrar"):
            await uow.states.get("c_rafael")


async def test_acha_o_contato_pelo_indice_cego(db: Db) -> None:
    async with db.uow() as uow:
        # O mesmo telefone escrito de outro jeito cai no mesmo índice.
        found = await uow.contacts.find("c_aurora", Channel.WHATSAPP, "+55 (83) 99988-4471")
        assert found is not None and found.id == "ct_larissa"
        assert await uow.contacts.find("c_aurora", Channel.TELEGRAM, "+5583999884471") is None
        assert await uow.contacts.find("c_aurora", Channel.TELEGRAM, "@JoaoPedro") is not None
        assert await uow.contacts.get_many([]) == {}
        assert await uow.contacts.get("ct_nada") is None
    rows = await db.all("SELECT handle_index FROM contacts")
    assert all(len(h) == 64 for h in rows.split("'")[1::2])


async def test_texto_cifrado_nao_troca_de_linha(db: Db) -> None:
    async with db.engine.begin() as conn:
        # Alguém com acesso ao banco copia o texto cifrado de uma mensagem para outra.
        await conn.execute(
            text(
                "UPDATE messages SET text_enc = (SELECT text_enc FROM messages WHERE conversation_id = 'c_joao' "
                "ORDER BY created_at LIMIT 1) WHERE conversation_id = 'c_rafael'"
            )
        )
    async with db.uow() as uow:
        with pytest.raises(Exception, match="decifrar"):
            await uow.messages.thread("c_rafael")


async def test_repositorios(db: Db) -> None:
    now = datetime.now(UTC)
    async with db.uow() as uow:
        assert (await uow.chat_settings.get("c_aurora")) is not None
        assert (await uow.chat_settings.get_by_widget_key("wk_nada")) is None
        everything = await uow.conversations.list(InboxQuery("c_aurora"))
        assert [c.id for c in everything] == ["c_joao", "c_larissa", "c_rafael"]
        assert [c.id for c in await uow.conversations.list(InboxQuery("c_aurora", mode=Mode.QUEUE))] == ["c_larissa"]
        mine = InboxQuery("c_aurora", assignee_id="u_carlos")
        assert [c.id for c in await uow.conversations.list(mine)] == ["c_rafael"]
        visible = InboxQuery("c_aurora", queue_or_assignee="u_carlos")
        assert {c.id for c in await uow.conversations.list(visible)} == {"c_larissa", "c_rafael"}
        assert [c.id for c in await uow.conversations.assigned_to("c_aurora", "u_carlos")] == ["c_rafael"]
        assert (await uow.conversations.open_for_contact("ct_joao")) is not None
        assert await uow.messages.last_for([]) == {} and await uow.handoffs.latest_for([]) == {}
        last = await uow.messages.last_for(["c_joao", "c_rafael"])
        assert last["c_rafael"].author_name == "Carlos Nunes"

        contact = await uow.contacts.get("ct_joao")
        assert contact is not None
        await uow.contacts.save(replace(contact, name="João P."))
        joao = await uow.conversations.get("c_joao")
        assert joao is not None
        await uow.conversations.save(joao.with_changes(mode=Mode.CLOSED, last_message_at=now + timedelta(hours=1)))
        await uow.commit()

    async with db.uow() as uow:
        renamed = await uow.contacts.get("ct_joao")
        assert renamed is not None and renamed.name == "João P."
        assert (await uow.conversations.open_for_contact("ct_joao")) is None
        assert await uow.widget_sessions.get_by_token_hash("nada") is None
        # Sem commit, nada é gravado.
        larissa = await uow.conversations.get("c_larissa")
        assert larissa is not None
        await uow.conversations.save(larissa.with_changes(mode=Mode.BOT))
    async with db.uow() as uow:
        again = await uow.conversations.get("c_larissa")
        assert again is not None and again.mode is Mode.QUEUE


async def test_auditoria_so_aceita_insercao(db: Db) -> None:
    audit = SqlAuditLog(db.sessions)
    at = datetime.now(UTC)
    event = AuditEvent(
        "a_1",
        "c_aurora",
        "u_marina",
        AuditAction.CONVERSATION_VIEWED,
        "conversation",
        "c_joao",
        "ct_joao",
        "atendimento",
        at,
    )
    await audit.record(event)
    last = await audit.last_at(
        company_id="c_aurora", actor_user_id="u_marina", action=AuditAction.CONVERSATION_VIEWED, subject_id="c_joao"
    )
    assert last is not None and abs((last - at).total_seconds()) < 0.001
    assert (
        await audit.last_at(
            company_id="c_aurora", actor_user_id="u_bianca", action=AuditAction.CONVERSATION_VIEWED, subject_id="c_joao"
        )
        is None
    )
    for sql in ("UPDATE audit_events SET reason = 'outro'", "DELETE FROM audit_events"):
        with pytest.raises(DBAPIError, match="apenas inserção"):
            async with db.engine.begin() as conn:
                await conn.execute(text(sql))


async def test_fluxo_completo_widget_e_caixa(db: Db) -> None:
    container = build_container(SETTINGS, rate_source=FakeRateSource())
    app = create_app(container, SETTINGS)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        started = await c.post("/widget/wk_aurora_demo/sessions", json={"name": "Ana Lima"})
        headers = {"Authorization": f"Bearer {started.json()['token']}"}
        sent = await c.post(
            "/widget/wk_aurora_demo/messages", json={"text": "meu cpf é 529.982.247-25, qual o prazo?"}, headers=headers
        )
        assert sent.status_code == 200
        assert [m["author"] for m in sent.json()["messages"]] == ["bot", "customer", "bot"]

        login = await c.post("/auth/login", json={"email": "marina@auroracalcados.com.br", "password": "demo"})
        assert login.status_code == 200
        queue = (await c.get("/conversations", params={"filter": "queue"})).json()
        ana = next(q for q in queue if q["contactName"] == "Ana Lima")
        detail = (await c.get(f"/conversations/{ana['id']}")).json()
        assert detail["messages"][1]["text"] == "meu cpf é 529.982.247-25, qual o prazo?"
        taken = await c.post(f"/conversations/{ana['id']}/take-over")
        assert taken.json()["mode"] == "human"
        await c.post(f"/conversations/{ana['id']}/messages", json={"text": "Oi, Ana! Chega em 3 dias úteis."})
        polled = (await c.get("/widget/wk_aurora_demo/messages", headers=headers)).json()["messages"]
        assert polled[-1]["text"] == "Oi, Ana! Chega em 3 dias úteis."
    await container.close()

    dump = await db.all("SELECT * FROM messages") + await db.all("SELECT * FROM contacts")
    assert "529.982.247-25" not in dump and "Ana Lima" not in dump and "3 dias" not in dump
    assert "conversation.viewed" in await db.all("SELECT action FROM audit_events")


async def test_renomear_empresa_e_assessor(db: Db) -> None:
    async with SqlUnitOfWork(db.sessions) as identity:
        company = await identity.companies.get("c_aurora")
        assert company is not None
        await identity.companies.save(replace(company, name="Aurora Nordeste"))
        await identity.commit()
    async with db.uow() as uow:
        settings = await uow.chat_settings.get("c_aurora")
        assert settings is not None
        await uow.chat_settings.save(replace(settings, assistant_name="Lia", privacy_policy_url=None))
        await uow.commit()
    async with SqlUnitOfWork(db.sessions) as identity:
        renamed = await identity.companies.get("c_aurora")
        assert renamed is not None and renamed.name == "Aurora Nordeste"
    async with db.uow() as uow:
        again = await uow.chat_settings.get("c_aurora")
        assert again is not None and (again.assistant_name, again.privacy_policy_url) == ("Lia", None)
        assert again.widget_key == "wk_aurora_demo"


async def test_midia_do_cliente_guarda_so_tipo_e_tamanho(db: Db) -> None:
    """Decisão 0017: a foto do seed (conversa do Rafael) volta com tipo e tamanho; o marcador fica cifrado."""
    from assessoria.modules.conversations.domain.models import MEDIA_MARKERS, Media, MediaKind

    async with db.uow() as uow:
        thread = await uow.messages.thread("c_rafael")
    photos = [m for m in thread if m.media is not None]
    assert [(m.text, m.media) for m in photos] == [(MEDIA_MARKERS[MediaKind.IMAGE], Media(MediaKind.IMAGE, 184_320))]
    assert all(m.media is None for m in thread if m not in photos)
    raw = await db.all("SELECT media_kind, media_size, text_enc FROM messages WHERE media_kind IS NOT NULL")
    assert "'image', 184320" in raw and "enviou uma imagem" not in raw


async def test_audio_do_cliente_guarda_a_transcricao_cifrada_e_a_duracao(db: Db) -> None:
    """Decisão 0018: o áudio da Larissa (seed) volta como transcrição, com tamanho e duração; o texto fica
    cifrado e o áudio em si não existe no banco."""
    from assessoria.modules.conversations.domain.models import Media, MediaKind

    async with db.uow() as uow:
        thread = await uow.messages.thread("c_larissa")
    (audio,) = [m for m in thread if m.media is not None]
    assert (audio.text, audio.media, audio.transcribed) == (
        "Tudo bem, obrigada!",
        Media(MediaKind.AUDIO, 9_600, 3),
        True,
    )
    raw = await db.all(
        "SELECT media_kind, media_size, media_duration, text_enc FROM messages WHERE media_kind = 'audio'"
    )
    assert "'audio', 9600, 3" in raw and "obrigada" not in raw
