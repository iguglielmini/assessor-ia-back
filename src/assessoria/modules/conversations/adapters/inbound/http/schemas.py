"""Contratos HTTP das conversas. Os mesmos campos dos schemas zod do front
(`src/features/conversations/types.ts`)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from assessoria.modules.conversations.application.inbox import (
    Attention,
    AttentionItem,
    AttentionKind,
    ConversationDetailView,
    ConversationView,
)
from assessoria.modules.conversations.domain.models import (
    MAX_MESSAGE_LENGTH,
    MAX_NOTE_LENGTH,
    Author,
    Channel,
    Handoff,
    HandoffOrigin,
    HandoffReason,
    MediaKind,
    Message,
    Mode,
)
from assessoria.shared.infrastructure.http.schemas import CamelModel, UtcDatetime


class PersonRefOut(CamelModel):
    id: str
    name: str


class HandoffOut(CamelModel):
    origin: HandoffOrigin
    reason: HandoffReason
    note: str | None
    requested_by: str | None
    at: UtcDatetime

    @classmethod
    def of(cls, h: Handoff) -> HandoffOut:
        return cls(origin=h.origin, reason=h.reason, note=h.note, requested_by=h.requested_by_name, at=h.at)


class ConversationSummaryOut(CamelModel):
    id: str
    contact_name: str
    channel: Channel
    last_message: str
    last_message_at: UtcDatetime
    mode: Mode
    assignee: PersonRefOut | None
    handoff: HandoffOut | None

    @classmethod
    def of(cls, v: ConversationView) -> ConversationSummaryOut:
        c = v.conversation
        return cls(
            id=c.id,
            contact_name=v.contact.name,
            channel=c.channel,
            last_message=v.last_message_text,
            last_message_at=c.last_message_at,
            mode=c.mode,
            assignee=PersonRefOut(id=v.assignee.id, name=v.assignee.name) if v.assignee else None,
            handoff=HandoffOut.of(v.handoff) if v.handoff else None,
        )


class MediaOut(CamelModel):
    """Arquivo do cliente que não foi lido (decisão 0017) ou áudio transcrito e descartado (decisão 0018):
    sem nome, endereço, miniatura nem player."""

    kind: MediaKind
    size_bytes: int | None
    #: Duração do áudio, em segundos. None nos outros tipos e quando o canal não informa.
    duration_seconds: int | None
    #: Áudio cujo `text` é a transcrição automática. False nos outros tipos e no áudio não transcrito.
    transcribed: bool


class MessageOut(CamelModel):
    id: str
    author: Author
    text: str
    created_at: UtcDatetime
    author_name: str | None
    agent_label: str | None
    media: MediaOut | None
    #: Resposta do bot: o atendimento, para o raio-x (só um id, sem dado do cliente).
    run_id: str | None = None

    @classmethod
    def of(cls, m: Message) -> MessageOut:
        return cls(
            id=m.id,
            author=m.author,
            text=m.text,
            created_at=m.created_at,
            author_name=m.author_name,
            agent_label=m.agent_label,
            media=MediaOut(
                kind=m.media.kind,
                size_bytes=m.media.size_bytes,
                duration_seconds=m.media.duration_seconds,
                transcribed=m.transcribed,
            )
            if m.media
            else None,
            run_id=m.run_id,
        )


class ConversationDetailOut(ConversationSummaryOut):
    #: Sempre mascarado (LGPD): o valor completo só é decifrado dentro da API, para enviar.
    contact_handle: str
    messages: list[MessageOut]

    @classmethod
    def of_detail(cls, d: ConversationDetailView) -> ConversationDetailOut:
        summary = ConversationSummaryOut.of(d.summary)
        return cls(
            **summary.model_dump(),
            contact_handle=d.summary.contact.masked_handle,
            messages=[MessageOut.of(m) for m in d.messages],
        )


class AttentionHandoffOut(CamelModel):
    """Sem a nota: é texto livre e pode ter dado pessoal, e o aviso aparece fora da tela de conversas."""

    origin: HandoffOrigin
    reason: HandoffReason
    requested_by: str | None


class AttentionItemOut(CamelModel):
    """Um aviso. Nunca leva texto de mensagem (pode aparecer na notificação do sistema, com a tela bloqueada)."""

    conversation_id: str
    contact_name: str
    channel: Channel
    kind: AttentionKind
    since: UtcDatetime
    handoff: AttentionHandoffOut | None

    @classmethod
    def of(cls, item: AttentionItem) -> AttentionItemOut:
        h = item.view.handoff
        return cls(
            conversation_id=item.view.conversation.id,
            contact_name=item.view.contact.name,
            channel=item.view.conversation.channel,
            kind=item.kind,
            since=item.since,
            handoff=AttentionHandoffOut(origin=h.origin, reason=h.reason, requested_by=h.requested_by_name)
            if h
            else None,
        )


class AttentionOut(CamelModel):
    #: Na fila da empresa.
    queue: int
    #: Conversas da pessoa em que a última mensagem é do cliente.
    awaiting_reply: int
    #: Transferidas para a pessoa por outra, sem nenhuma mensagem desde então.
    assigned: int
    items: list[AttentionItemOut]

    @classmethod
    def of(cls, attention: Attention) -> AttentionOut:
        return cls(
            queue=attention.count(AttentionKind.QUEUE),
            awaiting_reply=attention.count(AttentionKind.AWAITING_REPLY),
            assigned=attention.count(AttentionKind.ASSIGNED),
            items=[AttentionItemOut.of(item) for item in attention.items],
        )


class HandoffIn(CamelModel):
    reason: HandoffReason
    note: str | None = Field(default=None, max_length=MAX_NOTE_LENGTH)
    #: "queue", "me" ou o id de alguém da equipe.
    assign_to: str = Field(min_length=1, max_length=40)
    notify_customer: bool


class MessageIn(CamelModel):
    text: str = Field(min_length=1, max_length=MAX_MESSAGE_LENGTH)


# ---------- widget (site da empresa) ----------


class WidgetStartIn(CamelModel):
    name: str | None = Field(default=None, max_length=80)


class WidgetStartOut(CamelModel):
    #: Guardado pelo widget e enviado em `Authorization: Bearer <token>`.
    token: str
    assistant_name: str


class WidgetMessageOut(CamelModel):
    """O que o visitante vê: sem rótulo de agente nem mensagens internas."""

    id: str
    author: Literal["customer", "bot", "agent"]
    text: str
    created_at: UtcDatetime
    author_name: str | None

    @classmethod
    def of(cls, m: Message) -> WidgetMessageOut:
        return cls(
            id=m.id,
            author=m.author.value,
            text=m.text,
            created_at=m.created_at,
            author_name=m.author_name,
        )


class WidgetMessagesOut(CamelModel):
    messages: list[WidgetMessageOut]
