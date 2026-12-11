"""IA no Postgres de verdade: chave cifrada em repouso, upserts e o uso agregado.

Roda quando TEST_DATABASE_URL aponta para um banco descartável. Sem ela, pula.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from assessoria.config import Settings
from assessoria.modules.ai.adapters.outbound.conversation_stats import InboxConversationStats
from assessoria.modules.ai.adapters.outbound.persistence.sqlalchemy import SqlAiUnitOfWork
from assessoria.modules.ai.application.ports import ConversationCounts
from assessoria.modules.ai.domain.models import (
    Budget,
    ExchangeRate,
    LlmUsage,
    OnLimit,
    ProviderId,
    ProviderKey,
    StageConfig,
)
from assessoria.modules.conversations.adapters.outbound.persistence.sqlalchemy import SqlConversationUnitOfWork
from assessoria.modules.identity.adapters.outbound.persistence.sqlalchemy import SqlUnitOfWork
from assessoria.modules.identity.adapters.outbound.security import Argon2PasswordHasher
from assessoria.scripts.seed import seed, seed_conversations
from assessoria.shared.domain.llm import Stage
from assessoria.shared.infrastructure.db import make_engine, make_session_factory
from assessoria.shared.infrastructure.privacy.crypto import AesGcmFieldCipher, HmacBlindIndex

from .test_postgres import TABLES, _alembic

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="defina TEST_DATABASE_URL para rodar contra o Postgres")

SETTINGS = Settings(environment="test", database_url=URL or "postgresql+asyncpg://unused/unused")
CIPHER = AesGcmFieldCipher(SETTINGS.cipher_key)
SECRET = "sk-ant-api03-segredo-que-nao-pode-vazar-9F3k"
NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)


@pytest.fixture(scope="module", autouse=True)
def migrated() -> None:
    _alembic("downgrade", "base")
    _alembic("upgrade", "head")


@pytest.fixture
async def sessions() -> AsyncIterator[tuple[AsyncEngine, async_sessionmaker[AsyncSession]]]:
    assert URL
    engine = make_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))
    factory = make_session_factory(engine)
    await seed(lambda: SqlUnitOfWork(factory), Argon2PasswordHasher())
    yield engine, factory
    await engine.dispose()


def _usage(i: int, at: datetime, cost: str, conversation_id: str | None = None) -> LlmUsage:
    return LlmUsage(
        id=f"lu_{i}",
        company_id="c_aurora",
        stage=Stage.ROUTER,
        provider=ProviderId.ANTHROPIC,
        model_id="claude-opus-5-5",
        input_tokens=900,
        output_tokens=60,
        latency_ms=700,
        is_fallback=False,
        cost_brl=Decimal(cost),
        price_version="2026-12-01",
        usd_brl=Decimal("5.5"),
        created_at=at,
        conversation_id=conversation_id,
        region="global",
        prompt=f"recepcao@{i:012d}",
    )


async def test_chave_cifrada_e_upserts(sessions: tuple[AsyncEngine, async_sessionmaker[AsyncSession]]) -> None:
    engine, factory = sessions

    def uow() -> SqlAiUnitOfWork:
        return SqlAiUnitOfWork(factory, CIPHER)

    async with uow() as ai:
        await ai.keys.save(ProviderKey("c_aurora", ProviderId.ANTHROPIC, "sk-ant-antiga-000000000000", NOW))
        await ai.keys.save(ProviderKey("c_aurora", ProviderId.ANTHROPIC, SECRET, NOW))
        await ai.keys.save(ProviderKey("c_aurora", ProviderId.OPENAI, "sk-proj-outra-chave-1234567", NOW))
        await ai.stages.save(StageConfig("c_aurora", Stage.ROUTER, "claude-opus-5-5", None))
        await ai.stages.save(StageConfig("c_aurora", Stage.ROUTER, "claude-haiku-5-5", "gpt-6.2-sol"))
        await ai.budgets.save(Budget("c_aurora", Decimal("500.00"), OnLimit.ALERT))
        await ai.budgets.save(Budget("c_aurora", None, OnLimit.DOWNGRADE))
        await ai.commit()

    async with engine.connect() as conn:
        raw = repr((await conn.execute(text("SELECT * FROM ai_provider_keys"))).all())
    assert SECRET not in raw and "segredo" not in raw and "v1:" in raw

    async with uow() as ai:
        keys = {k.provider: k for k in await ai.keys.list("c_aurora")}
        assert keys[ProviderId.ANTHROPIC].key == SECRET and len(keys) == 2
        assert await ai.stages.list("c_aurora") == [
            StageConfig("c_aurora", Stage.ROUTER, "claude-haiku-5-5", "gpt-6.2-sol")
        ]
        assert await ai.budgets.get("c_aurora") == Budget("c_aurora", None, OnLimit.DOWNGRADE)
        assert await ai.budgets.get("c_outra") is None
        await ai.keys.delete("c_aurora", ProviderId.OPENAI)
        await ai.commit()
    async with uow() as ai:
        assert [k.provider for k in await ai.keys.list("c_aurora")] == [ProviderId.ANTHROPIC]


async def test_uso_e_contagem_de_conversas(
    sessions: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, factory = sessions
    index = HmacBlindIndex(SETTINGS.index_key)

    def chats() -> SqlConversationUnitOfWork:
        return SqlConversationUnitOfWork(factory, CIPHER, index)

    await seed_conversations(chats, NOW)
    async with SqlAiUnitOfWork(factory, CIPHER) as ai:
        await ai.usage.add(_usage(1, NOW - timedelta(days=40), "9.000001", "c_joao"))
        await ai.usage.add(_usage(2, NOW - timedelta(hours=1), "1.250000", "c_joao"))
        await ai.usage.add(_usage(3, NOW, "2.500000"))
        await ai.commit()

    async with SqlAiUnitOfWork(factory, CIPHER) as ai:
        recent = await ai.usage.between("c_aurora", NOW - timedelta(days=1), NOW + timedelta(seconds=1))
        assert [u.id for u in recent] == ["lu_2", "lu_3"]
        assert recent[0] == _usage(2, NOW - timedelta(hours=1), "1.250000", "c_joao")
        assert await ai.usage.spent_since("c_aurora", NOW - timedelta(days=1)) == Decimal("3.75")
        assert await ai.usage.spent_since("c_outra", NOW) == Decimal(0)

    # As três conversas da demonstração começaram nas últimas horas; Larissa e Rafael foram transferidas.
    stats = InboxConversationStats(chats)
    counts = await stats.counts("c_aurora", NOW - timedelta(days=2), NOW + timedelta(days=1))
    assert counts == ConversationCounts(3, 1)
    assert await stats.counts("c_aurora", NOW + timedelta(days=1), NOW + timedelta(days=2)) == ConversationCounts(0, 0)


async def test_cotacao_por_dia(sessions: tuple[AsyncEngine, async_sessionmaker[AsyncSession]]) -> None:
    _, factory = sessions
    friday = ExchangeRate(date(2026, 11, 27), Decimal("5.54300"), "bcb_ptax_venda")
    monday = ExchangeRate(date(2026, 11, 30), Decimal("5.55010"), "bcb_ptax_venda")
    async with SqlAiUnitOfWork(factory, CIPHER) as ai:
        assert await ai.rates.latest(date(2026, 12, 1)) is None
        await ai.rates.save(friday)
        await ai.rates.save(replace(monday, usd_brl=Decimal("9.99999")))
        await ai.rates.save(monday)  # a mesma data substitui
        await ai.commit()
    async with SqlAiUnitOfWork(factory, CIPHER) as ai:
        assert await ai.rates.latest(date(2026, 12, 1)) == monday
        assert await ai.rates.latest(date(2026, 11, 29)) == friday  # domingo: vale a de sexta
        assert await ai.rates.latest(date(2026, 11, 1)) is None
