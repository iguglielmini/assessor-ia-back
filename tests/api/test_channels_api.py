"""Contrato HTTP dos canais (`src/features/channels/types.ts` e `src/lib/api/mock/channels.ts`)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import httpx

from assessoria.container import Container
from assessoria.modules.channels.application.whatsapp import signature
from tests.fakes import GOOD_TOKEN, TWILIO_SID, TWILIO_TOKEN, FakeTelegram, FakeTwilio

Login = Callable[[str], Awaitable[object]]


async def test_conecta_testa_e_desconecta_o_telegram(
    client: httpx.AsyncClient, login: Login, container: Container, telegram: FakeTelegram
) -> None:
    await login("admin")
    bad = await client.post("/channels/telegram/validate", json={"token": "abc"})
    assert bad.status_code == 422 and bad.json()["code"] == "invalid_token"
    ok = await client.post("/channels/telegram/validate", json={"token": GOOD_TOKEN})
    assert ok.json() == {"botUsername": "AuroraCalcadosBot", "botName": "Aurora Calçados"}

    connected = await client.post("/channels/telegram", json={"token": GOOD_TOKEN})
    assert connected.status_code == 200
    telegram_out = connected.json()["telegram"]
    assert telegram_out["status"] == "connected" and telegram_out["webhookRegistered"] is True
    assert telegram_out["tokenMasked"] == f"••••••{GOOD_TOKEN[-4:]}"
    assert GOOD_TOKEN not in connected.text

    no_chat = await client.post("/channels/telegram/test")
    assert no_chat.status_code == 409 and no_chat.json()["code"] == "no_chat"

    telegram.message(1, "555", "Oi")
    await container.telegram_poller.poll("c_aurora", 0)
    sent = await client.post("/channels/telegram/test")
    assert sent.json() == {"sentTo": "Joana Lima"}

    body = (await client.get("/channels")).json()
    assert body["telegram"]["lastEventAt"].endswith("Z")
    events = (await client.get("/channels/events", params={"limit": 5})).json()
    assert [e["kind"] for e in events][:2] == ["test_sent", "replied"]
    assert set(events[0]) == {"id", "at", "channel", "kind", "summary", "result"}
    assert events[-1]["kind"] == "connected" and events[-1]["result"] is None

    gone = await client.delete("/channels/telegram")
    assert gone.json()["telegram"]["status"] == "disconnected"
    assert (await client.delete("/channels/whatsapp")).status_code == 200
    assert (await client.delete("/channels/sms")).status_code == 422


async def test_whatsapp_pelo_sandbox_com_webhook_assinado(
    client: httpx.AsyncClient, login: Login, twilio: FakeTwilio
) -> None:
    await login("admin")
    bad = await client.post(
        "/channels/whatsapp", json={"accountSid": TWILIO_SID, "authToken": "x" * 20, "joinCode": "mesa-azul"}
    )
    assert bad.status_code == 422 and bad.json()["code"] == "twilio_auth_failed"
    saved = await client.post(
        "/channels/whatsapp",
        json={"accountSid": TWILIO_SID, "authToken": TWILIO_TOKEN, "joinCode": "join tight-deeply"},
    )
    whatsapp = saved.json()["whatsapp"]
    assert whatsapp["status"] == "setup" and whatsapp["joinCode"] == "tight-deeply"
    assert whatsapp["accountSidMasked"] == f"AC••••{TWILIO_SID[-4:]}"
    assert TWILIO_TOKEN not in saved.text and TWILIO_SID not in saved.text
    url = whatsapp["webhookUrl"]
    assert url.startswith("http://localhost:8000/webhooks/twilio/whatsapp/")
    path = url.removeprefix("http://localhost:8000")

    not_joined = await client.post("/channels/whatsapp/verify")
    assert not_joined.status_code == 409 and not_joined.json()["code"] == "not_joined"

    # O Twilio chama o webhook (formulário, sem sessão) com a assinatura sobre a URL pública.
    form = {"MessageSid": "SM1", "From": "whatsapp:+558391177678", "Body": "Oi", "ProfileName": "Joana"}
    headers = {"X-Twilio-Signature": signature(TWILIO_TOKEN, url, form)}
    async with httpx.AsyncClient(transport=client._transport, base_url="http://t") as twilio_side:  # sem cookie
        forged = await twilio_side.post(path, data=form, headers={"X-Twilio-Signature": "falsa"})
        assert forged.status_code == 403
        res = await twilio_side.post(path, data=form, headers=headers)
        assert res.status_code == 200 and res.headers["content-type"].startswith("text/xml")
        assert res.text.endswith("<Response></Response>")
        unknown = await twilio_side.post("/webhooks/twilio/whatsapp/nada", data=form, headers=headers)
        assert unknown.status_code == 404
        status_url = url.replace("/whatsapp/", "/status/")
        failed = {"MessageSid": "SM9", "MessageStatus": "failed", "ErrorCode": "63016"}
        status_headers = {"X-Twilio-Signature": signature(TWILIO_TOKEN, status_url, failed)}
        status_path = status_url.removeprefix("http://localhost:8000")
        assert (await twilio_side.post(status_path, data=failed, headers=status_headers)).status_code == 204
        big = await twilio_side.post(path, content=b"a" * (64 * 1024 + 1), headers=headers)
        assert big.status_code == 422
    # A resposta saiu em segundo plano, pelo Twilio.
    assert [to for to, _, _ in twilio.sent][:1] == ["+558391177678"]

    verified = (await client.post("/channels/whatsapp/verify")).json()["whatsapp"]
    assert verified["status"] == "connected" and verified["joinedNumbers"] == ["+55 83 ••••-7678"]
    assert verified["lastEventAt"].endswith("Z")
    assert (await client.post("/channels/whatsapp/test")).json() == {"sentTo": "+55 83 ••••-7678"}
    kinds = [e["kind"] for e in (await client.get("/channels/events")).json()]
    assert {"invalid_signature", "replied", "send_failed", "connected", "test_sent"} <= set(kinds)

    gone = (await client.delete("/channels/whatsapp")).json()["whatsapp"]
    assert gone == {
        "status": "disconnected",
        "accountSidMasked": None,
        "sandboxNumber": "+1 415 523 8886",
        "joinCode": None,
        "webhookUrl": "",
        "joinedNumbers": [],
        "lastEventAt": None,
        "errorMessage": None,
    }


async def test_canais_so_o_administrador(client: httpx.AsyncClient, login: Login) -> None:
    await login("marina")
    for path in ("/channels/whatsapp", "/channels/whatsapp/verify", "/channels/telegram/validate"):
        body = (
            {"token": GOOD_TOKEN}
            if "telegram" in path
            else {"accountSid": TWILIO_SID, "authToken": TWILIO_TOKEN, "joinCode": "a-b"}
        )
        assert (await client.post(path, json=body)).status_code == 403
    assert (await client.get("/channels/events")).status_code == 403
