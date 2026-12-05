"""Telegram: ler as mensagens novas do bot, passar ao atendimento e mandar as respostas.

A leitura é por busca contínua (`getUpdates`), não por webhook: funciona sem endereço público,
inclusive no computador de quem desenvolve. Cada leitura avança o `update_offset`, então uma
mensagem não é lida duas vezes.

Mensagens de clientes diferentes são atendidas em paralelo (o agente pode levar até ~30 s); as do
mesmo cliente, em ordem.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import re
import time
from collections.abc import Sequence
from dataclasses import replace

from assessoria.shared.domain.errors import DomainError
from assessoria.shared.domain.ids import new_id
from assessoria.shared.domain.ports import Clock

from ..domain.models import ChannelEvent, ChannelStatus, EventKind, TelegramChat, TelegramConnection
from .audio import AudioReception
from .media import media_result, media_summary
from .ports import (
    ChannelsUnitOfWorkFactory,
    CustomerInbox,
    DownloadFailed,
    ReceivedAudio,
    TelegramApi,
    TelegramRejected,
    TelegramUnavailable,
    TelegramUpdate,
)

logger = logging.getLogger(__name__)

TELEGRAM = "telegram"
#: Limite do Telegram por mensagem.
MAX_MESSAGE = 4096
NOT_TEXT_REPLY = "Por enquanto eu só consigo ler mensagens de texto. Pode escrever a sua dúvida?"
REJECTED_MESSAGE = (
    "O Telegram recusou o token do bot. Ele pode ter sido trocado no BotFather. Conecte de novo com o token novo."
)
FAILED_REPLY = "Tive um problema para responder agora. Pode mandar de novo em instantes?"

_BOLD = re.compile(r"\*\*(.+?)\*\*")
_BULLET = re.compile(r"^(\s*)[-*]\s+", re.M)


def to_telegram_html(text: str) -> str:
    """A formatação das respostas (**negrito** e listas com "- ") no HTML que o Telegram aceita."""
    escaped = html.escape(text, quote=False)
    return _BULLET.sub(r"\1• ", _BOLD.sub(r"<b>\1</b>", escaped))


def telegram_chunks(text: str) -> list[str]:
    """Quebra respostas longas em mensagens de até 4096 caracteres, sem cortar parágrafo ao meio."""
    chunks: list[str] = []
    current = ""
    for paragraph in to_telegram_html(text).split("\n\n"):
        candidate = f"{current}\n\n{paragraph}" if current else paragraph
        if len(candidate) <= MAX_MESSAGE:
            current = candidate
            continue
        if current:
            chunks.append(current)
        while len(paragraph) > MAX_MESSAGE:
            chunks.append(paragraph[:MAX_MESSAGE])
            paragraph = paragraph[MAX_MESSAGE:]
        current = paragraph
    if current:
        chunks.append(current)
    return chunks


async def send_text(api: TelegramApi, token: str, chat_id: str, text: str) -> None:
    for chunk in telegram_chunks(text):
        await api.send_message(token, chat_id, chunk)


def _seconds(started: float) -> str:
    return f"{time.perf_counter() - started:.1f}".replace(".", ",")


class TelegramPoller:
    def __init__(
        self,
        uow: ChannelsUnitOfWorkFactory,
        api: TelegramApi,
        inbox: CustomerInbox,
        clock: Clock,
        audio: AudioReception,
    ) -> None:
        self._uow = uow
        self._api = api
        self._inbox = inbox
        self._clock = clock
        self._audio_reception = audio

    async def connected(self) -> Sequence[str]:
        async with self._uow() as uow:
            return await uow.telegram.connected()

    async def poll(self, company_id: str, wait_seconds: int = 25) -> bool:
        """Lê e atende as mensagens novas. Devolve False quando o Telegram dessa empresa não está mais ativo.

        `TelegramUnavailable` sobe: quem chama espera um pouco e tenta de novo.
        """
        async with self._uow() as uow:
            connection = await uow.telegram.get(company_id)
        if connection is None or not connection.receiving:
            return False
        try:
            updates = await self._api.get_updates(connection.token, connection.update_offset, wait_seconds)
        except TelegramRejected:
            await self._mark_rejected(connection)
            return False
        if not updates:
            return True

        by_chat: dict[str, list[TelegramUpdate]] = {}
        for update in updates:
            if update.chat_id is not None:
                by_chat.setdefault(update.chat_id, []).append(update)
        handled = await asyncio.gather(*(self._chat(connection, chat_id, chat) for chat_id, chat in by_chat.items()))
        events = [event for chat_events in handled for event in chat_events]

        last = next((u for u in reversed(updates) if u.chat_id is not None), None)
        async with self._uow() as uow:
            current = await uow.telegram.get(company_id)
            # Desconectou ou trocou de bot enquanto o agente respondia: não mexe na conexão nova.
            if current is not None and current.token == connection.token:
                updated = replace(current, update_offset=max(u.update_id for u in updates) + 1)
                if last is not None and last.chat_id is not None:
                    chat = TelegramChat(last.chat_id, last.name)
                    updated = replace(updated, last_chat=chat, last_message_at=self._clock.now())
                await uow.telegram.save(updated)
            for event in events:
                await uow.events.add(event)
            await uow.commit()
        return True

    async def _chat(
        self, connection: TelegramConnection, chat_id: str, updates: list[TelegramUpdate]
    ) -> list[ChannelEvent]:
        return [await self._one(connection, chat_id, update) for update in updates]

    async def _one(self, connection: TelegramConnection, chat_id: str, update: TelegramUpdate) -> ChannelEvent:
        started = time.perf_counter()
        token = connection.token
        try:
            if update.media:
                return await self._media(connection, chat_id, update)
            if update.audio is not None:
                return await self._audio(connection, chat_id, update, update.audio)
            if update.text is None or not update.text.strip():
                await send_text(self._api, token, chat_id, NOT_TEXT_REPLY)
                return self._event(connection, EventKind.RECEIVED, "Mensagem sem texto pelo Telegram", "Pedimos texto")
            try:
                inbound = await self._inbox.receive(connection.company_id, TELEGRAM, chat_id, update.name, update.text)
            except DomainError as error:  # mensagem longa demais, por exemplo: o cliente fica sabendo
                await send_text(self._api, token, chat_id, error.message)
                return self._event(connection, EventKind.RECEIVED, "Mensagem pelo Telegram", "Não aceita")
            for reply in inbound.replies:
                await send_text(self._api, token, chat_id, reply)
        except (TelegramUnavailable, TelegramRejected):
            logger.warning("falha ao responder no Telegram (empresa %s)", connection.company_id)
            return self._event(connection, EventKind.SEND_FAILED, "Resposta pelo Telegram", "Não foi entregue")
        except Exception:  # um erro numa conversa não derruba a leitura das outras
            logger.exception("falha ao atender mensagem do Telegram (empresa %s)", connection.company_id)
            await self._try_send(token, chat_id, FAILED_REPLY)
            return self._event(connection, EventKind.SEND_FAILED, "Mensagem pelo Telegram", "Erro ao atender")

        if not inbound.replies:
            return self._event(connection, EventKind.RECEIVED, "Mensagem pelo Telegram", "Entregue para a equipe")
        result = f"Respondida em {_seconds(started)} s"
        if inbound.handed_off:
            result += " e passada para a equipe"
        return self._event(connection, EventKind.REPLIED, "Mensagem pelo Telegram", result)

    async def _media(self, connection: TelegramConnection, chat_id: str, update: TelegramUpdate) -> ChannelEvent:
        """Foto, vídeo ou documento (decisão 0017): nada é baixado. A legenda é atendida como texto."""
        summary = media_summary(update.media, "Telegram")
        try:
            inbound = await self._inbox.receive_media(
                connection.company_id, TELEGRAM, chat_id, update.name, update.media, update.caption
            )
        except DomainError as error:  # legenda longa demais, por exemplo
            await send_text(self._api, connection.token, chat_id, error.message)
            return self._event(connection, EventKind.RECEIVED, summary, "Não aceita")
        for reply in inbound.replies:
            await send_text(self._api, connection.token, chat_id, reply)
        return self._event(connection, EventKind.RECEIVED, summary, media_result(update.caption))

    async def _audio(
        self, connection: TelegramConnection, chat_id: str, update: TelegramUpdate, audio: ReceivedAudio
    ) -> ChannelEvent:
        """Voz ou arquivo de áudio (decisão 0018): baixado, transcrito, descartado e atendido como texto."""
        token = connection.token
        (file_id,) = audio.ref

        async def download(max_bytes: int) -> bytes:
            try:
                return await self._api.download_file(token, file_id, max_bytes)
            except (TelegramUnavailable, TelegramRejected):
                raise DownloadFailed() from None

        async def send(text: str) -> None:
            await send_text(self._api, token, chat_id, text)

        outcome = await self._audio_reception.receive(
            connection.company_id, TELEGRAM, chat_id, update.name, audio, download, send
        )
        for reply in outcome.inbound.replies:
            await send_text(self._api, token, chat_id, reply)
        kind = EventKind.REPLIED if outcome.result.startswith("Transcrito e respondido") else EventKind.RECEIVED
        return self._event(connection, kind, "Áudio pelo Telegram", outcome.result)

    async def _try_send(self, token: str, chat_id: str, text: str) -> None:
        with contextlib.suppress(TelegramUnavailable, TelegramRejected):
            await send_text(self._api, token, chat_id, text)

    async def _mark_rejected(self, connection: TelegramConnection) -> None:
        async with self._uow() as uow:
            current = await uow.telegram.get(connection.company_id)
            if current is None or current.token != connection.token:
                return
            await uow.telegram.save(replace(current, status=ChannelStatus.ERROR, error_message=REJECTED_MESSAGE))
            await uow.commit()
        logger.warning("o Telegram recusou o token (empresa %s)", connection.company_id)

    def _event(self, connection: TelegramConnection, kind: EventKind, summary: str, result: str | None) -> ChannelEvent:
        return ChannelEvent(new_id("ev"), connection.company_id, TELEGRAM, kind, summary, result, self._clock.now())
