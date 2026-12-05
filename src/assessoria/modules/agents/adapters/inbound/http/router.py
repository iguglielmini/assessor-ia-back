"""Rotas da tela de Agentes. As regras ficam no AgentsService."""

from __future__ import annotations

from fastapi import APIRouter

from assessoria.modules.identity.adapters.inbound.http.dependencies import ActorDep, ContainerDep

from .schemas import (
    AgentsConfigOut,
    RouterConfigIn,
    SimulatorIn,
    SpecialistDraftIn,
    SpecialistOut,
    SuggestIn,
    SuggestOut,
    TestReplyOut,
)

router = APIRouter(prefix="/agents", tags=["agents"])


@router.get("")
async def get_config(actor: ActorDep, container: ContainerDep) -> AgentsConfigOut:
    return AgentsConfigOut.of(await container.agents.config(actor))


@router.put("/router")
async def save_router(body: RouterConfigIn, actor: ActorDep, container: ContainerDep) -> AgentsConfigOut:
    keep = body.handoff_rules.always_human is None
    return AgentsConfigOut.of(await container.agents.save_router(actor, body.to_domain(), keep_always_human=keep))


@router.post("/specialists", status_code=201)
async def create_specialist(body: SpecialistDraftIn, actor: ActorDep, container: ContainerDep) -> SpecialistOut:
    return SpecialistOut.of(await container.agents.create_specialist(actor, body.to_domain()))


@router.put("/specialists/{specialist_id}")
async def save_specialist(
    specialist_id: str, body: SpecialistDraftIn, actor: ActorDep, container: ContainerDep
) -> SpecialistOut:
    return SpecialistOut.of(await container.agents.save_specialist(actor, specialist_id, body.to_domain()))


@router.post("/publish")
async def publish(actor: ActorDep, container: ContainerDep) -> AgentsConfigOut:
    return AgentsConfigOut.of(await container.agents.publish(actor))


@router.post("/test")
async def test(body: SimulatorIn, actor: ActorDep, container: ContainerDep) -> TestReplyOut:
    return TestReplyOut.of(await container.agents.test(actor, body.version, body.lines(), body.text))


@router.post("/suggest")
async def suggest(body: SuggestIn, actor: ActorDep, container: ContainerDep) -> SuggestOut:
    """A IA sugere os assuntos e as perguntas de exemplo a partir dos documentos das bases."""
    suggestion = await container.agent_suggestions.suggest(actor, body.name, body.base_ids)
    return SuggestOut(intent=suggestion.intent, examples=list(suggestion.examples))
