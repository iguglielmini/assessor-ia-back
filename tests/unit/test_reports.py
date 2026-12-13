"""Painel: números calculados a partir das conversas, transbordos, execuções e uso de IA.

O relógio fixo é 2026-12-01 12:00 UTC (9h em São Paulo, uma terça). As conversas de demonstração
começaram entre 9 e 45 minutos antes.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from assessoria.container import Container
from assessoria.modules.agents.domain.models import AgentRun, HandoffKind, IntentScore, Outcome
from assessoria.modules.ai.domain import catalog
from assessoria.modules.ai.domain.models import Budget, LlmUsage, OnLimit, ProviderId
from assessoria.modules.conversations.domain.models import Author
from assessoria.modules.identity.domain.models import Actor
from assessoria.modules.reports.application.service import Period, percentile
from assessoria.shared.domain.errors import Forbidden, NotFound
from assessoria.shared.domain.llm import Stage
from tests.fakes import AgentsStore, AiStore, ConversationStore, FixedClock, KnowledgeStore, MemoryStore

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
    assert reasons["system_action"] == (1, 0) and reasons["complaint"] == (0, 1) and len(reasons) == 7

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


# ---------- raio-x de uma conversa (decisão 0023) ----------


def usage(clock: FixedClock, run_id: str, stage: Stage, cost: str, **kw: object) -> LlmUsage:
    fields: dict[str, object] = {
        "id": f"lu_{run_id}_{stage.value}",
        "company_id": "c_aurora",
        "stage": stage,
        "provider": ProviderId.ANTHROPIC,
        "model_id": "claude-haiku-5-5",
        "input_tokens": 800,
        "output_tokens": 120,
        "latency_ms": 700,
        "is_fallback": False,
        "cost_brl": Decimal(cost),
        "price_version": catalog.PRICE_VERSION,
        "usd_brl": Decimal("5.5"),
        "created_at": clock.now() - timedelta(minutes=5),
        "run_id": run_id,
    } | kw
    return LlmUsage(**fields)  # type: ignore[arg-type]


async def test_raio_x_das_respostas_do_bot(
    container: Container,
    store: MemoryStore,
    chats: ConversationStore,
    clock: FixedClock,
    agents_store: AgentsStore,
    ai_store: AiStore,
) -> None:
    bot = next(m for m in chats.messages.values() if m.conversation_id == "c_joao" and m.author is Author.BOT)
    chats.messages[bot.id] = replace(bot, run_id="r_1")
    agents_store.runs += [
        run(clock, "c_joao", "a_vendas", 1800, id="r_1", cited_documents=("d_precos", "d_apagado")),
        # Atendimento da mesma conversa sem mensagem ligada (ex.: antes da decisão 0023): fica de fora.
        run(clock, "c_joao", "a_vendas", 900, id="r_solto"),
    ]
    ai_store.usage += [
        usage(clock, "r_1", Stage.ROUTER, "0.01", prompt="recepcao@abc123def456"),
        usage(clock, "r_1", Stage.SPECIALISTS, "0.04", agent_id="a_vendas", created_at=clock.now()),
        usage(clock, "r_outro", Stage.SPECIALISTS, "9"),
    ]

    [insight] = await container.reports.conversation_runs(actor(store), "c_joao")
    assert (insight.id, insight.version, insight.outcome, insight.latency_ms) == ("r_1", 1, "answered", 1800)
    assert [(i.agent_id, i.selected) for i in insight.intents] == [("a_vendas", True), ("a_outro", False)]
    assert [(c.stage, c.prompt, c.agent_id) for c in insight.calls] == [
        ("router", "recepcao@abc123def456", None),
        ("specialists", None, "a_vendas"),
    ]
    assert (insight.cost_brl, insight.tokens) == (Decimal("0.05"), 1840)
    assert [(d.id, d.title, d.base) for d in insight.documents] == [
        ("d_precos", "Tabela de preços e numeração", "Manual de produtos"),
        ("d_apagado", None, None),  # apagado da base depois do atendimento
    ]
    assert insight.documents[0].base_id == "b_manual"

    # Conversa sem resposta ligada a atendimento: lista vazia.
    assert await container.reports.conversation_runs(actor(store), "c_rafael") == []


async def test_raio_x_so_para_quem_edita_os_agentes(container: Container, store: MemoryStore) -> None:
    with pytest.raises(Forbidden):
        await container.reports.conversation_runs(actor(store, "u_carlos"), "c_joao")
    with pytest.raises(NotFound):
        await container.reports.conversation_runs(actor(store), "c_de_outra_empresa")


# ---------- qualidade por assistente (tela de Agentes) ----------


async def test_qualidade_por_assistente(
    container: Container, store: MemoryStore, clock: FixedClock, agents_store: AgentsStore, ai_store: AiStore
) -> None:
    week_ago = clock.now() - timedelta(days=8)
    agents_store.runs += [
        run(clock, "c_joao", "a_vendas", 1000, id="r1"),
        run(clock, "c_joao", "a_vendas", 3000, id="r2", outcome=Outcome.ASKED),
        run(clock, "c_larissa", "a_vendas", 5000, id="r3", outcome=Outcome.HANDOFF, handoff=HandoffKind.NO_ANSWER),
        run(clock, "c_rafael", "a_trocas", 2000, id="r4", outcome=Outcome.HANDOFF, handoff=HandoffKind.NO_ANSWER),
        run(clock, "c_rafael", "a_trocas", 2100, id="r5", outcome=Outcome.HANDOFF, handoff=HandoffKind.RULES),
        # Assistente que já saiu da versão no ar, mas atendeu no período: aparece pelo nome da época.
        run(clock, "c_joao", "a_antigo", 900, id="r6", intents=(IntentScore("a_antigo", "Frete", 0.8, True),)),
        # Só a Recepção: cumprimento e regra de encaminhamento.
        run(clock, "c_joao", "-", 300, id="r7", outcome=Outcome.GREETED, intents=()),
        run(clock, "c_joao", "-", 400, id="r8", outcome=Outcome.HANDOFF, handoff=HandoffKind.RULE_MATCH, intents=()),
        # Semana anterior (para a comparação) e simulador (fica de fora).
        run(clock, "c_joao", "a_vendas", 800, id="r9", created_at=week_ago, outcome=Outcome.HANDOFF),
        run(clock, None, "a_vendas", 800, id="r10", is_test=True),
    ]
    ai_store.usage += [
        usage(clock, "r1", Stage.SPECIALISTS, "0.04", agent_id="a_vendas"),
        usage(clock, "r2", Stage.SPECIALISTS, "0.02", agent_id="a_vendas", id="lu_r2"),
        usage(clock, "r1", Stage.ROUTER, "0.01"),
        usage(clock, "r10", Stage.SPECIALISTS, "5", agent_id="a_vendas"),  # simulador: não conta
    ]

    q = await container.reports.agents_quality(actor(store), Period.LAST_7_DAYS)
    assert (q.version, q.runs, q.cost_brl) == (1, 8, Decimal("0.07"))
    agents = {a.id: a for a in q.agents}
    assert [a.id for a in q.agents] == ["a_vendas", "a_trocas", "a_antigo"]  # no ar primeiro

    vendas = agents["a_vendas"]
    assert (vendas.runs, vendas.previous_runs, vendas.conversations) == (3, 1, 2)
    assert vendas.resolution_rate == pytest.approx(2 / 3, abs=1e-3)  # pedir detalhe não é transbordo
    assert vendas.previous_resolution_rate == 0.0
    assert [(h.reason, h.count) for h in vendas.handoffs] == [("no_answer", 1)]
    assert (vendas.p50_latency_ms, vendas.p95_latency_ms) == (3000, 5000)
    assert (vendas.cost_brl, vendas.cost_per_run) == (Decimal("0.06"), Decimal("0.02"))

    trocas = agents["a_trocas"]
    assert trocas.resolution_rate == 0.0 and trocas.previous_resolution_rate is None
    assert [(h.reason, h.count) for h in trocas.handoffs] == [("no_answer", 1), ("rules", 1)]
    assert (trocas.cost_brl, trocas.cost_per_run) == (Decimal(0), Decimal(0))

    antigo = agents["a_antigo"]
    assert (antigo.name, antigo.live, antigo.runs) == ("Frete", False, 1)

    assert (q.reception.runs, q.reception.greeted, q.reception.cost_brl) == (2, 1, Decimal("0.01"))
    assert [(h.reason, h.count) for h in q.reception.handoffs] == [("rule_match", 1)]


async def test_qualidade_so_para_quem_edita_os_agentes(container: Container, store: MemoryStore) -> None:
    with pytest.raises(Forbidden):
        await container.reports.agents_quality(actor(store, "u_carlos"), Period.TODAY)
    empty = await container.reports.agents_quality(actor(store), Period.TODAY)
    assert empty.runs == 0 and all(a.runs == 0 and a.cost_per_run == 0 for a in empty.agents)


# ---------- números de cada versão (histórico) ----------


async def test_numeros_de_cada_versao(
    container: Container, store: MemoryStore, clock: FixedClock, agents_store: AgentsStore, ai_store: AiStore
) -> None:
    # v1: 20 atendimentos, 5 transbordos. v2: 25, 2 transbordos. v3: só 4 (cedo demais para comparar).
    for n in range(20):
        handoff = n < 5
        agents_store.runs.append(
            run(
                clock,
                "c_joao",
                "a_vendas",
                1000 + n * 100,
                id=f"v1_{n}",
                version=1,
                outcome=Outcome.HANDOFF if handoff else Outcome.ANSWERED,
                handoff=(HandoffKind.NO_ANSWER if n < 3 else HandoffKind.RULES) if handoff else None,
            )
        )
    for n in range(25):
        agents_store.runs.append(
            run(
                clock,
                "c_joao",
                "a_vendas",
                900,
                id=f"v2_{n}",
                version=2,
                outcome=Outcome.HANDOFF if n < 2 else Outcome.ANSWERED,
                handoff=HandoffKind.CUSTOMER_ASKED if n < 2 else None,
                error="timeout" if n == 0 else None,
            )
        )
    agents_store.runs += [run(clock, "c_joao", "a_vendas", 700, id=f"v3_{n}", version=3) for n in range(4)]
    # Simulador e atendimento sem versão (nada no ar) ficam de fora.
    agents_store.runs += [
        run(clock, None, "a_vendas", 700, id="teste", version=3, is_test=True),
        run(clock, "c_joao", "a_vendas", 700, id="sem_versao", version=None),
    ]
    ai_store.usage += [
        usage(clock, "v2_0", Stage.SPECIALISTS, "0.50"),
        usage(clock, "v2_1", Stage.ROUTER, "0.25"),
        usage(clock, "teste", Stage.SPECIALISTS, "9"),
    ]

    v3, v2, v1 = await container.reports.versions_quality(actor(store))
    assert (v1.version, v1.runs, v1.resolution_rate, v1.enough, v1.resolution_change) == (1, 20, 0.75, True, None)
    assert [(h.reason, h.count) for h in v1.handoffs] == [("no_answer", 3), ("rules", 2)]
    assert (v1.p50_latency_ms, v1.p95_latency_ms) == (1900, 2800)

    assert (v2.runs, v2.resolution_rate, v2.failures) == (25, 0.92, 1)
    assert v2.resolution_change == 17.0  # 92% contra 75%
    assert (v2.cost_brl, v2.cost_per_run) == (Decimal("0.75"), Decimal("0.03"))

    assert (v3.runs, v3.enough, v3.resolution_change) == (4, False, None)
    assert (v3.cost_brl, v3.cost_per_run) == (Decimal(0), Decimal(0))


async def test_numeros_de_versao_so_para_quem_edita_os_agentes(container: Container, store: MemoryStore) -> None:
    with pytest.raises(Forbidden):
        await container.reports.versions_quality(actor(store, "u_carlos"))
    assert await container.reports.versions_quality(actor(store)) == []


# ---------- avisos ----------


def _runs(clock: FixedClock, prefix: str, n: int, latency: int = 1000, **kw: object) -> list[AgentRun]:
    return [run(clock, "c_joao", "a_vendas", latency, id=f"{prefix}{i}", **kw) for i in range(n)]


async def test_sem_avisos_quando_esta_tudo_normal(container: Container, store: MemoryStore) -> None:
    assert await container.reports.alerts(actor(store, "u_italo")) == []


async def test_aviso_de_falhas_reserva_e_demora(
    container: Container, store: MemoryStore, clock: FixedClock, agents_store: AgentsStore, ai_store: AiStore
) -> None:
    # Última hora: 10 atendimentos, 3 com erro, os mais lentos passando de 15 s.
    agents_store.runs += _runs(clock, "ok", 7, latency=2000) + _runs(clock, "erro", 3, latency=16000, error="timeout")
    # Antigo (fora da janela de 1 hora): não conta.
    agents_store.runs += _runs(clock, "velho", 20, error="timeout", created_at=clock.now() - timedelta(hours=2))
    ai_store.usage += [
        usage(clock, f"ok{i}", Stage.SPECIALISTS, "0.01", id=f"lu_{i}", is_fallback=i < 4) for i in range(10)
    ]

    alerts = await container.reports.alerts(actor(store))
    assert [(a.code, a.severity) for a in alerts] == [
        ("failures", "critical"),
        ("fallback", "warning"),
        ("slow", "warning"),
    ]
    failures, fallback, slow = alerts
    assert (failures.count, failures.total, failures.id) == (3, 10, "failures:2026-12-01T12")
    assert (fallback.count, fallback.total) == (4, 10)
    assert (slow.total, slow.p95_latency_ms) == (10, 16000)


async def test_poucos_atendimentos_nao_geram_aviso(
    container: Container, store: MemoryStore, clock: FixedClock, agents_store: AgentsStore
) -> None:
    # 2 falhas em 3 atendimentos: abaixo do mínimo de 3 falhas; lentos, mas menos de 10 atendimentos.
    agents_store.runs += _runs(clock, "e", 2, latency=20000, error="x") + _runs(clock, "o", 1)
    assert await container.reports.alerts(actor(store)) == []


async def test_aviso_de_encaminhamentos_depois_de_publicar(
    container: Container, store: MemoryStore, clock: FixedClock, agents_store: AgentsStore
) -> None:
    old = clock.now() - timedelta(days=3)
    # A versão 2 entra no ar (cópia da 1).
    agents_store.publications.append(replace(agents_store.publications[-1], version=2))
    agents_store.runs += _runs(clock, "v1_", 20, created_at=old, version=1)
    # Versão 2: 20 atendimentos, 4 transbordos (80% contra 100%).
    agents_store.runs += _runs(clock, "v2a_", 16, created_at=old, version=2)
    agents_store.runs += _runs(
        clock, "v2b_", 4, created_at=old, version=2, outcome=Outcome.HANDOFF, handoff=HandoffKind.NO_ANSWER
    )
    [alert] = await container.reports.alerts(actor(store))
    assert (alert.code, alert.version, alert.previous_version, alert.change_pts) == ("handoffs_up", 2, 1, -20.0)
    assert alert.id == "handoffs_up:2"


async def test_queda_de_versao_antiga_nao_gera_aviso(
    container: Container, store: MemoryStore, clock: FixedClock, agents_store: AgentsStore
) -> None:
    # A queda foi da versão 2, que não está mais no ar (a publicada é a 1 no cenário dos testes).
    old = clock.now() - timedelta(days=3)
    agents_store.runs += _runs(clock, "a", 20, created_at=old, version=1)
    agents_store.runs += _runs(clock, "b", 20, created_at=old, version=2, outcome=Outcome.HANDOFF)
    assert await container.reports.alerts(actor(store)) == []


async def test_avisos_de_orcamento(
    container: Container, store: MemoryStore, clock: FixedClock, ai_store: AiStore
) -> None:
    admin = actor(store, "u_italo")
    ai_store.budgets["c_aurora"] = Budget("c_aurora", Decimal("10"), OnLimit.DOWNGRADE)
    ai_store.usage.append(usage(clock, "r1", Stage.SPECIALISTS, "0.20", id="lu_a"))
    # Dia 1: R$ 0,20 no dia vira previsão de R$ 6,20 no mês. Abaixo de 80% e da previsão: sem aviso.
    assert await container.reports.alerts(admin) == []

    ai_store.usage.append(usage(clock, "r1", Stage.SPECIALISTS, "0.20", id="lu_b"))
    [near] = await container.reports.alerts(admin)  # previsão de R$ 12,40 passa do limite
    assert (near.code, near.severity, near.id) == ("budget_near", "warning", "budget_near:2026-12")
    assert (near.spent_brl, near.limit_brl, near.projected_brl, near.on_limit) == (
        Decimal("0.40"),
        Decimal("10"),
        Decimal("12.40"),
        "downgrade",
    )

    # Chamada que falhou não conta como gasto.
    ai_store.usage.append(usage(clock, "r1", Stage.SPECIALISTS, "50", id="lu_c", error="timeout"))
    assert (await container.reports.alerts(admin))[0].code == "budget_near"
    ai_store.usage.append(usage(clock, "r1", Stage.SPECIALISTS, "10", id="lu_d"))
    [reached] = await container.reports.alerts(admin)
    assert (reached.code, reached.severity) == ("budget_reached", "critical")

    # Gerente não vê o uso de IA: não vê aviso de orçamento.
    assert await container.reports.alerts(actor(store)) == []
    # Sem limite: nada.
    ai_store.budgets["c_aurora"] = Budget("c_aurora", None, OnLimit.ALERT)
    assert await container.reports.alerts(admin) == []


async def test_avisos_so_para_quem_edita_ou_ve_o_uso(container: Container, store: MemoryStore) -> None:
    with pytest.raises(Forbidden):
        await container.reports.alerts(actor(store, "u_carlos"))


async def test_aviso_de_tentativas_de_manipulacao(
    container: Container, store: MemoryStore, clock: FixedClock, agents_store: AgentsStore
) -> None:
    blocked = {"outcome": Outcome.HANDOFF, "intents": ()}
    agents_store.runs += [
        run(clock, "c_joao", "-", 5, id="r_inj1", handoff=HandoffKind.INJECTION, **blocked),
        run(clock, "c_joao", "-", 5, id="r_leak", handoff=HandoffKind.LEAK, created_at=clock.now(), **blocked),
        # Fora das últimas 24 h e no simulador: não contam.
        run(
            clock,
            "c_joao",
            "-",
            5,
            id="r_old",
            handoff=HandoffKind.INJECTION,
            created_at=clock.now() - timedelta(days=2),
            **blocked,
        ),
        run(clock, None, "-", 5, id="r_test", handoff=HandoffKind.INJECTION, is_test=True, **blocked),
    ]
    [alert] = await container.reports.alerts(actor(store))
    assert (alert.code, alert.severity, alert.count, alert.id) == ("injection", "warning", 2, "injection:r_leak")


async def test_aviso_de_documentos_com_instrucao_escondida(
    container: Container, store: MemoryStore, knowledge_store: KnowledgeStore
) -> None:
    docs = knowledge_store.documents
    docs["d_precos"] = replace(docs["d_precos"], suspicious_chunks=2)
    docs["d_frete"] = replace(docs["d_frete"], suspicious_chunks=1)
    docs["d_inverno"] = replace(docs["d_inverno"], suspicious_chunks=5, active=False)  # inativo: não conta
    [alert] = await container.reports.alerts(actor(store))
    assert (alert.code, alert.count, alert.total) == ("suspicious_documents", 2, 3)
    assert alert.id.startswith("suspicious_documents:d_")
