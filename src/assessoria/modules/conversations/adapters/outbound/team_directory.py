"""Diretório da equipe sobre o módulo de identidade (pela porta dele, sem tocar nas tabelas)."""

from __future__ import annotations

from collections.abc import Sequence

from assessoria.modules.conversations.application.ports import Member
from assessoria.modules.identity.application.ports import UnitOfWorkFactory


class IdentityTeamDirectory:
    def __init__(self, uow: UnitOfWorkFactory) -> None:
        self._uow = uow

    async def get(self, company_id: str, user_id: str) -> Member | None:
        async with self._uow() as uow:
            user = await uow.users.get(user_id)
        if user is None or user.company_id != company_id:
            return None
        return Member(user.id, user.name, user.active)

    async def names(self, company_id: str, user_ids: Sequence[str]) -> dict[str, str]:
        if not user_ids:
            return {}
        async with self._uow() as uow:
            users = await uow.users.list_by_company(company_id)
        wanted = set(user_ids)
        return {u.id: u.name for u in users if u.id in wanted}
