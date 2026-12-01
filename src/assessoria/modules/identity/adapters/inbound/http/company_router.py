"""Rota para renomear a empresa (tela Configurações)."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import Field

from assessoria.shared.infrastructure.http.schemas import CamelModel

from .dependencies import ActorDep, ContainerDep
from .schemas import CompanyOut

router = APIRouter(prefix="/company", tags=["company"])


class CompanyPatchIn(CamelModel):
    name: str = Field(max_length=200)


@router.patch("")
async def rename_company(body: CompanyPatchIn, actor: ActorDep, container: ContainerDep) -> CompanyOut:
    company = await container.company.rename(actor, body.name)
    return CompanyOut(id=company.id, name=company.name, segment=company.segment, timezone=company.timezone)
