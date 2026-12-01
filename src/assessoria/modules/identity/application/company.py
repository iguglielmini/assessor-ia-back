"""Dados da empresa que o administrador pode mudar. Por enquanto, o nome."""

from __future__ import annotations

from dataclasses import replace

from assessoria.shared.domain.errors import Forbidden, InvalidInput, NotFound
from assessoria.shared.domain.permissions import Permission

from ..domain.models import Actor, Company
from .ports import UnitOfWorkFactory

MAX_COMPANY_NAME = 80


class CompanyService:
    def __init__(self, uow: UnitOfWorkFactory) -> None:
        self._uow = uow

    async def rename(self, actor: Actor, name: str) -> Company:
        if Permission.COMPANY_MANAGE not in actor.permissions:
            raise Forbidden()
        name = " ".join(name.split())
        if not 2 <= len(name) <= MAX_COMPANY_NAME:
            raise InvalidInput(f"Dê à empresa um nome de 2 a {MAX_COMPANY_NAME} caracteres.", code="invalid_name")
        async with self._uow() as uow:
            company = await uow.companies.get(actor.company.id)
            if company is None:  # pragma: no cover - a sessão garante que a empresa existe
                raise NotFound("Empresa não encontrada.", code="company_not_found")
            company = replace(company, name=name)
            await uow.companies.save(company)
            await uow.commit()
        return company
