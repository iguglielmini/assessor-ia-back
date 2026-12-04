"""Rotas da caixa de conversas (equipe). As regras ficam no InboxService."""

from __future__ import annotations

from fastapi import APIRouter

from assessoria.modules.conversations.application.inbox import HandoffRequest, InboxFilter
from assessoria.modules.identity.adapters.inbound.http.dependencies import ActorDep, ContainerDep

from .schemas import AttentionOut, ConversationDetailOut, ConversationSummaryOut, HandoffIn, MessageIn

router = APIRouter(prefix="/conversations", tags=["conversations"])


@router.get("")
async def list_conversations(
    actor: ActorDep, container: ContainerDep, filter: InboxFilter = InboxFilter.ALL
) -> list[ConversationSummaryOut]:
    return [ConversationSummaryOut.of(v) for v in await container.inbox.list_inbox(actor, filter)]


@router.get("/attention")
async def attention(actor: ActorDep, container: ContainerDep) -> AttentionOut:
    """O que precisa de quem está logado: fila, respostas pendentes e transferências recebidas (sem texto)."""
    return AttentionOut.of(await container.inbox.attention(actor))


@router.get("/{conversation_id}")
async def get_conversation(conversation_id: str, actor: ActorDep, container: ContainerDep) -> ConversationDetailOut:
    return ConversationDetailOut.of_detail(await container.inbox.get(actor, conversation_id))


@router.post("/{conversation_id}/handoff")
async def handoff(
    conversation_id: str, body: HandoffIn, actor: ActorDep, container: ContainerDep
) -> ConversationDetailOut:
    request = HandoffRequest(body.reason, body.assign_to, body.notify_customer, body.note)
    return ConversationDetailOut.of_detail(await container.inbox.handoff(actor, conversation_id, request))


@router.post("/{conversation_id}/take-over")
async def take_over(conversation_id: str, actor: ActorDep, container: ContainerDep) -> ConversationDetailOut:
    return ConversationDetailOut.of_detail(await container.inbox.take_over(actor, conversation_id))


@router.post("/{conversation_id}/return-to-bot")
async def return_to_bot(conversation_id: str, actor: ActorDep, container: ContainerDep) -> ConversationDetailOut:
    return ConversationDetailOut.of_detail(await container.inbox.return_to_bot(actor, conversation_id))


@router.post("/{conversation_id}/messages")
async def send_message(
    conversation_id: str, body: MessageIn, actor: ActorDep, container: ContainerDep
) -> ConversationDetailOut:
    return ConversationDetailOut.of_detail(await container.inbox.send_message(actor, conversation_id, body.text))
