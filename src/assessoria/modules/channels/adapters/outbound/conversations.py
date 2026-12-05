"""Os canais entregando as mensagens ao módulo de conversas (a mesma regra do chat do site)."""

from __future__ import annotations

from collections.abc import Sequence

from assessoria.modules.channels.application.ports import Inbound, ReceivedMedia
from assessoria.modules.conversations.application.customer_chat import CustomerChatService
from assessoria.modules.conversations.domain.models import Author, Channel, Media, MediaKind, Message


class ConversationsInbox:
    def __init__(self, chat: CustomerChatService) -> None:
        self._chat = chat

    async def receive(self, company_id: str, channel: str, handle: str, name: str, text: str) -> Inbound:
        created = await self._chat.receive_from_channel(company_id, Channel(channel), handle, name, text)
        return _inbound(created)

    async def receive_media(
        self,
        company_id: str,
        channel: str,
        handle: str,
        name: str,
        media: Sequence[ReceivedMedia],
        caption: str | None,
    ) -> Inbound:
        items = [Media(MediaKind(m.kind), m.size_bytes) for m in media]
        created = await self._chat.receive_media_from_channel(
            company_id, Channel(channel), handle, name, items, caption
        )
        return _inbound(created)


def _inbound(created: list[Message]) -> Inbound:
    replies = [m.text for m in created if m.author is Author.BOT]
    # O transbordo automático deixa uma mensagem de sistema na conversa.
    handed_off = any(m.author is Author.SYSTEM for m in created)
    return Inbound(replies, handed_off)
