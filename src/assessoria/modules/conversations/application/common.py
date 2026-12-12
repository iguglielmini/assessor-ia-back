"""Peças usadas pelos dois serviços de conversa: carimbo de tempo e mensagens de sistema."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

from assessoria.shared.domain.ids import new_id
from assessoria.shared.domain.ports import Clock

from ..domain.models import Author, Conversation, Media, Message

CONVERSATION_NOT_FOUND = ("Não encontramos essa conversa.", "conversation_not_found")


class Stamper:
    """Horários estritamente crescentes dentro de um caso de uso.

    Várias mensagens gravadas na mesma requisição (aviso, pergunta, resposta, transbordo) teriam o
    mesmo horário; somar um microssegundo mantém a ordem da conversa sem uma coluna de sequência.
    """

    def __init__(self, clock: Clock) -> None:
        self._last: datetime | None = None
        self._clock = clock

    def next(self) -> datetime:
        now = self._clock.now()
        if self._last is not None and now <= self._last:
            now = self._last + timedelta(microseconds=1)
        self._last = now
        return now


def not_before(conversation: Conversation, message: Message) -> Message:
    """Uma mensagem nova nunca fica antes da última da conversa (relógios de réplicas podem divergir)."""
    floor = conversation.last_message_at + timedelta(microseconds=1)
    return message if message.created_at >= floor else replace(message, created_at=floor)


def new_message(
    conversation: Conversation,
    author: Author,
    text: str,
    at: datetime,
    *,
    author_user_id: str | None = None,
    author_name: str | None = None,
    agent_label: str | None = None,
    media: Media | None = None,
    run_id: str | None = None,
) -> Message:
    return Message(
        id=new_id("m"),
        conversation_id=conversation.id,
        company_id=conversation.company_id,
        author=author,
        text=text,
        created_at=at,
        author_user_id=author_user_id,
        author_name=author_name,
        agent_label=agent_label,
        media=media,
        run_id=run_id,
    )
