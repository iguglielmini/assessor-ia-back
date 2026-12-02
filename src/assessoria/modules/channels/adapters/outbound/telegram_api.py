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
    return TelegramUpdate(update_id, str(chat["id"]), name, text if isinstance(text, str) else None)
