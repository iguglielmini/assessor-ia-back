"""Contratos HTTP do módulo de identidade. Os mesmos campos dos schemas zod do front."""

from __future__ import annotations

from pydantic import EmailStr, Field

from assessoria.modules.identity.domain.models import Actor, MemberStatus, User
from assessoria.shared.domain.permissions import Role
from assessoria.shared.infrastructure.http.schemas import CamelModel, UtcDatetime


class CompanyOut(CamelModel):
    id: str
    name: str
    segment: str
    timezone: str


class SessionUserOut(CamelModel):
    id: str
    name: str
    email: str
    role: Role
    company: CompanyOut
    must_change_password: bool

    @classmethod
    def of(cls, actor: Actor) -> SessionUserOut:
        u, c = actor.user, actor.company
        return cls(
            id=u.id,
            name=u.name,
            email=u.email,
            role=u.role,
            company=CompanyOut(id=c.id, name=c.name, segment=c.segment, timezone=c.timezone),
            must_change_password=u.must_change_password,
        )


class LoginIn(CamelModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=200)


class PasswordIn(CamelModel):
    password: str = Field(max_length=200)


class MemberOut(CamelModel):
    id: str
    name: str
    email: str
    role: Role
    status: MemberStatus
    last_login_at: UtcDatetime | None
    created_at: UtcDatetime

    @classmethod
    def of(cls, user: User) -> MemberOut:
        return cls(
            id=user.id,
            name=user.name,
            email=user.email,
            role=user.role,
            status=user.status,
            last_login_at=user.last_login_at,
            created_at=user.created_at,
        )


class NewMemberIn(CamelModel):
    name: str = Field(min_length=3, max_length=80)
    email: EmailStr
    role: Role
    temporary_password: str = Field(max_length=200)


class MemberPatchIn(CamelModel):
    role: Role | None = None
    active: bool | None = None


class ResetPasswordIn(CamelModel):
    temporary_password: str = Field(max_length=200)


class AssigneeOut(CamelModel):
    id: str
    name: str
