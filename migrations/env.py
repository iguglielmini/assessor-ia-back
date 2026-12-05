"""Migrações com a mesma engine assíncrona da aplicação."""

from __future__ import annotations

import asyncio

from alembic import context
from sqlalchemy.engine import Connection

from assessoria.config import Settings
from assessoria.models import metadata
from assessoria.shared.infrastructure.db import make_engine

config = context.config


def _run(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def _run_online() -> None:
    settings = Settings()
    url = config.get_main_option("sqlalchemy.url") or settings.migration_database_url or settings.database_url
    engine = make_engine(url)
    async with engine.connect() as connection:
        await connection.run_sync(_run)
    await engine.dispose()


if context.is_offline_mode():  # pragma: no cover - usamos só o modo online
    context.configure(url=Settings().database_url, target_metadata=metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(_run_online())
