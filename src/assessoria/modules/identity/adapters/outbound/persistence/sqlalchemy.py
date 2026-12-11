"""Repositórios e unidade de trabalho com SQLAlchemy (Postgres em produção)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from types import TracebackType
from typing import Self

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from assessoria.modules.identity.domain.login_throttle import LoginAttempts
from assessoria.modules.identity.domain.models import Company, Session, User
from assessoria.shared.domain.permissions import Role

from .tables import CompanyRow, LoginAttemptRow, SessionRow, UserRow


def _user(row: UserRow) -> User:
    return User(
        id=row.id,
        company_id=row.company_id,
        name=row.name,
        email=row.email,
        role=Role(row.role),
        password_hash=row.password_hash,
        must_change_password=row.must_change_password,
        active=row.active,
        created_at=row.created_at,
        last_login_at=row.last_login_at,
    )


def _session(row: SessionRow) -> Session:
    return Session(row.id, row.user_id, row.token_hash, row.created_at, row.expires_at, row.revoked_at)


class SqlUserRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def get(self, user_id: str) -> User | None:
        row = await self._db.get(UserRow, user_id)
        return _user(row) if row else None

    async def get_by_email(self, email: str) -> User | None:
        row = await self._db.scalar(select(UserRow).where(UserRow.email == email))
        return _user(row) if row else None

    async def list_by_company(self, company_id: str) -> Sequence[User]:
        rows = await self._db.scalars(select(UserRow).where(UserRow.company_id == company_id).order_by(UserRow.name))
        return [_user(r) for r in rows]

    async def add(self, user: User) -> None:
        self._db.add(UserRow(**_user_fields(user)))

    async def save(self, user: User) -> None:
        await self._db.execute(update(UserRow).where(UserRow.id == user.id).values(**_user_fields(user)))


def _user_fields(user: User) -> dict[str, object]:
    return {
        "id": user.id,
        "company_id": user.company_id,
        "name": user.name,
        "email": user.email,
        "role": user.role.value,
        "password_hash": user.password_hash,
        "must_change_password": user.must_change_password,
        "active": user.active,
        "created_at": user.created_at,
        "last_login_at": user.last_login_at,
    }


class SqlCompanyRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def get(self, company_id: str) -> Company | None:
        row = await self._db.get(CompanyRow, company_id)
        return Company(row.id, row.name, row.segment, row.timezone) if row else None

    async def add(self, company: Company) -> None:
        self._db.add(CompanyRow(id=company.id, name=company.name, segment=company.segment, timezone=company.timezone))

    async def save(self, company: Company) -> None:
        await self._db.execute(
            update(CompanyRow)
            .where(CompanyRow.id == company.id)
            .values(name=company.name, segment=company.segment, timezone=company.timezone)
        )


class SqlSessionRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def get_by_token_hash(self, token_hash: str) -> Session | None:
        row = await self._db.scalar(select(SessionRow).where(SessionRow.token_hash == token_hash))
        return _session(row) if row else None

    async def add(self, session: Session) -> None:
        self._db.add(
            SessionRow(
                id=session.id,
                user_id=session.user_id,
                token_hash=session.token_hash,
                created_at=session.created_at,
                expires_at=session.expires_at,
                revoked_at=session.revoked_at,
            )
        )

    async def save(self, session: Session) -> None:
        await self._db.execute(
            update(SessionRow).where(SessionRow.id == session.id).values(revoked_at=session.revoked_at)
        )

    async def revoke_all_for_user(self, user_id: str, at: datetime) -> None:
        await self._db.execute(
            update(SessionRow)
            .where(SessionRow.user_id == user_id, SessionRow.revoked_at.is_(None))
            .values(revoked_at=at)
        )


class SqlLoginAttemptRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def get(self, key: str) -> LoginAttempts | None:
        # FOR UPDATE: duas tentativas ao mesmo tempo na mesma chave contam uma depois da outra.
        row = await self._db.scalar(select(LoginAttemptRow).where(LoginAttemptRow.key == key).with_for_update())
        if row is None:
            return None
        return LoginAttempts(
            key=row.key, failures=row.failures, first_failure_at=row.first_failure_at, locked_until=row.locked_until
        )

    async def save(self, attempts: LoginAttempts) -> None:
        values = {
            "failures": attempts.failures,
            "first_failure_at": attempts.first_failure_at,
            "locked_until": attempts.locked_until,
        }
        stmt = insert(LoginAttemptRow).values(key=attempts.key, **values)
        await self._db.execute(stmt.on_conflict_do_update(index_elements=[LoginAttemptRow.key], set_=values))

    async def delete(self, key: str) -> None:
        await self._db.execute(delete(LoginAttemptRow).where(LoginAttemptRow.key == key))


class SqlUnitOfWork:
    """Uma sessão do SQLAlchemy por caso de uso. Sem commit explícito, tudo é desfeito."""

    users: SqlUserRepository
    companies: SqlCompanyRepository
    sessions: SqlSessionRepository
    login_attempts: SqlLoginAttemptRepository

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = session_factory

    async def __aenter__(self) -> Self:
        self._db = self._factory()
        self.users = SqlUserRepository(self._db)
        self.companies = SqlCompanyRepository(self._db)
        self.sessions = SqlSessionRepository(self._db)
        self.login_attempts = SqlLoginAttemptRepository(self._db)
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self._db.rollback()
        await self._db.close()

    async def commit(self) -> None:
        await self._db.commit()
