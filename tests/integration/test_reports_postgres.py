"""Painel no Postgres de verdade: o leitor SQL sobre conversas, transbordos, execuções e uso de IA.

Roda quando TEST_DATABASE_URL aponta para um banco descartável. Sem ela, pula.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from assessoria.config import Settings
from assessoria.modules.agents.adapters.outbound.persistence.sqlalchemy import SqlAgentsUnitOfWork
from assessoria.modules.agents.domain.models import AgentRun, HandoffKind, IntentScore, Outcome
from assessoria.modules.ai.adapters.outbound.persistence.sqlalchemy import SqlAiUnitOfWork
from assessoria.modules.ai.domain.models import Budget, LlmUsage, OnLimit, ProviderId
from assessoria.modules.conversations.adapters.outbound.persistence.sqlalchemy import SqlConversationUnitOfWork
from assessoria.modules.conversations.domain.models import Author, Handoff, HandoffOrigin, HandoffReason, Message
from assessoria.modules.identity.adapters.outbound.persistence.sqlalchemy import SqlUnitOfWork
from assessoria.modules.identity.adapters.outbound.security import Argon2PasswordHasher
from assessoria.modules.knowledge.adapters.outbound.persistence.sqlalchemy import SqlKnowledgeUnitOfWork
from assessoria.modules.reports.adapters.outbound.sql_reader import SqlReportsReader
from assessoria.scripts.seed import seed, seed_agents, seed_conversations, seed_knowledge
from assessoria.shared.domain.llm import Stage
from assessoria.shared.infrastructure.db import make_engine, make_session_factory
from assessoria.shared.infrastructure.privacy.crypto import AesGcmFieldCipher, HmacBlindIndex

from .test_postgres import TABLES, _alembic

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="defina TEST_DATABASE_URL para rodar contra o Postgres")

SETTINGS = Settings(_env_file=None, environment="test", database_url=URL or "postgresql+asyncpg://unused/unused")
CIPHER = AesGcmFieldCipher(SETTINGS.cipher_key)
INDEX = HmacBlindIndex(SETTINGS.index_key)
NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
START, END = NOW - timedelta(days=1), NOW + timedelta(days=1)


@pytest.fixture(scope="module", autouse=True)
def migrated() -> None:
    _alembic("downgrade", "base")
    _alembic("upgrade", "head")


@pytest.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    assert URL
    engine = make_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))
    factory = make_session_factory(engine)
    await seed(lambda: SqlUnitOfWork(factory), Argon2PasswordHasher())
    await seed_conversations(lambda: SqlConversationUnitOfWork(factory, CIPHER, INDEX), NOW)
    await seed_agents(lambda: SqlAgentsUnitOfWork(factory), NOW)
    await seed_knowledge(lambda: SqlKnowledgeUnitOfWork(factory, CIPHER, INDEX), NOW)
    yield factory
    await engine.dispose()


def _run(conversation: str | None, latency: int, **kw: object) -> AgentRun:
    fields: dict[str, object] = {
        "id": f"r_{latency}",
        "company_id": "c_aurora",
        "conversation_id": conversation,
        "version": 1,
        "is_test": False,
        "outcome": Outcome.ANSWERED,
        "handoff": None,
        "intents": (IntentScore("a_vendas", "Vendas", 0.9, True), IntentScore("a_trocas", "Trocas", 0.1, False)),
        "steps": 3,
        "latency_ms": latency,
        "created_at": NOW - timedelta(minutes=5),
    } | kw
    return AgentRun(**fields)  # type: ignore[arg-type]


async def test_leitor_do_painel(sessions: async_sessionmaker[AsyncSession]) -> None:
    def chats() -> SqlConversationUnitOfWork:
        return SqlConversationUnitOfWork(sessions, CIPHER, INDEX)

    async with chats() as uow:
        # João não achou resposta (transbordo automático), e depois Carlos assume a fila da Larissa.
        await uow.handoffs.add(
            Handoff(
                "h_joao",
                "c_joao",
                "c_aurora",
                HandoffOrigin.AUTO,
                HandoffReason.NO_ANSWER,
                None,
                None,
                None,
                None,
                NOW - timedelta(minutes=4),
            )
        )
        await uow.handoffs.mark_taken("c_larissa", NOW)
        await uow.handoffs.mark_taken("c_larissa", NOW + timedelta(hours=1))  # já assumido: não muda
        await uow.commit()
    async with SqlAgentsUnitOfWork(sessions) as agents:
        await agents.runs.add(_run("c_joao", 1200, cited_documents=("d_precos",)))
        await agents.runs.add(_run("c_rafael", 2500, error="model_unavailable", outcome=Outcome.HANDOFF))
        await agents.runs.add(_run(None, 9999, is_test=True))
        await agents.commit()
    async with SqlAiUnitOfWork(sessions, CIPHER) as ai:
        await ai.usage.add(
            LlmUsage(
                "lu_1",
                "c_aurora",
                Stage.SPECIALISTS,
                ProviderId.ANTHROPIC,
                "claude-opus-5-5",
                1000,
                200,
                900,
                False,
                Decimal("0.01"),
                "2026-12-01",
                Decimal("5.5"),
                NOW - timedelta(minutes=5),
                agent_id="a_vendas",
            )
        )
        await ai.commit()

    reader = SqlReportsReader(sessions, chats)
    conversations = {c.id: c for c in await reader.conversations("c_aurora", START, END)}
    assert set(conversations) == {"c_joao", "c_larissa", "c_rafael"}
    assert conversations["c_joao"].handed_off and conversations["c_joao"].channel == "telegram"
    assert await reader.conversations("c_aurora", END, END + timedelta(days=1)) == []

    open_ = sorted((o.mode, o.waiting_since) for o in await reader.open_conversations("c_aurora"))
    assert [m for m, _ in open_] == ["bot", "human", "queue"]

    handoffs = {h.conversation_id: h for h in await reader.handoffs("c_aurora", START, END)}
    assert handoffs["c_larissa"].taken_at == NOW and handoffs["c_rafael"].origin == "manual"

    runs = await reader.runs("c_aurora", START, END)
    assert sorted(r.latency_ms for r in runs) == [1200, 2500]  # sem o simulador
    joao = next(r for r in runs if r.conversation_id == "c_joao")
    assert joao.agents == ("a_vendas",) and joao.cited_documents == ("d_precos",) and joao.answered
    assert next(r for r in runs if r.conversation_id == "c_rafael").failed

    assert await reader.tokens_by_agent("c_aurora", START, END) == {"a_vendas": 1200}
    assert (joao.outcome, joao.handoff, joao.agent_names) == ("answered", None, ("Vendas",))
    # Custo só dos atendimentos de verdade; a chamada lu_1 não tem atendimento ligado.
    assert await reader.cost_by_agent("c_aurora", START, END) == {}
    version, agents = await reader.published_agents("c_aurora")
    assert version == 1 and [a.id for a in agents] == ["a_vendas", "a_trocas"]
    assert await reader.published_agents("c_outra") == (0, [])
    docs = await reader.documents(["d_precos", "d_nada"])
    assert docs["d_precos"].title == "Tabela de preços e numeração" and "d_nada" not in docs
    assert await reader.documents([]) == {}

    [question] = await reader.unanswered("c_aurora", START, END)
    assert question.text.startswith("Já mandei o número três vezes")  # a última do cliente antes do transbordo


async def test_raio_x_de_uma_conversa(sessions: async_sessionmaker[AsyncSession]) -> None:
    def chats() -> SqlConversationUnitOfWork:
        return SqlConversationUnitOfWork(sessions, CIPHER, INDEX)

    async with chats() as uow:
        await uow.messages.add(
            Message("m_bot_r1", "c_joao", "c_aurora", Author.BOT, "Custa R$ 349,90.", NOW, run_id="r_1800")
        )
        await uow.commit()
    async with SqlAgentsUnitOfWork(sessions) as agents:
        await agents.runs.add(_run("c_joao", 1800, cited_documents=("d_precos",)))
        await agents.runs.add(_run("c_joao", 700))  # sem mensagem ligada: fica de fora
        await agents.commit()
    async with SqlAiUnitOfWork(sessions, CIPHER) as ai:
        for n, (stage, at) in enumerate(((Stage.SPECIALISTS, NOW), (Stage.ROUTER, NOW - timedelta(seconds=2)))):
            await ai.usage.add(
                LlmUsage(
                    f"lu_r{n}",
                    "c_aurora",
                    stage,
                    ProviderId.ANTHROPIC,
                    "claude-haiku-5-5",
                    500,
                    100,
                    400,
                    False,
                    Decimal("0.02"),
                    "2026-12-01",
                    Decimal("5.5"),
                    at,
                    run_id="r_1800",
                    prompt="recepcao@abc123def456" if stage is Stage.ROUTER else None,
                )
            )
        await ai.commit()

    reader = SqlReportsReader(sessions, chats)
    [run] = await reader.conversation_runs("c_aurora", "c_joao") or []
    assert (run.id, run.latency_ms, run.cited_documents) == ("r_1800", 1800, ("d_precos",))
    assert [(i.agent_id, i.selected) for i in run.intents] == [("a_vendas", True), ("a_trocas", False)]
    # Na ordem em que aconteceram: a Recepção antes do assistente.
    assert [(c.stage, c.prompt) for c in run.calls] == [("router", "recepcao@abc123def456"), ("specialists", None)]
    assert run.calls[0].cost_brl == Decimal("0.02")
    # As duas chamadas são do atendimento r_1800 (de verdade): a Recepção sem assistente.
    assert await reader.cost_by_agent("c_aurora", START, END) == {None: Decimal("0.04")}
    assert (await reader.documents(["d_precos"]))["d_precos"].base_id == "b_manual"

    # Conversa sem resposta ligada; conversa de outra empresa.
    assert await reader.conversation_runs("c_aurora", "c_rafael") == []
    assert await reader.conversation_runs("c_outra", "c_joao") is None


async def test_numeros_de_cada_versao_no_banco(sessions: async_sessionmaker[AsyncSession]) -> None:
    async with SqlAgentsUnitOfWork(sessions) as agents:
        for latency in (100, 200, 300, 400):
            await agents.runs.add(_run("c_joao", latency, version=1))
        await agents.runs.add(
            _run("c_joao", 500, version=1, outcome=Outcome.HANDOFF, handoff=HandoffKind.NO_ANSWER, error="timeout")
        )
        await agents.runs.add(_run("c_joao", 600, version=2))
        await agents.runs.add(_run(None, 700, version=2, is_test=True))  # simulador
        await agents.runs.add(_run("c_joao", 800, version=None))  # nada no ar
        await agents.commit()
    async with SqlAiUnitOfWork(sessions, CIPHER) as ai:
        await ai.usage.add(
            LlmUsage(
                "lu_v",
                "c_aurora",
                Stage.SPECIALISTS,
                ProviderId.ANTHROPIC,
                "claude-haiku-5-5",
                500,
                100,
                400,
                False,
                Decimal("0.03"),
                "2026-12-01",
                Decimal("5.5"),
                NOW,
                run_id="r_600",
            )
        )
        await ai.commit()

    reader = SqlReportsReader(sessions, lambda: SqlConversationUnitOfWork(sessions, CIPHER, INDEX))
    facts = {f.version: f for f in await reader.version_facts("c_aurora")}
    assert set(facts) == {1, 2}
    v1, v2 = facts[1], facts[2]
    assert (v1.runs, v1.handoffs, v1.failures) == (5, 1, 1)
    # Posto mais próximo, igual ao cálculo do serviço.
    assert (v1.p50_latency_ms, v1.p95_latency_ms) == (300, 500)
    assert v1.handoff_reasons == {"no_answer": 1} and v1.cost_brl == Decimal(0)
    assert (v2.runs, v2.cost_brl) == (1, Decimal("0.03"))
    assert await reader.version_facts("c_outra") == []


async def test_leitor_dos_avisos(sessions: async_sessionmaker[AsyncSession]) -> None:
    async with SqlAgentsUnitOfWork(sessions) as agents:
        for latency in (1000, 2000, 3000):
            await agents.runs.add(_run("c_joao", latency, created_at=NOW))
        await agents.runs.add(_run("c_joao", 9000, created_at=NOW, error="timeout"))
        await agents.runs.add(_run(None, 50000, created_at=NOW, is_test=True))  # simulador
        await agents.runs.add(_run("c_joao", 70000, created_at=NOW - timedelta(hours=3)))  # fora da janela
        await agents.commit()
    async with SqlAiUnitOfWork(sessions, CIPHER) as ai:
        await ai.budgets.save(Budget("c_aurora", Decimal("20"), OnLimit.DOWNGRADE))
        rows = (
            ("lu_a", NOW, False, None, "0.50"),
            ("lu_b", NOW, True, None, "0.25"),
            ("lu_c", NOW, False, "timeout", "9"),  # falhou: não conta como gasto
            ("lu_d", NOW - timedelta(days=3), False, None, "1"),  # no mês, mas fora dos dias recentes
        )
        for id_, at, fallback, error, cost in rows:
            await ai.usage.add(
                LlmUsage(
                    id_,
                    "c_aurora",
                    Stage.SPECIALISTS,
                    ProviderId.ANTHROPIC,
                    "claude-haiku-5-5",
                    100,
                    10,
                    300,
                    fallback,
                    Decimal(cost),
                    "2026-12-01",
                    Decimal("5.5"),
                    at,
                    error=error,
                )
            )
        await ai.commit()

    reader = SqlReportsReader(sessions, lambda: SqlConversationUnitOfWork(sessions, CIPHER, INDEX))
    recent = await reader.recent_activity("c_aurora", NOW - timedelta(hours=1))
    assert (recent.runs, recent.failures, recent.p95_latency_ms) == (4, 1, 9000)
    assert (recent.calls, recent.fallback_calls) == (3, 1)

    budget = await reader.budget("c_aurora", NOW - timedelta(days=10), NOW - timedelta(days=1))
    assert (budget.monthly_limit, budget.on_limit) == (Decimal("20.00"), "downgrade")
    assert (budget.month_spent, budget.recent_spent) == (Decimal("1.75"), Decimal("0.75"))
    empty = await reader.budget("c_outra", NOW - timedelta(days=10), NOW)
    assert (empty.monthly_limit, empty.on_limit, empty.month_spent) == (None, "alert", Decimal(0))


async def test_tentativas_barradas_no_banco(sessions: async_sessionmaker[AsyncSession]) -> None:
    blocked = {"outcome": Outcome.HANDOFF, "intents": ()}
    async with SqlAgentsUnitOfWork(sessions) as agents:
        await agents.runs.add(
            _run("c_joao", 1, handoff=HandoffKind.INJECTION, created_at=NOW - timedelta(hours=2), **blocked)
        )
        await agents.runs.add(_run("c_joao", 2, handoff=HandoffKind.LEAK, created_at=NOW, **blocked))
        await agents.runs.add(_run(None, 3, handoff=HandoffKind.INJECTION, is_test=True, **blocked))
        await agents.runs.add(_run("c_joao", 4, handoff=HandoffKind.NO_ANSWER, **blocked))
        await agents.commit()
    reader = SqlReportsReader(sessions, lambda: SqlConversationUnitOfWork(sessions, CIPHER, INDEX))
    assert await reader.blocked_attempts("c_aurora", NOW - timedelta(days=1)) == (2, "r_2")
    assert await reader.blocked_attempts("c_aurora", NOW + timedelta(minutes=1)) == (0, None)


async def test_documentos_com_instrucao_escondida_no_banco(sessions: async_sessionmaker[AsyncSession]) -> None:
    reader = SqlReportsReader(sessions, lambda: SqlConversationUnitOfWork(sessions, CIPHER, INDEX))
    assert await reader.suspicious_documents("c_aurora") == (0, 0, None)
    async with SqlKnowledgeUnitOfWork(sessions, CIPHER, INDEX) as uow:
        for doc_id, chunks in (("d_precos", 2), ("d_frete", 1)):
            document = await uow.documents.get(doc_id)
            assert document is not None
            await uow.documents.save(document.with_changes(suspicious_chunks=chunks))
        await uow.commit()
    count, chunks, latest = await reader.suspicious_documents("c_aurora")
    assert (count, chunks) == (2, 3) and latest in {"d_precos", "d_frete"}
    async with SqlKnowledgeUnitOfWork(sessions, CIPHER, INDEX) as uow:
        assert (await uow.documents.get("d_precos")).suspicious_chunks == 2  # type: ignore[union-attr]
