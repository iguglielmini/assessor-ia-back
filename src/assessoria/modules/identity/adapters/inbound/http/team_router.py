"""Rotas da equipe. As regras ficam no TeamService; aqui só entra e sai JSON."""

from __future__ import annotations

from fastapi import APIRouter

from assessoria.modules.identity.application.team import MemberPatch, NewMember

from .dependencies import ActorDep, ContainerDep
from .schemas import AssigneeOut, MemberOut, MemberPatchIn, NewMemberIn, ResetPasswordIn

router = APIRouter(prefix="/team", tags=["team"])


@router.get("/members")
async def list_members(actor: ActorDep, container: ContainerDep) -> list[MemberOut]:
    return [MemberOut.of(u) for u in await container.team.list_members(actor)]


@router.post("/members", status_code=201)
async def create_member(body: NewMemberIn, actor: ActorDep, container: ContainerDep) -> MemberOut:
    user = await container.team.create_member(
        actor, NewMember(body.name, body.email, body.role, body.temporary_password)
    )
    return MemberOut.of(user)


@router.patch("/members/{member_id}")
async def update_member(member_id: str, body: MemberPatchIn, actor: ActorDep, container: ContainerDep) -> MemberOut:
    user = await container.team.update_member(actor, member_id, MemberPatch(role=body.role, active=body.active))
    return MemberOut.of(user)


@router.post("/members/{member_id}/reset-password")
async def reset_password(member_id: str, body: ResetPasswordIn, actor: ActorDep, container: ContainerDep) -> MemberOut:
    return MemberOut.of(await container.team.reset_password(actor, member_id, body.temporary_password))


@router.get("/assignees")
async def list_assignees(actor: ActorDep, container: ContainerDep) -> list[AssigneeOut]:
    return [AssigneeOut(id=a.id, name=a.name) for a in await container.team.list_assignees(actor)]
