"""Adaptadores em memória para os testes. Implementam as mesmas portas que o SQLAlchemy."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from types import TracebackType
from typing import Self

from assessoria.modules.identity.domain.models import Company, Session, User


@dataclass
class MemoryStore:
    companies: dict[str, Company] = field(default_factory=dict)
    users: dict[str, User] = field(default_factory=dict)
    sessions: dict[str, Session] = field(default_factory=dict)


class _Users:
    def __init__(self, data: dict[str, User]) -> None:
        self._d = data

    async def get(self, user_id: str) -> User | None:
        return self._d.get(user_id)

    async def get_by_email(self, email: str) -> User | None:
        return next((u for u in self._d.values() if u.email == email), None)

    async def list_by_company(self, company_id: str) -> Sequence[User]:
        return sorted((u for u in self._d.values() if u.company_id == company_id), key=lambda u: u.name)

    async def add(self, user: User) -> None:
        self._d[user.id] = user

    async def save(self, user: User) -> None:
        self._d[user.id] = user


class _Companies:
    def __init__(self, data: dict[str, Company]) -> None:
        self._d = data

    async def get(self, company_id: str) -> Company | None:
        return self._d.get(company_id)

    async def add(self, company: Company) -> None:
        self._d[company.id] = company


class _Sessions:
    def __init__(self, data: dict[str, Session]) -> None:
        self._d = data

    async def get_by_token_hash(self, token_hash: str) -> Session | None:
        return next((s for s in self._d.values() if s.token_hash == token_hash), None)

    async def add(self, session: Session) -> None:
        self._d[session.id] = session

    async def save(self, session: Session) -> None:
        self._d[session.id] = session

    async def revoke_all_for_user(self, user_id: str, at: datetime) -> None:
        for sid, s in list(self._d.items()):
            if s.user_id == user_id and s.revoked_at is None:
                self._d[sid] = replace(s, revoked_at=at)


class MemoryUnitOfWork:
    """Grava numa cópia e só publica no commit, como uma transação de verdade."""

    def __init__(self, store: MemoryStore) -> None:
        self._store = store

    async def __aenter__(self) -> Self:
        self._work = MemoryStore(dict(self._store.companies), dict(self._store.users), dict(self._store.sessions))
        self.users = _Users(self._work.users)
        self.companies = _Companies(self._work.companies)
        self.sessions = _Sessions(self._work.sessions)
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        return None

    async def commit(self) -> None:
        self._store.companies = dict(self._work.companies)
        self._store.users = dict(self._work.users)
        self._store.sessions = dict(self._work.sessions)


class PlainHasher:
    """Hash de mentira, rápido, para não pagar o custo do Argon2 em cada teste."""

    def hash(self, password: str) -> str:
        return f"plain:{password}"

    def verify(self, password_hash: str, password: str) -> bool:
        return password_hash == f"plain:{password}"


class SequentialTokens:
    def __init__(self) -> None:
        self._n = 0

    def new_token(self) -> str:
        self._n += 1
        return f"token-{self._n}"

    def hash(self, token: str) -> str:
        return f"h({token})"


class FixedClock:
    def __init__(self, at: datetime | None = None) -> None:
        self.at = at or datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.at

    def advance(self, **delta: float) -> None:
        self.at += timedelta(**delta)
