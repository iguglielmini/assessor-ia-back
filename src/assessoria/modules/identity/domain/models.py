"""Domínio de identidade: empresa, pessoa da equipe e sessão.

Classes simples, sem FastAPI nem SQLAlchemy. As regras que dependem só dos dados ficam aqui;
as que dependem de outras pessoas (último administrador, e-mail único) ficam nos casos de uso.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum

from assessoria.shared.domain.permissions import Permission, Role, can


@dataclass(frozen=True, slots=True)
class Company:
    id: str
    name: str
    segment: str
    #: Fuso IANA. O front mostra e recebe datas de validade neste fuso.
    timezone: str


class MemberStatus(StrEnum):
    #: Cadastrada (ou com senha redefinida) e ainda não trocou a senha provisória.
    INVITED = "invited"
    ACTIVE = "active"
    DISABLED = "disabled"


@dataclass(frozen=True, slots=True)
class User:
    id: str
    company_id: str
    name: str
    email: str
    role: Role
    password_hash: str
    must_change_password: bool
    active: bool
    created_at: datetime
    last_login_at: datetime | None = None

    @property
    def status(self) -> MemberStatus:
        if not self.active:
            return MemberStatus.DISABLED
        return MemberStatus.INVITED if self.must_change_password else MemberStatus.ACTIVE

    def can(self, permission: Permission) -> bool:
        return can(self.role, permission)

    def with_changes(self, **changes: object) -> User:
        return replace(self, **changes)  # type: ignore[arg-type]


@dataclass(frozen=True, slots=True)
class Session:
    """Sessão de login. Só o hash do token fica guardado; o token vai no cookie httpOnly."""

    id: str
    user_id: str
    token_hash: str
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None

    def is_valid(self, now: datetime) -> bool:
        return self.revoked_at is None and now < self.expires_at


@dataclass(frozen=True, slots=True)
class Actor:
    """Quem está fazendo a ação: o usuário da sessão e a empresa dele."""

    user: User
    company: Company
    permissions: frozenset[Permission] = field(default_factory=frozenset)

    @classmethod
    def of(cls, user: User, company: Company) -> Actor:
        return cls(user, company, frozenset(p for p in Permission if user.can(p)))
