"""Contrato HTTP do Painel (`src/features/reports/types.ts`) e da leitura de Canais (`channels/types.ts`)."""

from collections.abc import Awaitable, Callable
from dataclasses import replace
from decimal import Decimal

import httpx

from assessoria.modules.agents.domain.models import AgentRun, HandoffKind, IntentScore, Outcome
from assessoria.modules.ai.domain import catalog
from assessoria.modules.ai.domain.models import Budget, LlmUsage, OnLimit, ProviderId
from assessoria.modules.conversations.domain.models import Author
from assessoria.shared.domain.llm import Stage
from tests.fakes import AgentsStore, AiStore, ConversationStore, FixedClock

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


RUN = {
    "id",
    "createdAt",
    "version",
    "outcome",
    "handoff",
    "intents",
    "latencyMs",
    "error",
    "documents",
    "calls",
    "costBrl",
    "tokens",
}
CALL = {
    "stage",
    "prompt",
    "agentId",
    "provider",
    "modelId",
    "inputTokens",
    "outputTokens",
    "latencyMs",
    "costBrl",
    "isFallback",
    "error",
}


async def test_raio_x_no_formato_do_front(
    client: httpx.AsyncClient,
    login: Login,
    chats: ConversationStore,
    agents_store: AgentsStore,
    ai_store: AiStore,
    clock: FixedClock,
) -> None:
    bot = next(m for m in chats.messages.values() if m.conversation_id == "c_joao" and m.author is Author.BOT)
    chats.messages[bot.id] = replace(bot, run_id="r_1")
    agents_store.runs.append(
        AgentRun(
            "r_1",
            "c_aurora",
            "c_joao",
            1,
            False,
            Outcome.ANSWERED,
            None,
            (IntentScore("a_vendas", "Vendas", 0.92, True),),
            3,
            1500,
            clock.now(),
            cited_documents=("d_precos",),
        )
    )
    ai_store.usage.append(
        LlmUsage(
            "lu_1",
            "c_aurora",
            Stage.ROUTER,
            ProviderId.ANTHROPIC,
            "claude-haiku-5-5",
            600,
            80,
            500,
            False,
            Decimal("0.0123"),
            catalog.PRICE_VERSION,
            Decimal("5.5"),
            clock.now(),
            run_id="r_1",
            prompt="recepcao@abc123def456",
        )
    )

    await login("marina")
    detail = (await client.get("/conversations/c_joao")).json()
    assert next(m for m in detail["messages"] if m["id"] == bot.id)["runId"] == "r_1"

    res = await client.get("/reports/conversations/c_joao/runs")
    assert res.status_code == 200
    [run] = res.json()
    assert set(run) == RUN and run["createdAt"].endswith("Z")
    assert run["intents"] == [{"agentId": "a_vendas", "agentName": "Vendas", "confidence": 0.92, "selected": True}]
    assert run["documents"] == [
        {"id": "d_precos", "title": "Tabela de preços e numeração", "base": "Manual de produtos", "baseId": "b_manual"}
    ]
    assert [set(c) for c in run["calls"]] == [CALL] and run["calls"][0]["prompt"] == "recepcao@abc123def456"
    assert (run["costBrl"], run["tokens"]) == (0.0123, 680)

    missing = await client.get("/reports/conversations/c_nada/runs")
    assert (missing.status_code, missing.json()["code"]) == (404, "conversation_not_found")
    await login("carlos")
    assert (await client.get("/reports/conversations/c_joao/runs")).status_code == 403


AGENT_QUALITY = {
    "id",
    "name",
    "live",
    "runs",
    "previousRuns",
    "conversations",
    "resolutionRate",
    "previousResolutionRate",
    "handoffs",
    "p50LatencyMs",
    "p95LatencyMs",
    "failures",
    "costBrl",
    "costPerRun",
}


async def test_qualidade_por_assistente_no_formato_do_front(client: httpx.AsyncClient, login: Login) -> None:
    await login("marina")
    res = await client.get("/reports/agents", params={"period": "30d"})
    assert res.status_code == 200
    body = res.json()
    assert set(body) == {"period", "generatedAt", "version", "runs", "costBrl", "minRuns", "agents", "reception"}
    assert body["period"] == "30d" and body["minRuns"] == 10
    assert all(set(a) == AGENT_QUALITY for a in body["agents"])
    assert set(body["reception"]) == {"runs", "greeted", "handoffs", "costBrl"}
    assert (await client.get("/reports/agents")).json()["period"] == "7d"
    await login("carlos")
    assert (await client.get("/reports/agents")).status_code == 403


async def test_numeros_das_versoes_no_formato_do_front(
    client: httpx.AsyncClient, login: Login, agents_store: AgentsStore, clock: FixedClock
) -> None:
    agents_store.runs.append(
        AgentRun(
            "r_v1",
            "c_aurora",
            "c_joao",
            1,
            False,
            Outcome.HANDOFF,
            HandoffKind.NO_ANSWER,
            (IntentScore("a_vendas", "Vendas", 0.9, True),),
            3,
            1500,
            clock.now(),
        )
    )
    await login("marina")
    res = await client.get("/reports/versions")
    assert res.status_code == 200
    [v1] = res.json()
    assert set(v1) == {
        "version",
        "runs",
        "resolutionRate",
        "handoffs",
        "p50LatencyMs",
        "p95LatencyMs",
        "failures",
        "costBrl",
        "costPerRun",
        "enough",
        "resolutionChange",
    }
    assert (v1["version"], v1["runs"], v1["enough"], v1["resolutionChange"]) == (1, 1, False, None)
    assert v1["handoffs"] == [{"reason": "no_answer", "count": 1}]
    await login("carlos")
    assert (await client.get("/reports/versions")).status_code == 403


async def test_avisos_no_formato_do_front(
    client: httpx.AsyncClient, login: Login, ai_store: AiStore, clock: FixedClock
) -> None:
    ai_store.budgets["c_aurora"] = Budget("c_aurora", Decimal("1"), OnLimit.ALERT)
    ai_store.usage.append(
        LlmUsage(
            "lu_gasto",
            "c_aurora",
            Stage.SPECIALISTS,
            ProviderId.ANTHROPIC,
            "claude-haiku-5-5",
            600,
            80,
            500,
            False,
            Decimal("1.50"),
            catalog.PRICE_VERSION,
            Decimal("5.5"),
            clock.now(),
        )
    )
    await login("admin")
    res = await client.get("/reports/alerts")
    assert res.status_code == 200
    [alert] = res.json()
    assert alert == {
        "code": "budget_reached",
        "severity": "critical",
        "id": "budget_reached:2026-12",
        "count": None,
        "total": None,
        "p95LatencyMs": None,
        "version": None,
        "previousVersion": None,
        "changePts": None,
        "spentBrl": 1.5,
        "limitBrl": 1.0,
        "projectedBrl": 46.5,
        "onLimit": "alert",
    }
    await login("marina")
    assert (await client.get("/reports/alerts")).json() == []
    await login("carlos")
    assert (await client.get("/reports/alerts")).status_code == 403
