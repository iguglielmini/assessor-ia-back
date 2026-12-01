"""Contrato HTTP do widget: sessão por token, CORS por empresa e limite de requisições."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import httpx

from assessoria.container import Container
from tests.fakes import FixedClock

BASE = "/widget/wk_aurora_demo"
SITE = "http://localhost:3000"
Login = Callable[[str], Awaitable[httpx.Response]]


async def start(client: httpx.AsyncClient) -> dict[str, str]:
    res = await client.post(f"{BASE}/sessions", json={"name": "Ana"}, headers={"Origin": SITE})
    assert res.status_code == 201, res.text
    return {"Authorization": f"Bearer {res.json()['token']}", "Origin": SITE}


async def test_conversa_pelo_widget(client: httpx.AsyncClient) -> None:
    res = await client.post(f"{BASE}/sessions", json={}, headers={"Origin": SITE})
    assert set(res.json()) == {"token", "assistantName"}
    assert res.json()["assistantName"] == "Bidu"
    assert res.headers["access-control-allow-origin"] == SITE

    headers = await start(client)
    sent = await client.post(f"{BASE}/messages", json={"text": "oi"}, headers=headers)
    assert sent.status_code == 200
    messages = sent.json()["messages"]
    assert [m["author"] for m in messages] == ["bot", "customer", "bot"]
    assert all(set(m) == {"id", "author", "text", "createdAt", "authorName"} for m in messages)
    assert messages[0]["text"].startswith("Oi! Sou o Bidu, o seu assessor IA.")

    polled = await client.get(f"{BASE}/messages", params={"after": messages[0]["id"]}, headers=headers)
    assert [m["id"] for m in polled.json()["messages"]] == [m["id"] for m in messages[1:]]


async def test_widget_aparece_na_caixa_da_equipe(client: httpx.AsyncClient, login: Login) -> None:
    headers = await start(client)
    await client.post(f"{BASE}/messages", json={"text": "qual o prazo de entrega?"}, headers=headers)
    await login("marina")
    first = (await client.get("/conversations", params={"filter": "queue"})).json()[0]
    assert (first["channel"], first["contactName"], first["handoff"]["reason"]) == ("internal", "Ana", "no_answer")
    detail = (await client.get(f"/conversations/{first['id']}")).json()
    assert detail["contactHandle"].startswith("Visitante do site •••")

    # A equipe assume e responde; o visitante recebe pelo polling.
    await client.post("/auth/logout")
    await login("carlos")
    await client.post(f"/conversations/{first['id']}/take-over")
    await client.post(f"/conversations/{first['id']}/messages", json={"text": "Oi, Ana! Chega em 3 dias."})
    polled = (await client.get(f"{BASE}/messages", headers=headers)).json()["messages"]
    assert polled[-1] == {
        **polled[-1],
        "author": "agent",
        "text": "Oi, Ana! Chega em 3 dias.",
        "authorName": "Carlos Nunes",
    }


async def test_token_invalido_e_widget_inexistente(client: httpx.AsyncClient) -> None:
    for headers in (
        {},
        {"Authorization": "Bearer errado"},
        {"Authorization": "Basic abc"},
        {"Authorization": "Bearer "},
    ):
        res = await client.post(f"{BASE}/messages", json={"text": "oi"}, headers=headers)
        assert (res.status_code, res.json()["code"]) == (401, "widget_session_invalid")
    missing = await client.post("/widget/wk_nada/sessions", json={})
    assert (missing.status_code, missing.json()["code"]) == (404, "widget_not_found")
    assert (await client.options("/widget/wk_nada/sessions", headers={"Origin": SITE})).status_code == 403


async def test_cors_so_para_os_sites_da_empresa(client: httpx.AsyncClient) -> None:
    preflight = await client.options(
        f"{BASE}/messages",
        headers={
            "Origin": SITE,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization",
        },
    )
    assert preflight.status_code == 204
    assert preflight.headers["access-control-allow-origin"] == SITE
    assert "Authorization" in preflight.headers["access-control-allow-headers"]

    evil = "https://site-estranho.com"
    refused = await client.options(f"{BASE}/messages", headers={"Origin": evil})
    assert (refused.status_code, refused.json()["code"]) == (403, "origin_not_allowed")
    blocked = await client.post(f"{BASE}/sessions", json={}, headers={"Origin": evil})
    assert blocked.status_code == 403 and "access-control-allow-origin" not in blocked.headers

    # Fora do widget, nada de CORS: o painel é do mesmo domínio.
    health = await client.get("/health", headers={"Origin": SITE})
    assert "access-control-allow-origin" not in health.headers
    assert (await client.get("/widget/")).status_code == 404


async def test_limite_de_mensagens_por_minuto(
    client: httpx.AsyncClient, container: Container, clock: FixedClock
) -> None:
    headers = await start(client)
    limit = container.settings.widget_rate_limit_per_minute
    # Abrir a sessão já contou uma requisição para este IP.
    codes = [
        (await client.post(f"{BASE}/messages", json={"text": "oi"}, headers=headers)).status_code for _ in range(limit)
    ]
    assert codes == [200] * (limit - 1) + [429]
    res = await client.post(f"{BASE}/messages", json={"text": "oi"}, headers=headers)
    assert (res.status_code, res.json()["code"]) == (429, "rate_limited")
    clock.advance(minutes=1)
    assert (await client.post(f"{BASE}/messages", json={"text": "oi"}, headers=headers)).status_code == 200
