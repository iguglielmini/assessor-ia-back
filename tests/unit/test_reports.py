"""Painel: números calculados a partir das conversas, transbordos, execuções e uso de IA.

O relógio fixo é 2026-12-01 12:00 UTC (9h em São Paulo, uma terça). As conversas de demonstração
começaram entre 9 e 45 minutos antes.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from assessoria.container import Container
from assessoria.modules.agents.domain.models import AgentRun, IntentScore, Outcome
from assessoria.modules.ai.domain import catalog
from assessoria.modules.ai.domain.models import LlmUsage, ProviderId
from assessoria.modules.identity.domain.models import Actor
from assessoria.modules.reports.application.service import Period, percentile
from assessoria.shared.domain.llm import Stage
from tests.fakes import AgentsStore, AiStore, FixedClock, MemoryStore

CPF = "529.982.247-25"


def actor(store: MemoryStore, user_id: str = "u_marina") -> Actor:
    user = store.users[user_id]
    return Actor.of(user, store.companies[user.company_id])


def run(clock: FixedClock, conversation: str | None, agent: str, latency: int, **kw: object) -> AgentRun:
    fields: dict[str, object] = {
        "id": f"r_{conversation}_{latency}",
        "company_id": "c_aurora",
        "conversation_id": conversation,
        "version": 1,
        "is_test": False,
        "outcome": Outcome.ANSWERED,
        "handoff": None,
        "intents": (IntentScore(agent, "x", 0.9, True), IntentScore("a_outro", "y", 0.2, False)),
        "steps": 3,
        "latency_ms": latency,
        "created_at": clock.now() - timedelta(minutes=5),
    } | kw
    return AgentRun(**fields)  # type: ignore[arg-type]


async def test_agora(container: Container, store: MemoryStore) -> None:
    live = await container.reports.live(actor(store, "u_carlos"))  # todos os perfis veem
    assert (live.in_queue, live.in_progress, live.bot_active) == (1, 1, 1)
    assert live.longest_wait_sec == 12 * 60  # Larissa está na fila há 12 minutos


async def test_indicadores_da_semana(
    container: Container, store: MemoryStore, clock: FixedClock, agents_store: AgentsStore, ai_store: AiStore
) -> None:
    agents_store.runs += [
        run(clock, "c_joao", "a_vendas", 1200, cited_documents=("d_precos", "d_frete")),
        run(clock, "c_joao", "a_vendas", 900, created_at=clock.now() - timedelta(minutes=1)),
        run(clock, "c_larissa", "a_vendas", 4000, outcome=Outcome.HANDOFF, cited_documents=("d_precos",)),
        run(clock, "c_rafael", "a_trocas", 2500, error="model_unavailable", outcome=Outcome.HANDOFF),
        run(clock, None, "a_vendas", 99_999, is_test=True),  # simulador não entra
        run(clock, "c_joao", "a_vendas", 7000, created_at=clock.now() - timedelta(days=10)),  # fora do período
    ]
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
            cost_brl=Decimal("0.05"),
            price_version=catalog.PRICE_VERSION,
            usd_brl=Decimal("5.5"),
            created_at=clock.now() - timedelta(minutes=5),
            agent_id="a_vendas",
        )
    )
    # Carlos assume a conversa da Larissa 3 minutos depois de agora (15 minutos de fila no total).
    clock.advance(minutes=3)
    await container.inbox.take_over(actor(store, "u_carlos"), "c_larissa")

    o = await container.reports.overview(actor(store), Period.LAST_7_DAYS)
    k = o.kpis
    assert (k.conversations.value, k.conversations.previous) == (3, 0)
    assert k.bot_resolution_rate.value == pytest.approx(1 / 3, abs=1e-3)
    assert (k.handoffs.value, k.handoffs_auto, k.handoffs_manual) == (2, 1, 1)
    assert k.median_time_to_assume_sec.value == 15 * 60
    # Primeira resposta por conversa: 1200 (João), 4000 (Larissa), 2500 (Rafael) → p95 é 4000.
    assert k.p95_first_response_ms.value == 4000
    assert k.failed_runs.value == 1

    assert len(o.timeline) == 7 and o.timeline[-1].label == "ter 01" and o.timeline[0].label == "qua 25"
    assert (o.timeline[-1].bot_resolved, o.timeline[-1].handed_off) == (1, 2)
    reasons = {r.reason: (r.auto, r.manual) for r in o.handoff_reasons}
    assert reasons["system_action"] == (1, 0) and reasons["complaint"] == (0, 1) and len(reasons) == 6

    agents = {a.id: a for a in o.agents}
    assert set(agents) == {"a_vendas", "a_trocas"}  # os ativos da versão no ar
    vendas = agents["a_vendas"]
    assert (vendas.version, vendas.conversations, vendas.failures, vendas.tokens) == ("v1", 2, 0, 1750)
    assert vendas.resolution_rate == pytest.approx(2 / 3, abs=1e-3)
    assert (vendas.p50_latency_ms, vendas.p95_latency_ms) == (1200, 4000)
    assert (agents["a_trocas"].failures, agents["a_trocas"].resolution_rate) == (1, 0.0)

    assert [(d.id, d.citations, d.base) for d in o.top_documents] == [
        ("d_precos", 2, "Manual de produtos"),
        ("d_frete", 1, "Promoções"),
    ]
    assert {c.channel: c.conversations for c in o.channels} == {"whatsapp": 2, "telegram": 1, "internal": 0}


async def test_hoje_por_hora_e_30_dias_por_dia(container: Container, store: MemoryStore) -> None:
    today = await container.reports.overview(actor(store), Period.TODAY)
    assert [t.label for t in today.timeline] == [f"{h}h" for h in range(10)]  # 0h a 9h em São Paulo
    # As conversas de demonstração começaram entre 8h15 e 8h51.
    assert today.timeline[8].bot_resolved + today.timeline[8].handed_off == 3
    month = await container.reports.overview(actor(store), Period.LAST_30_DAYS)
    assert len(month.timeline) == 30 and month.timeline[-1].label == "01/12"


async def test_perguntas_sem_resposta_so_para_quem_ve_tudo_e_redigidas(
    container: Container, store: MemoryStore
) -> None:
    for name in ("Ana", "Bia"):
        token = (await container.customer_chat.start_widget("wk_aurora_demo", name)).token
        await container.customer_chat.widget_message("wk_aurora_demo", token, f"Qual o prazo de entrega? CPF {CPF}")
    token = (await container.customer_chat.start_widget("wk_aurora_demo", "Caio")).token
    await container.customer_chat.widget_message("wk_aurora_demo", token, "Vocês têm loja em Campina Grande?")

    manager = await container.reports.overview(actor(store), Period.LAST_7_DAYS)
    [top, other] = manager.unanswered
    assert (top.question, top.count) == ("Qual o prazo de entrega? CPF [CPF_1]", 2)
    assert other.count == 1 and CPF not in repr(manager)
    employee = await container.reports.overview(actor(store, "u_carlos"), Period.LAST_7_DAYS)
    assert employee.unanswered == []


def test_percentil() -> None:
    assert percentile([], 95) == 0
    assert percentile([10], 50) == 10
    assert percentile(list(range(1, 21)), 95) == 19
    assert percentile([300, 100, 200], 50) == 200
