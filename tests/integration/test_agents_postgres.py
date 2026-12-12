"""Agentes no Postgres de verdade: rascunho e publicação em JSONB, e o atendimento completo
(widget → LangGraph → provedor falso) gravando `agent_runs` e `llm_usage` sem nenhum texto.

Roda quando TEST_DATABASE_URL aponta para um banco descartável. Sem ela, pula.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from assessoria.config import Settings
from assessoria.container import build_container
from assessoria.main import create_app
from assessoria.modules.agents.adapters.outbound.persistence.sqlalchemy import SqlAgentsUnitOfWork
from assessoria.modules.agents.domain.models import (
    AgentRun,
    HandoffKind,
    IntentScore,
    Outcome,
    Specialist,
)
from assessoria.modules.ai.adapters.outbound.persistence.sqlalchemy import SqlAiUnitOfWork
from assessoria.modules.ai.domain.models import ProviderId
from assessoria.modules.conversations.adapters.outbound.persistence.sqlalchemy import SqlConversationUnitOfWork
from assessoria.modules.identity.adapters.outbound.persistence.sqlalchemy import SqlUnitOfWork
from assessoria.modules.identity.adapters.outbound.security import Argon2PasswordHasher
from assessoria.scripts.seed import AURORA_ROUTER, VENDAS, seed, seed_agents, seed_ai_keys, seed_conversations
from assessoria.shared.domain.errors import Conflict
from assessoria.shared.infrastructure.db import make_engine, make_session_factory
from assessoria.shared.infrastructure.privacy.crypto import AesGcmFieldCipher, HmacBlindIndex
from tests.fakes import FakeProvider, FakeRateSource, brain

from .test_postgres import TABLES, _alembic

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="defina TEST_DATABASE_URL para rodar contra o Postgres")

SETTINGS = Settings(environment="test", database_url=URL or "postgresql+asyncpg://unused/unused")
NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
CPF = "529.982.247-25"


@pytest.fixture(scope="module", autouse=True)
def migrated() -> None:
    _alembic("downgrade", "base")
    _alembic("upgrade", "head")


@pytest.fixture
async def db() -> AsyncIterator[tuple[AsyncEngine, async_sessionmaker[AsyncSession]]]:
    assert URL
    engine = make_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))
    factory = make_session_factory(engine)
    await seed(lambda: SqlUnitOfWork(factory), Argon2PasswordHasher())
    yield engine, factory
    await engine.dispose()


async def test_rascunho_publicacao_e_execucao(db: tuple[AsyncEngine, async_sessionmaker[AsyncSession]]) -> None:
    engine, factory = db

    def uow() -> SqlAgentsUnitOfWork:
        return SqlAgentsUnitOfWork(factory)

    assert await seed_agents(uow, NOW) is True
    assert await seed_agents(uow, NOW) is False  # idempotente

    async with uow() as agents:
        publication = await agents.publications.latest("c_aurora")
        assert publication is not None and publication.version == 1
        assert publication.router == AURORA_ROUTER and publication.specialist("a_vendas") == VENDAS
        assert publication.specialist("a_entregas") is None
        assert [s.id for s in await agents.specialists.list("c_aurora")] == ["a_vendas", "a_trocas", "a_entregas"]
        assert await agents.routers.get("c_aurora") == AURORA_ROUTER
        assert await agents.routers.get("c_outra") is None
        assert await agents.publications.latest("c_outra") is None
        assert await agents.specialists.get("a_nada") is None

        await agents.routers.save("c_aurora", replace(AURORA_ROUTER, confidence_threshold=0.8), NOW)
        vendas = await agents.specialists.get("a_vendas")
        assert vendas is not None
        await agents.specialists.save(replace(vendas, draft=replace(vendas.draft, active=False)))
        await agents.specialists.add(Specialist("a_novo", "c_aurora", replace(VENDAS, name="Novo"), NOW))
        await agents.runs.add(
            AgentRun(
                id="r_1",
                company_id="c_aurora",
                conversation_id=None,
                version=None,
                is_test=True,
                outcome=Outcome.HANDOFF,
                handoff=HandoffKind.NO_ANSWER,
                intents=(IntentScore("a_vendas", "Vendas", 0.79, True),),
                steps=3,
                latency_ms=1200,
                created_at=NOW,
            )
        )
        await agents.commit()

    async with uow() as agents:
        router = await agents.routers.get("c_aurora")
        assert router is not None and router.confidence_threshold == 0.8
        vendas = await agents.specialists.get("a_vendas")
        assert vendas is not None and vendas.draft.active is False
        assert (await agents.specialists.list("c_aurora"))[-1].id == "a_novo"
    async with engine.connect() as conn:
        run = (await conn.execute(text("SELECT outcome, handoff, intents FROM agent_runs"))).one()
    assert run[0] == "handoff" and run[1] == "no_answer"
    assert run[2] == [{"agentId": "a_vendas", "agentName": "Vendas", "confidence": 0.79, "selected": True}]


async def test_remocao_pendente_historico_e_publicacao_simultanea(
    db: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, factory = db

    def uow() -> SqlAgentsUnitOfWork:
        return SqlAgentsUnitOfWork(factory)

    await seed_agents(uow, NOW)
    async with uow() as agents:
        vendas = await agents.specialists.get("a_vendas")
        assert vendas is not None and vendas.removed_at is None
        await agents.specialists.save(replace(vendas, removed_at=NOW))
        await agents.specialists.delete("a_entregas")
        latest = await agents.publications.latest("c_aurora")
        assert latest is not None
        await agents.publications.add(replace(latest, version=2, published_at=NOW))
        await agents.commit()

    async with uow() as agents:
        vendas = await agents.specialists.get("a_vendas")
        assert vendas is not None and vendas.removed_at == NOW and vendas.removed
        assert await agents.specialists.get("a_entregas") is None
        assert [p.version for p in await agents.publications.list("c_aurora")] == [2, 1]
        assert await agents.publications.list("c_outra") == []
        one = await agents.publications.get("c_aurora", 1)
        assert one is not None and one.specialist("a_vendas") == VENDAS
        assert await agents.publications.get("c_aurora", 9) is None
        # Duas publicações com o mesmo número: a segunda vira Conflict, não erro do banco.
        with pytest.raises(Conflict) as twice:
            await agents.publications.add(replace(one, version=2))
        assert twice.value.code == "publish_conflict"


async def test_atendimento_completo_sem_texto_nos_registros(
    db: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    engine, factory = db
    cipher = AesGcmFieldCipher(SETTINGS.cipher_key)
    index = HmacBlindIndex(SETTINGS.index_key)
    await seed_conversations(lambda: SqlConversationUnitOfWork(factory, cipher, index), NOW)
    await seed_agents(lambda: SqlAgentsUnitOfWork(factory), NOW)
    connected = await seed_ai_keys(
        lambda: SqlAiUnitOfWork(factory, cipher), {ProviderId.ANTHROPIC: " sk-ant-dev-123 ", ProviderId.GEMINI: ""}, NOW
    )
    assert connected == ["anthropic"]

    llm = FakeProvider(brain)
    container = build_container(SETTINGS, llm_providers=dict.fromkeys(ProviderId, llm), rate_source=FakeRateSource())
    app = create_app(container, SETTINGS)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        token = (await c.post("/widget/wk_aurora_demo/sessions", json={"name": "Ana Lima"})).json()["token"]
        sent = await c.post(
            "/widget/wk_aurora_demo/messages",
            json={"text": f"Quanto custa o tênis? Meu CPF é {CPF}"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert sent.json()["messages"][-1]["text"].startswith("O Tênis Trilha Pro sai por R$ 349,90.")
    await container.close()

    assert CPF not in llm.everything_received()
    async with engine.connect() as conn:
        usage = repr((await conn.execute(text("SELECT * FROM llm_usage"))).all())
        runs = repr((await conn.execute(text("SELECT * FROM agent_runs"))).all())
        stages = (await conn.execute(text("SELECT stage, model_id, conversation_id FROM llm_usage"))).all()
    # A pergunta vira consulta de busca; a Recepção espia as bases de cada assistente com ela e
    # decide; Vendas busca nos documentos dela, responde e a resposta passa pela revisão.
    assert [(s[0], s[1]) for s in stages] == [
        ("router", "claude-haiku-5-5"),
        ("embeddings", "text-embedding-3-small"),
        ("router", "claude-haiku-5-5"),
        ("embeddings", "text-embedding-3-small"),
        ("specialists", "claude-haiku-5-5"),
        ("specialists", "claude-haiku-5-5"),
    ]
    assert all(s[2] is not None for s in stages)
    for dump in (usage, runs):
        assert "custa" not in dump and CPF not in dump and "Trilha" not in dump
    assert "answered" in runs
