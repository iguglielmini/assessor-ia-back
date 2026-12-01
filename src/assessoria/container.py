"""Raiz de composição: liga os casos de uso aos adaptadores escolhidos.

É o único lugar que conhece as duas pontas. Em produção usa SQLAlchemy e Argon2; os testes
montam o mesmo container com adaptadores em memória (`tests/fakes.py`).
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncEngine

from .config import Settings
from .modules.identity.adapters.outbound.persistence.sqlalchemy import SqlUnitOfWork
from .modules.identity.adapters.outbound.security import Argon2PasswordHasher, SecretTokenGenerator
from .modules.identity.application.auth import AuthService
from .modules.identity.application.ports import PasswordHasher, TokenGenerator, UnitOfWorkFactory
from .modules.identity.application.team import TeamService
from .shared.domain.ports import Clock, SystemClock
from .shared.infrastructure.db import make_engine, make_session_factory


@dataclass
class Container:
    settings: Settings
    auth: AuthService
    team: TeamService
    engine: AsyncEngine | None = None

    async def close(self) -> None:
        if self.engine is not None:
            await self.engine.dispose()


def build_container(
    settings: Settings,
    *,
    uow: UnitOfWorkFactory | None = None,
    hasher: PasswordHasher | None = None,
    tokens: TokenGenerator | None = None,
    clock: Clock | None = None,
) -> Container:
    engine = None
    if uow is None:
        engine = make_engine(settings.database_url)
        session_factory = make_session_factory(engine)

        def sql_uow() -> SqlUnitOfWork:
            return SqlUnitOfWork(session_factory)

        uow = sql_uow

    hasher = hasher or Argon2PasswordHasher()
    tokens = tokens or SecretTokenGenerator()
    clock = clock or SystemClock()
    return Container(
        settings=settings,
        auth=AuthService(uow, hasher, tokens, clock, settings.session_ttl),
        team=TeamService(uow, hasher, clock),
        engine=engine,
    )
