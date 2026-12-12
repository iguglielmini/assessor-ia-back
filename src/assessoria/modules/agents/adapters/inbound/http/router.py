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
    VersionOut,
    VersionSummaryOut,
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


@router.delete("/specialists/{specialist_id}")
async def remove_specialist(specialist_id: str, actor: ActorDep, container: ContainerDep) -> AgentsConfigOut:
    """Exclui o assistente: na hora, se nunca foi ao ar; senão, na próxima publicação (decisão 0022)."""
    return AgentsConfigOut.of(await container.agents.remove_specialist(actor, specialist_id))


@router.post("/specialists/{specialist_id}/keep")
async def keep_specialist(specialist_id: str, actor: ActorDep, container: ContainerDep) -> AgentsConfigOut:
    """Desfaz a remoção pendente."""
    return AgentsConfigOut.of(await container.agents.keep_specialist(actor, specialist_id))


@router.post("/discard")
async def discard_changes(actor: ActorDep, container: ContainerDep) -> AgentsConfigOut:
    """Descarta o rascunho: tudo volta a ser o que está no ar."""
    return AgentsConfigOut.of(await container.agents.discard_changes(actor))


@router.get("/versions")
async def list_versions(actor: ActorDep, container: ContainerDep) -> list[VersionSummaryOut]:
    return [VersionSummaryOut.of(v) for v in await container.agents.versions(actor)]


@router.get("/versions/{version}")
async def get_version(version: int, actor: ActorDep, container: ContainerDep) -> VersionOut:
    return VersionOut.of(await container.agents.version(actor, version))


@router.post("/versions/{version}/restore")
async def restore_version(version: int, actor: ActorDep, container: ContainerDep) -> AgentsConfigOut:
    """Carrega a versão no rascunho; vai para o atendimento só quando alguém colocar no ar."""
    return AgentsConfigOut.of(await container.agents.restore_version(actor, version))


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
