"""Contrato HTTP da tela de IA, conferido contra `src/features/ai/types.ts` do front."""

from collections.abc import Awaitable, Callable
from datetime import timedelta
from decimal import Decimal

import httpx

from assessoria.modules.ai.domain import catalog
from assessoria.modules.ai.domain.models import LlmUsage, ProviderId
from assessoria.shared.domain.llm import Stage
from tests.fakes import AiStore, FakeProvider, FixedClock

Login = Callable[[str], Awaitable[httpx.Response]]

CONFIG = {"providers", "models", "stages", "budget"}
PROVIDER = {"id", "status", "keyMasked", "checkedAt", "errorMessage"}
MODEL = {"id", "provider", "name", "stages", "tier", "estimatedPer1k", "perMinute"}
STAGE = {"stage", "modelId", "fallbackModelId", "atCheapest"}
USAGE = {
    "period",
    "currency",
    "totalCost",
    "previousTotalCost",
    "conversations",
    "previousConversations",
    "resolvedByAi",
    "costPerResolved",
    "previousCostPerResolved",
    "month",
    "byDay",
    "byStage",
    "byModel",
    "cache",
}
BY_MODEL = {"modelId", "provider", "name", "calls", "inputTokens", "outputTokens", "cost", "fallbackCalls"}
ANTHROPIC_KEY = "sk-ant-api03-chave-de-teste-Q7aT"


async def test_so_o_administrador(client: httpx.AsyncClient, login: Login) -> None:
    await login("marina")
    for method, path in (("GET", "/ai/config"), ("GET", "/ai/usage"), ("PUT", "/ai/budget")):
        res = await client.request(method, path, json={"monthlyLimit": None, "onLimit": "alert"})
        assert (res.status_code, res.json()["code"]) == (403, "forbidden")


async def test_configuracao_no_formato_do_front(client: httpx.AsyncClient, login: Login, llm: FakeProvider) -> None:
    await login("admin")
    body = (await client.get("/ai/config")).json()
    assert set(body) == CONFIG
    assert all(set(p) == PROVIDER for p in body["providers"])
    assert [p["id"] for p in body["providers"]] == ["openai", "gemini", "anthropic"]
    assert all(set(m) == MODEL for m in body["models"])
    assert all(set(s) == STAGE for s in body["stages"])
    assert body["budget"] == {"monthlyLimit": None, "onLimit": "alert"}

    saved = await client.put("/ai/providers/anthropic", json={"key": ANTHROPIC_KEY})
    assert saved.status_code == 200
    anthropic = next(p for p in saved.json()["providers"] if p["id"] == "anthropic")
    assert anthropic["status"] == "connected" and anthropic["keyMasked"] == "sk-ant-••••Q7aT"
    assert anthropic["checkedAt"].endswith("Z") and ANTHROPIC_KEY not in saved.text
    assert llm.checked == [ANTHROPIC_KEY]

    wrong = await client.put("/ai/providers/gemini", json={"key": "sk-nao-e-do-gemini-123456"})
    assert (wrong.status_code, wrong.json()["code"]) == (422, "invalid_key")

    stage = await client.put(
        "/ai/stages/router", json={"stage": "router", "modelId": "claude-haiku-5-5", "fallbackModelId": None}
    )
    assert stage.json()["stages"][0] == {
        "stage": "router",
        "modelId": "claude-haiku-5-5",
        "fallbackModelId": None,
        "atCheapest": True,
    }
    mismatch = await client.put(
        "/ai/stages/ocr", json={"stage": "router", "modelId": "claude-haiku-5-5", "fallbackModelId": None}
    )
    assert mismatch.json()["code"] == "stage_mismatch"
    bad_stage = await client.put("/ai/stages/outra", json={"stage": "router", "modelId": "x"})
    assert bad_stage.status_code == 422

    budget = await client.put("/ai/budget", json={"monthlyLimit": 750.5, "onLimit": "downgrade"})
    assert budget.json()["budget"] == {"monthlyLimit": 750.5, "onLimit": "downgrade"}

    in_use = await client.delete("/ai/providers/anthropic")
    assert (in_use.status_code, in_use.json()["code"]) == (409, "provider_in_use")


async def test_uso_no_formato_do_front(
    client: httpx.AsyncClient, login: Login, ai_store: AiStore, clock: FixedClock
) -> None:
    ai_store.usage.append(
        LlmUsage(
            id="lu_1",
            company_id="c_aurora",
            stage=Stage.SPECIALISTS,
            provider=ProviderId.ANTHROPIC,
            model_id="claude-opus-5-5",
            input_tokens=1500,
            output_tokens=250,
            latency_ms=1200,
            is_fallback=False,
            cost_brl=Decimal("0.0605"),
            price_version=catalog.PRICE_VERSION,
            usd_brl=Decimal("5.5"),
            created_at=clock.now() - timedelta(hours=1),
        )
    )
    await login("admin")
    res = await client.get("/ai/usage", params={"period": "7d"})
    assert res.status_code == 200
    body = res.json()
    assert set(body) == USAGE and body["currency"] == "BRL" and body["period"] == "7d"
    # Custo chega com 4 casas: o front decide como mostrar (R$ 0,061), em vez de receber 0,06 ou 0.
    assert body["totalCost"] == 0.0605
    assert set(body["month"]) == {"spent", "projected", "limit"}
    assert body["byDay"][-1] == {"date": "2026-12-01", "costs": {"openai": 0.0, "gemini": 0.0, "anthropic": 0.0605}}
    assert [s["stage"] for s in body["byStage"]] == ["router", "specialists", "embeddings", "ocr", "audio"]
    assert all(set(s) == {"stage", "calls", "tokens", "cost", "seconds"} for s in body["byStage"])
    assert next(s for s in body["byStage"] if s["stage"] == "specialists")["cost"] == 0.0605
    assert set(body["byModel"][0]) == BY_MODEL
    assert body["cache"] == {"readTokens": 0, "writeTokens": 0, "savings": 0.0}
    # As três conversas de demonstração começaram hoje; Larissa e Rafael foram transferidas.
    assert (body["conversations"], body["resolvedByAi"]) == (3, 1)

    assert (await client.get("/ai/usage")).json()["period"] == "month"
    bad = await client.get("/ai/usage", params={"period": "ano"})
    assert (bad.status_code, bad.json()["code"]) == (422, "validation_error")
