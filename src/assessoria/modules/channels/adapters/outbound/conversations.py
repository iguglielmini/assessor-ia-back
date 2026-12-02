"""Os canais entregando as mensagens ao módulo de conversas (a mesma regra do chat do site)."""

from __future__ import annotations

from assessoria.modules.channels.application.ports import Inbound
from assessoria.modules.conversations.application.customer_chat import CustomerChatService
from assessoria.modules.conversations.domain.models import Author, Channel


class ConversationsInbox:
    def __init__(self, chat: CustomerChatService) -> None:
        self._chat = chat

    async def receive(self, company_id: str, channel: str, handle: str, name: str, text: str) -> Inbound:
        created = await self._chat.receive_from_channel(company_id, Channel(channel), handle, name, text)
        replies = [m.text for m in created if m.author is Author.BOT]
        # O transbordo automático deixa uma mensagem de sistema na conversa.
        handed_off = any(m.author is Author.SYSTEM for m in created)
        return Inbound(replies, handed_off)
