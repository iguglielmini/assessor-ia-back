"""Contrato HTTP do Painel (`src/features/reports/types.ts`) e da leitura de Canais (`channels/types.ts`)."""

from collections.abc import Awaitable, Callable

import httpx

Login = Callable[[str], Awaitable[httpx.Response]]

OVERVIEW = {"period", "generatedAt", "kpis", "timeline", "handoffReasons", "agents", "knowledge", "channels"}
KPIS = {
    "conversations",
    "botResolutionRate",
    "handoffs",
    "medianTimeToAssumeSec",
    "p95FirstResponseMs",
    "failedRuns",
}
AGENT = {
    "id",
    "name",
    "version",
    "conversations",
    "resolutionRate",
    "p50LatencyMs",
    "p95LatencyMs",
    "failures",
    "tokens",
}


async def test_painel_no_formato_do_front(client: httpx.AsyncClient, login: Login) -> None:
    await login("carlos")
    res = await client.get("/reports/overview", params={"period": "today"})
    assert res.status_code == 200
    body = res.json()
    assert set(body) == OVERVIEW and body["period"] == "today" and body["generatedAt"].endswith("Z")
    assert set(body["kpis"]) == KPIS
    assert set(body["kpis"]["handoffs"]) == {"value", "previous", "auto", "manual"}
    assert all(set(m) == {"value", "previous"} for k, m in body["kpis"].items() if k != "handoffs")
    assert set(body["timeline"][0]) == {"label", "botResolved", "handedOff"}
    assert set(body["handoffReasons"][0]) == {"reason", "auto", "manual"}
    assert all(set(a) == AGENT for a in body["agents"])
    assert body["knowledge"] == {"topDocuments": [], "unanswered": []}
    assert body["channels"] == [
        {"channel": "whatsapp", "conversations": 2, "errors": 0},
        {"channel": "telegram", "conversations": 1, "errors": 0},
        {"channel": "internal", "conversations": 0, "errors": 0},
    ]
    assert (await client.get("/reports/overview")).json()["period"] == "7d"
    bad = await client.get("/reports/overview", params={"period": "ano"})
    assert (bad.status_code, bad.json()["code"]) == (422, "validation_error")

    live = (await client.get("/reports/live")).json()
    assert set(live) == {"inQueue", "inProgress", "botActive", "longestWaitSec", "updatedAt"}
    assert live["inQueue"] == 1 and live["updatedAt"].endswith("Z")


async def test_canais_so_leitura_para_o_administrador(client: httpx.AsyncClient, login: Login) -> None:
    await login("marina")
    assert (await client.get("/channels")).status_code == 403
    await login("admin")
    body = (await client.get("/channels")).json()
    assert body["telegram"] == {
        "status": "disconnected",
        "botUsername": None,
        "botName": None,
        "tokenMasked": None,
        "webhookRegistered": False,
        "lastEventAt": None,
        "errorMessage": None,
    }
    whatsapp = body["whatsapp"]
    assert whatsapp["status"] == "disconnected" and whatsapp["sandboxNumber"] == "+1 415 523 8886"
    assert whatsapp["webhookUrl"] == ""  # a URL nasce com as credenciais (tem uma chave por empresa)
    assert whatsapp["joinedNumbers"] == [] and whatsapp["accountSidMasked"] is None
    assert body["internal"] == {"status": "active", "lastEventAt": None}
    assert (await client.get("/channels/events", params={"limit": 20})).json() == []
