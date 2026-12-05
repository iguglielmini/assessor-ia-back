"""Cliente da API REST do Twilio (https://www.twilio.com/docs/messaging/api), com httpx.

O Account SID vai na URL e o Auth Token na autenticação básica: o log do httpx fica em WARNING
(o mesmo ajuste do cliente do Telegram) e os erros de rede são trocados por erros nossos sem a URL.
Nenhum erro carrega o número nem o texto da mensagem.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from assessoria.modules.channels.application.ports import (
    MediaTooLarge,
    TwilioRefused,
    TwilioRejected,
    TwilioUnavailable,
)

for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)

BASE_URL = "https://api.twilio.com/2010-04-01"
#: Número fixo do Sandbox do WhatsApp no Twilio (E.164).
SANDBOX_FROM = "+14155238886"


class HttpTwilioApi:
    def __init__(
        self,
        base_url: str = BASE_URL,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 15.0,
        sandbox_from: str = SANDBOX_FROM,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._transport = transport
        self._timeout = timeout
        self._from = sandbox_from

    async def check_account(self, account_sid: str, auth_token: str) -> None:
        await self._call("GET", f"/Accounts/{account_sid}.json", account_sid, auth_token)

    async def send_whatsapp(
        self, account_sid: str, auth_token: str, to: str, body: str, status_callback: str | None
    ) -> None:
        form = {"From": f"whatsapp:{self._from}", "To": f"whatsapp:{to}", "Body": body}
        if status_callback:
            form["StatusCallback"] = status_callback
        await self._call("POST", f"/Accounts/{account_sid}/Messages.json", account_sid, auth_token, form)

    async def delete_media(self, account_sid: str, auth_token: str, message_sid: str, media_sid: str) -> None:
        # Só apaga, nunca baixa (decisão 0017). 404: já não existe, que é o que se queria.
        path = f"/Accounts/{account_sid}/Messages/{message_sid}/Media/{media_sid}.json"
        await self._call("DELETE", path, account_sid, auth_token, missing_ok=True)

    async def download_media(
        self, account_sid: str, auth_token: str, message_sid: str, media_sid: str, max_bytes: int
    ) -> bytes:
        """Só para áudio (decisão 0018). O Twilio redireciona para um endereço assinado; o httpx não leva a
        autenticação para outro domínio. Para no limite de tamanho; nada da URL sai daqui."""
        url = f"{self._base_url}/Accounts/{account_sid}/Messages/{message_sid}/Media/{media_sid}"
        data = bytearray()
        try:
            async with (
                httpx.AsyncClient(transport=self._transport, timeout=self._timeout, follow_redirects=True) as client,
                client.stream("GET", url, auth=(account_sid, auth_token)) as response,
            ):
                if response.status_code in (401, 403, 404):
                    raise TwilioRejected(str(response.status_code))
                if response.status_code != 200:
                    raise TwilioUnavailable(str(response.status_code))
                length = response.headers.get("content-length", "")
                if length.isdigit() and int(length) > max_bytes:
                    raise MediaTooLarge()
                async for chunk in response.aiter_bytes():
                    data += chunk
                    if len(data) > max_bytes:
                        raise MediaTooLarge()
        except httpx.HTTPError as error:
            raise TwilioUnavailable(type(error).__name__) from None
        return bytes(data)

    async def _call(
        self,
        method: str,
        path: str,
        account_sid: str,
        auth_token: str,
        form: dict[str, str] | None = None,
        *,
        missing_ok: bool = False,
    ) -> Any:
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=self._timeout) as client:
                response = await client.request(
                    method, f"{self._base_url}{path}", data=form, auth=(account_sid, auth_token)
                )
        except httpx.HTTPError as error:
            raise TwilioUnavailable(type(error).__name__) from None
        if missing_ok and response.status_code == 404:
            return None
        if response.status_code in (401, 403, 404):
            raise TwilioRejected(str(response.status_code))
        if response.status_code == 429 or response.status_code >= 500:
            raise TwilioUnavailable(str(response.status_code))
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code >= 400:
            code = data.get("code") if isinstance(data, dict) else None
            raise TwilioRefused(code if isinstance(code, int) else None)
        return data
