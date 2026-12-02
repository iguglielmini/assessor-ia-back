"""Canais no Postgres de verdade: token e último chat cifrados em repouso, eventos sem conteúdo.

Roda quando TEST_DATABASE_URL aponta para um banco descartável. Sem ela, pula.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from assessoria.config import Settings
from assessoria.modules.channels.adapters.outbound.persistence.sqlalchemy import SqlChannelsUnitOfWork
from assessoria.modules.channels.domain.models import (
    ChannelEvent,
    ChannelStatus,
    EventKind,
    TelegramChat,
    TelegramConnection,
)
from assessoria.modules.identity.adapters.outbound.persistence.sqlalchemy import SqlUnitOfWork
from assessoria.modules.identity.adapters.outbound.security import Argon2PasswordHasher
from assessoria.scripts.seed import seed
from assessoria.shared.infrastructure.db import make_engine, make_session_factory
from assessoria.shared.infrastructure.privacy.crypto import AesGcmFieldCipher
from tests.fakes import GOOD_TOKEN

from .test_postgres import TABLES, _alembic

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="defina TEST_DATABASE_URL para rodar contra o Postgres")

SETTINGS = Settings(_env_file=None, environment="test", database_url=URL or "postgresql+asyncpg://unused/unused")
CIPHER = AesGcmFieldCipher(SETTINGS.cipher_key)
NOW = datetime(2026, 12, 2, 12, tzinfo=UTC)


@pytest.fixture(scope="module", autouse=True)
def migrated() -> None:
    _alembic("downgrade", "base")
    _alembic("upgrade", "head")


@pytest.fixture
async def factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    assert URL
    engine = make_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))
    sessions = make_session_factory(engine)
    await seed(lambda: SqlUnitOfWork(sessions), Argon2PasswordHasher())
    yield sessions
    await engine.dispose()


async def test_conexao_cifrada_e_eventos(factory: async_sessionmaker[AsyncSession]) -> None:
    def uow() -> SqlChannelsUnitOfWork:
        return SqlChannelsUnitOfWork(factory, CIPHER)

    connection = TelegramConnection(
        "c_aurora", GOOD_TOKEN, "AuroraBot", "Aurora", ChannelStatus.CONNECTED, NOW, update_offset=7
    )
    async with uow() as u:
        assert await u.telegram.get("c_aurora") is None
        await u.telegram.save(connection)
        await u.events.add(
            ChannelEvent("ev_1", "c_aurora", "telegram", EventKind.CONNECTED, "Bot conectado", None, NOW)
        )
        await u.events.add(
            ChannelEvent("ev_2", "c_aurora", "telegram", EventKind.REPLIED, "Mensagem", "x" * 300, NOW + timedelta(1))
        )
        await u.commit()

    updated = replace(connection, update_offset=9, last_chat=TelegramChat("555", "Joana"), last_message_at=NOW)
    async with uow() as u:
        assert await u.telegram.get("c_aurora") == connection
        assert await u.telegram.connected() == ["c_aurora"]
        await u.telegram.save(updated)
        await u.commit()

    async with uow() as u:
        assert await u.telegram.get("c_aurora") == updated
        events = await u.events.recent("c_aurora", 10)
        assert [e.id for e in events] == ["ev_2", "ev_1"] and len(events[0].result or "") == 200
        assert await u.events.recent("c_outra", 10) == []

    # Em repouso: nem o token nem o chat aparecem em claro.
    async with factory() as db:
        row = (await db.execute(text("SELECT token_enc, last_chat_enc FROM channel_telegram"))).one()
    assert GOOD_TOKEN not in row.token_enc and "555" not in row.last_chat_enc and "Joana" not in row.last_chat_enc

    async with uow() as u:
        await u.telegram.save(replace(updated, status=ChannelStatus.ERROR, last_chat=None))
        await u.commit()
    async with uow() as u:
        assert await u.telegram.connected() == []
        assert (await u.telegram.get("c_aurora")).last_chat is None  # type: ignore[union-attr]
        await u.telegram.delete("c_aurora")
        await u.commit()
    async with uow() as u:
        assert await u.telegram.get("c_aurora") is None
