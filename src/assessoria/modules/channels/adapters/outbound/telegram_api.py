"""Cliente da API de bots do Telegram (https://core.telegram.org/bots/api), com httpx.

O token vai na URL (`/bot<token>/metodo`), então nada daqui pode chegar a um log: o httpx registra
cada pedido com a URL em INFO, por isso o nível dele sobe para WARNING, e os erros de rede são
trocados por erros nossos sem a URL (`from None`).
"""

from __future__ import annotations

import html
import logging
import re
from typing import Any

import httpx

from assessoria.modules.channels.application.ports import (
    MediaTooLarge,
    MediaType,
    ReceivedAudio,
    ReceivedMedia,
    TelegramBot,
    TelegramRejected,
    TelegramUnavailable,
    TelegramUpdate,
)

for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)

BASE_URL = "https://api.telegram.org"
_TAG = re.compile(r"</?b>")


class HttpTelegramApi:
    def __init__(
        self, base_url: str = BASE_URL, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 15.0
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._transport = transport
        self._timeout = timeout

    async def get_me(self, token: str) -> TelegramBot:
        me = await self._call(token, "getMe", {})
        return TelegramBot(str(me.get("username") or ""), str(me.get("first_name") or me.get("username") or ""))

    async def delete_webhook(self, token: str) -> None:
        await self._call(token, "deleteWebhook", {"drop_pending_updates": False})

    async def get_updates(self, token: str, offset: int, wait_seconds: int) -> list[TelegramUpdate]:
        payload = {"offset": offset, "timeout": wait_seconds, "allowed_updates": ["message"]}
        result = await self._call(token, "getUpdates", payload, time_limit=wait_seconds + self._timeout)
        return [_update(item) for item in result if isinstance(item, dict) and "update_id" in item]

    async def send_message(self, token: str, chat_id: str, html_text: str) -> None:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": html_text,
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
        }
        try:
            await self._call(token, "sendMessage", payload)
        except _BadRequest:
            # O Telegram não entendeu a formatação: manda o texto puro, sem perder a resposta.
            plain = html.unescape(_TAG.sub("", html_text))
            await self._call(token, "sendMessage", {"chat_id": chat_id, "text": plain})

    async def download_file(self, token: str, file_id: str, max_bytes: int) -> bytes:
        """`getFile` e o download, com o token na URL (nunca em log). Para no limite de tamanho."""
        info = await self._call(token, "getFile", {"file_id": file_id})
        if not isinstance(info, dict) or not isinstance(info.get("file_path"), str):
            raise TelegramUnavailable("getFile: sem arquivo")
        size = info.get("file_size")
        if isinstance(size, int) and size > max_bytes:
            raise MediaTooLarge()
        url = f"{self._base_url}/file/bot{token}/{info['file_path']}"
        data = bytearray()
        try:
            async with (
                httpx.AsyncClient(transport=self._transport, timeout=self._timeout) as client,
                client.stream("GET", url) as response,
            ):
                if response.status_code != 200:
                    raise TelegramUnavailable(f"download: {response.status_code}")
                async for chunk in response.aiter_bytes():
                    data += chunk
                    if len(data) > max_bytes:
                        raise MediaTooLarge()
        except httpx.HTTPError as error:
            raise TelegramUnavailable(f"download: {type(error).__name__}") from None
        return bytes(data)

    async def _call(self, token: str, method: str, payload: dict[str, Any], time_limit: float | None = None) -> Any:
        url = f"{self._base_url}/bot{token}/{method}"
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=time_limit or self._timeout) as client:
                response = await client.post(url, json=payload)
        except httpx.HTTPError as error:
            raise TelegramUnavailable(f"{method}: {type(error).__name__}") from None
        if response.status_code in (401, 404):
            raise TelegramRejected(f"{method}: {response.status_code}")
        if response.status_code == 400:
            raise _BadRequest(f"{method}: 400")
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code != 200 or not isinstance(data, dict) or not data.get("ok"):
            # 409: outro leitor no mesmo bot; 429: limite; 403: o cliente bloqueou o bot.
            raise TelegramUnavailable(f"{method}: {response.status_code}")
        return data.get("result")


class _BadRequest(TelegramUnavailable):
    pass


def _update(item: dict[str, Any]) -> TelegramUpdate:
    update_id = int(item["update_id"])
    message = item.get("message")
    if not isinstance(message, dict):
        return TelegramUpdate(update_id)
    chat = message.get("chat") or {}
    # Só conversa direta com o bot. Grupos ficam de fora: a conversa é com um cliente.
    if chat.get("type") != "private" or "id" not in chat:
        return TelegramUpdate(update_id)
    sender = message.get("from") or chat
    name = " ".join(str(sender[k]) for k in ("first_name", "last_name") if sender.get(k)).strip()
    text = message.get("text")
    caption = message.get("caption")
    return TelegramUpdate(
        update_id,
        str(chat["id"]),
        name,
        text if isinstance(text, str) else None,
        media=_media(message),
        caption=caption if isinstance(caption, str) else None,
        audio=_audio(message),
    )


def _audio(message: dict[str, Any]) -> ReceivedAudio | None:
    """Mensagem de voz ou arquivo de áudio (decisão 0018): tipo, tamanho, duração e o `file_id` para
    baixar. O nome do arquivo e o título da música são ignorados."""
    for field, default_type in (("voice", "audio/ogg"), ("audio", "audio/mpeg")):
        item = message.get(field)
        if not isinstance(item, dict) or not isinstance(item.get("file_id"), str):
            continue
        mime, size, duration = item.get("mime_type"), item.get("file_size"), item.get("duration")
        return ReceivedAudio(
            mime if isinstance(mime, str) else default_type,
            size if isinstance(size, int) else None,
            duration if isinstance(duration, int) else None,
            (item["file_id"],),
        )
    return None


#: Campos de arquivo do Telegram, na ordem de conferência (a animação também vem com "document").
_FILES: tuple[tuple[str, MediaType], ...] = (
    ("video", "video"),
    ("animation", "video"),
    ("video_note", "video"),
    ("document", "document"),
)


def _media(message: dict[str, Any]) -> tuple[ReceivedMedia, ...]:
    """Foto, vídeo ou documento, sem baixar (decisão 0017): só o tipo e o tamanho. O nome do arquivo e o
    `file_id` (com ele daria para baixar) são ignorados. Áudio e figurinha ficam de fora."""
    photo = message.get("photo")
    if isinstance(photo, list) and photo:
        sizes = [p["file_size"] for p in photo if isinstance(p, dict) and isinstance(p.get("file_size"), int)]
        return (ReceivedMedia("image", max(sizes) if sizes else None),)
    for field, kind in _FILES:
        item = message.get(field)
        if not isinstance(item, dict):
            continue
        mime = item.get("mime_type")
        if field == "document" and isinstance(mime, str) and mime.startswith("image/"):
            kind = "image"  # foto mandada "como arquivo"
        size = item.get("file_size")
        return (ReceivedMedia(kind, size if isinstance(size, int) else None),)
    return ()
