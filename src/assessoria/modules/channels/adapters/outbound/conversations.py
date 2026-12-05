"""Os canais entregando as mensagens ao módulo de conversas (a mesma regra do chat do site)."""

from __future__ import annotations

from collections.abc import Sequence

from assessoria.modules.channels.application.ports import AudioProblem, Inbound, ReceivedAudio, ReceivedMedia
from assessoria.modules.conversations.application.customer_chat import CustomerChatService
from assessoria.modules.conversations.domain import models as conversations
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

    async def receive_audio(
        self,
        company_id: str,
        channel: str,
        handle: str,
        name: str,
        audio: ReceivedAudio,
        transcript: str | None,
        problem: AudioProblem | None,
    ) -> Inbound:
        # Só o tamanho e a duração: o `ref` (como baixar) não sai do módulo de canais.
        media = Media(MediaKind.AUDIO, audio.size_bytes, audio.seconds)
        created = await self._chat.receive_audio_from_channel(
            company_id,
            Channel(channel),
            handle,
            name,
            media,
            transcript,
            conversations.AudioProblem(problem) if problem else None,
        )
        return _inbound(created)


def _inbound(created: list[Message]) -> Inbound:
    replies = [m.text for m in created if m.author is Author.BOT]
    # O transbordo automático deixa uma mensagem de sistema na conversa.
    handed_off = any(m.author is Author.SYSTEM for m in created)
    return Inbound(replies, handed_off)
