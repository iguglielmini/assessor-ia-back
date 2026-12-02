"""Contrato HTTP dos canais (`src/features/channels/types.ts` e `src/lib/api/mock/channels.ts`)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import httpx

from assessoria.container import Container
from tests.fakes import GOOD_TOKEN, FakeTelegram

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


async def test_whatsapp_ainda_nao_e_so_o_administrador(client: httpx.AsyncClient, login: Login) -> None:
    await login("admin")
    for path in ("/channels/whatsapp", "/channels/whatsapp/verify"):
        res = await client.post(path, json={})
        assert res.status_code == 409 and res.json()["code"] == "not_available"
    await login("marina")
    assert (await client.post("/channels/telegram/validate", json={"token": GOOD_TOKEN})).status_code == 403
    assert (await client.get("/channels/events")).status_code == 403
