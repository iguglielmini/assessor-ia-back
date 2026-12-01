"""Rotas da tela de Inteligência artificial. As regras ficam no AiService."""

from __future__ import annotations

from fastapi import APIRouter

from assessoria.modules.ai.application.service import UsagePeriod
from assessoria.modules.ai.domain.models import ProviderId
from assessoria.modules.identity.adapters.inbound.http.dependencies import ActorDep, ContainerDep
from assessoria.shared.domain.errors import InvalidInput
from assessoria.shared.domain.llm import Stage

from .schemas import AiConfigOut, BudgetIn, KeyIn, StageConfigIn, UsageOut

router = APIRouter(prefix="/ai", tags=["ai"])


@router.get("/config")
async def get_config(actor: ActorDep, container: ContainerDep) -> AiConfigOut:
    return AiConfigOut.of(await container.ai.config(actor))


@router.get("/usage")
async def get_usage(actor: ActorDep, container: ContainerDep, period: UsagePeriod = UsagePeriod.MONTH) -> UsageOut:
    return UsageOut.of(await container.ai.usage(actor, period))


@router.put("/providers/{provider}")
async def save_key(provider: ProviderId, body: KeyIn, actor: ActorDep, container: ContainerDep) -> AiConfigOut:
    return AiConfigOut.of(await container.ai.save_key(actor, provider, body.key))


@router.delete("/providers/{provider}")
async def remove_key(provider: ProviderId, actor: ActorDep, container: ContainerDep) -> AiConfigOut:
    return AiConfigOut.of(await container.ai.remove_key(actor, provider))


@router.put("/stages/{stage}")
async def save_stage(stage: Stage, body: StageConfigIn, actor: ActorDep, container: ContainerDep) -> AiConfigOut:
    if body.stage is not stage:
        raise InvalidInput("A etapa do endereço e a do corpo precisam ser a mesma.", code="stage_mismatch")
    return AiConfigOut.of(await container.ai.save_stage(actor, stage, body.model_id, body.fallback_model_id))


@router.put("/budget")
async def save_budget(body: BudgetIn, actor: ActorDep, container: ContainerDep) -> AiConfigOut:
    return AiConfigOut.of(await container.ai.save_budget(actor, body.monthly_limit, body.on_limit))
