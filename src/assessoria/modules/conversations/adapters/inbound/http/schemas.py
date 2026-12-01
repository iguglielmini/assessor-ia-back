"""Contratos HTTP das conversas. Os mesmos campos dos schemas zod do front
(`src/features/conversations/types.ts`)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from assessoria.modules.conversations.application.inbox import ConversationDetailView, ConversationView
from assessoria.modules.conversations.domain.models import (
    MAX_MESSAGE_LENGTH,
    MAX_NOTE_LENGTH,
    Author,
    Channel,
    Handoff,
    HandoffOrigin,
    HandoffReason,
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


class MessageOut(CamelModel):
    id: str
    author: Author
    text: str
    created_at: UtcDatetime
    author_name: str | None
    agent_label: str | None

    @classmethod
    def of(cls, m: Message) -> MessageOut:
        return cls(
            id=m.id,
            author=m.author,
            text=m.text,
            created_at=m.created_at,
            author_name=m.author_name,
            agent_label=m.agent_label,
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
