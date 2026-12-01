"""Casos de uso da equipe.

Regras (as mesmas que o front mostra antes de tentar):
- só administrador cria, promove ou altera administradores;
- ninguém altera o próprio perfil ou acesso;
- a empresa nunca fica sem um administrador ativo;
- e-mail é único;
- desativar ou redefinir a senha derruba as sessões abertas da pessoa;
- desativar devolve para a fila as conversas que estavam com a pessoa.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from assessoria.shared.domain.errors import Conflict, Forbidden, InvalidInput, NotFound
from assessoria.shared.domain.ids import new_id
from assessoria.shared.domain.permissions import Permission, Role
from assessoria.shared.domain.ports import Clock

from ..domain.models import Actor, User
from ..domain.password_policy import check_password
from .ports import AssignmentReleaser, PasswordHasher, UnitOfWork, UnitOfWorkFactory


@dataclass(frozen=True, slots=True)
class NewMember:
    name: str
    email: str
    role: Role
    temporary_password: str


@dataclass(frozen=True, slots=True)
class MemberPatch:
    role: Role | None = None
    active: bool | None = None


@dataclass(frozen=True, slots=True)
class Assignee:
    id: str
    name: str


class TeamService:
    def __init__(
        self,
        uow: UnitOfWorkFactory,
        hasher: PasswordHasher,
        clock: Clock,
        releaser: AssignmentReleaser | None = None,
    ) -> None:
        self._uow = uow
        self._hasher = hasher
        self._clock = clock
        self._releaser = releaser

    async def list_members(self, actor: Actor) -> Sequence[User]:
        _require(actor, Permission.TEAM_MANAGE)
        async with self._uow() as uow:
            return await uow.users.list_by_company(actor.company.id)

    async def list_assignees(self, actor: Actor) -> list[Assignee]:
        """Quem pode receber uma conversa transferida: só quem tem acesso."""
        async with self._uow() as uow:
            users = await uow.users.list_by_company(actor.company.id)
            return [Assignee(u.id, u.name) for u in users if u.active]

    async def create_member(self, actor: Actor, data: NewMember) -> User:
        _require(actor, Permission.TEAM_MANAGE)
        _require_admin_rights(actor, data.role)
        name = data.name.strip()
        if len(name) < 3:
            raise InvalidInput("Informe o nome completo.", code="invalid_name")
        check_password(data.temporary_password)
        email = data.email.strip().lower()
        async with self._uow() as uow:
            if await uow.users.get_by_email(email):
                raise Conflict("Já existe alguém com este e-mail na equipe.", code="email_taken")
            user = User(
                id=new_id("u"),
                company_id=actor.company.id,
                name=name,
                email=email,
                role=data.role,
                password_hash=self._hasher.hash(data.temporary_password),
                must_change_password=True,
                active=True,
                created_at=self._clock.now(),
            )
            await uow.users.add(user)
            await uow.commit()
            return user

    async def update_member(self, actor: Actor, member_id: str, patch: MemberPatch) -> User:
        _require(actor, Permission.TEAM_MANAGE)
        async with self._uow() as uow:
            user = await _find(uow, actor, member_id)
            _require_admin_rights(actor, user.role, patch.role)
            if user.id == actor.user.id:
                raise Conflict("Você não pode mudar o seu próprio perfil ou acesso.", code="self_change")

            loses_admin = (
                user.role is Role.ADMIN
                and user.active
                and ((patch.role is not None and patch.role is not Role.ADMIN) or patch.active is False)
            )
            if loses_admin:
                users = await uow.users.list_by_company(actor.company.id)
                if sum(1 for u in users if u.role is Role.ADMIN and u.active) <= 1:
                    raise Conflict(
                        "A empresa precisa de pelo menos um administrador ativo. Promova outra pessoa antes.",
                        code="last_admin",
                    )

            loses_access = user.active and patch.active is False
            changes: dict[str, object] = {}
            if patch.role is not None:
                changes["role"] = patch.role
            if patch.active is not None:
                changes["active"] = patch.active
            user = user.with_changes(**changes)
            await uow.users.save(user)
            if patch.active is False:
                await uow.sessions.revoke_all_for_user(user.id, self._clock.now())
            await uow.commit()
        if loses_access and self._releaser is not None:
            # Depois do commit: o acesso já caiu; devolver as conversas é idempotente e pode ser refeito.
            await self._releaser.release_assignments(user.company_id, user.id, user.name)
        return user

    async def reset_password(self, actor: Actor, member_id: str, temporary_password: str) -> User:
        _require(actor, Permission.TEAM_MANAGE)
        async with self._uow() as uow:
            user = await _find(uow, actor, member_id)
            _require_admin_rights(actor, user.role)
            if user.id == actor.user.id:
                raise Conflict("Para a sua senha, use o seu perfil.", code="self_change")
            if not user.active:
                raise Conflict("Reative o acesso antes.", code="member_disabled")
            check_password(temporary_password)
            user = user.with_changes(password_hash=self._hasher.hash(temporary_password), must_change_password=True)
            await uow.users.save(user)
            await uow.sessions.revoke_all_for_user(user.id, self._clock.now())
            await uow.commit()
            return user


def _require(actor: Actor, permission: Permission) -> None:
    if permission not in actor.permissions:
        raise Forbidden()


def _require_admin_rights(actor: Actor, *roles: Role | None) -> None:
    """Gerente cuida de gerentes e funcionários. Administradores, só outro administrador."""
    if Role.ADMIN in roles and Permission.TEAM_MANAGE_ADMINS not in actor.permissions:
        raise Forbidden("Só um administrador pode cadastrar ou alterar administradores.", code="admin_only")


async def _find(uow: UnitOfWork, actor: Actor, member_id: str) -> User:
    user = await uow.users.get(member_id)
    # Outra empresa é tratada como inexistente: não revela que o id existe.
    if user is None or user.company_id != actor.company.id:
        raise NotFound("Essa pessoa não está mais na equipe.", code="member_not_found")
    return user
