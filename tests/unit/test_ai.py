"""IA: escolha de modelo, reserva, orçamento, registro de uso sem texto e a tela de provedores."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from assessoria.modules.ai.application.gateway import ModelGateway
from assessoria.modules.ai.application.service import AiService, UsagePeriod
from assessoria.modules.ai.domain import catalog
from assessoria.modules.ai.domain.models import (
    Budget,
    LlmUsage,
    OnLimit,
    ProviderId,
    ProviderKey,
    ProviderStatus,
    StageConfig,
)
from assessoria.modules.identity.domain.models import Actor, Company, User
from assessoria.shared.domain.errors import Conflict, Forbidden, InvalidInput
from assessoria.shared.domain.llm import CallContext, LlmMessage, LlmRequest, ModelUnavailable, Stage
from assessoria.shared.domain.permissions import Role
from tests.fakes import AiStore, FakeProvider, FakeStats, FixedClock, FixedRate, MemoryAiUnitOfWork

COMPANY = Company("c_aurora", "Aurora Calçados", "varejo", "America/Sao_Paulo")
RATE = Decimal("5.50")
KEYS = {
    ProviderId.ANTHROPIC: "sk-ant-api-123456789012345678",
    ProviderId.OPENAI: "sk-proj-123456789012345678ABCD",
    ProviderId.GEMINI: "AIzaSy123456789012345678wxyz",
}
REQUEST = LlmRequest("Você atende clientes.", (LlmMessage("user", "Qual o prazo?"),))
CTX = CallContext("c_aurora", Stage.SPECIALISTS, conversation_id="c_1", run_id="r_1", agent_id="a_vendas")


def actor(role: Role = Role.ADMIN) -> Actor:
    user = User("u_1", "c_aurora", "Ana", "ana@x.com", role, "h", False, True, datetime(2026, 1, 1, tzinfo=UTC))
    return Actor.of(user, COMPANY)


class Env:
    def __init__(self, *connected: ProviderId) -> None:
        self.store = AiStore()
        self.clock = FixedClock()
        self.providers = {p: FakeProvider() for p in ProviderId}
        self.stats = FakeStats(total=40, resolved=25)
        for p in connected:
            self.store.keys[("c_aurora", p)] = ProviderKey("c_aurora", p, KEYS[p], self.clock.now())

    def uow(self) -> MemoryAiUnitOfWork:
        return MemoryAiUnitOfWork(self.store)

    def gateway(self) -> ModelGateway:
        return ModelGateway(self.uow, self.providers, self.clock, FixedRate(RATE), timeout_seconds=20)

    def service(self) -> AiService:
        return AiService(self.uow, dict(self.providers), self.stats, self.clock, FixedRate(RATE))

    def usage(self, at: datetime, cost: str, **extra: object) -> None:
        fields: dict[str, object] = {
            "id": f"lu_{len(self.store.usage)}",
            "company_id": "c_aurora",
            "stage": Stage.SPECIALISTS,
            "provider": ProviderId.ANTHROPIC,
            "model_id": "claude-opus-5-5",
            "input_tokens": 1000,
            "output_tokens": 200,
            "latency_ms": 900,
            "is_fallback": False,
            "cost_brl": Decimal(cost),
            "price_version": catalog.PRICE_VERSION,
            "usd_brl": RATE,
            "created_at": at,
        } | extra
        self.store.usage.append(LlmUsage(**fields))  # type: ignore[arg-type]


# ---------- gateway ----------


async def test_usa_o_modelo_da_etapa_e_registra_custo_sem_texto() -> None:
    env = Env(ProviderId.ANTHROPIC, ProviderId.OPENAI)
    result = await env.gateway().generate(CTX, REQUEST)
    assert result.text == "claude-opus-5-5: ok"
    [usage] = env.store.usage
    assert (usage.model_id, usage.provider, usage.is_fallback, usage.error) == (
        "claude-opus-5-5",
        ProviderId.ANTHROPIC,
        False,
        None,
    )
    assert (usage.conversation_id, usage.run_id, usage.agent_id) == ("c_1", "r_1", "a_vendas")
    assert usage.region == "global" and usage.price_version == catalog.PRICE_VERSION
    # 100 tokens de entrada a US$ 4/M e 20 de saída a US$ 20/M, vezes a cotação.
    assert usage.cost_brl == Decimal("0.004400")
    assert "prazo" not in repr(usage) and "atende" not in repr(usage)


async def test_cai_no_reserva_quando_o_principal_falha() -> None:
    env = Env(ProviderId.ANTHROPIC, ProviderId.OPENAI)
    env.providers[ProviderId.ANTHROPIC].failing["claude-opus-5-5"] = "timeout"
    result = await env.gateway().generate(CTX, REQUEST)
    assert result.text == "gpt-6.2-sol: ok"
    first, second = env.store.usage
    assert (first.error, first.cost_brl, first.is_fallback) == ("timeout", Decimal(0), False)
    assert (second.model_id, second.is_fallback, second.region) == ("gpt-6.2-sol", True, "us")


async def test_sem_chave_tenta_o_reserva_e_sem_nada_levanta() -> None:
    env = Env(ProviderId.OPENAI)
    assert (await env.gateway().generate(CTX, REQUEST)).text == "gpt-6.2-sol: ok"
    assert env.store.usage[0].error == "provider_not_connected"

    nobody = Env()
    with pytest.raises(ModelUnavailable):
        await nobody.gateway().generate(CTX, REQUEST)
    assert [u.error for u in nobody.store.usage] == ["provider_not_connected", "provider_not_connected"]


async def test_modelo_escolhido_na_tela_vale_na_hora() -> None:
    env = Env(ProviderId.GEMINI)
    config = StageConfig("c_aurora", Stage.SPECIALISTS, "gemini-3.8-flash", None)
    env.store.stages[("c_aurora", Stage.SPECIALISTS)] = config
    assert (await env.gateway().generate(CTX, REQUEST)).text == "gemini-3.8-flash: ok"


async def test_orcamento_estourado_troca_para_o_mais_barato_so_se_configurado() -> None:
    env = Env(ProviderId.ANTHROPIC, ProviderId.OPENAI)
    env.usage(env.clock.now() - timedelta(hours=1), "600")
    env.store.budgets["c_aurora"] = Budget("c_aurora", Decimal(500), OnLimit.ALERT)
    assert (await env.gateway().generate(CTX, REQUEST)).text == "claude-opus-5-5: ok"

    env.store.budgets["c_aurora"] = Budget("c_aurora", Decimal(500), OnLimit.DOWNGRADE)
    assert (await env.gateway().generate(CTX, REQUEST)).text == "claude-haiku-5-5: ok"

    # O gasto do mês passado não conta.
    env.store.usage = []
    env.usage(datetime(2026, 11, 30, tzinfo=UTC), "900")
    assert (await env.gateway().generate(CTX, REQUEST)).text == "claude-opus-5-5: ok"


# ---------- tela de IA ----------


async def test_so_o_administrador_ve_a_tela_de_ia() -> None:
    service = Env().service()
    for role in (Role.MANAGER, Role.AGENT):
        with pytest.raises(Forbidden):
            await service.config(actor(role))


async def test_configuracao_inicial() -> None:
    env = Env(ProviderId.ANTHROPIC)
    view = await env.service().config(actor())
    status = {p.id: (p.status, p.key_masked) for p in view.providers}
    assert status[ProviderId.ANTHROPIC] == (ProviderStatus.CONNECTED, "sk-ant-••••5678")
    assert status[ProviderId.OPENAI] == (ProviderStatus.DISCONNECTED, None)
    assert [s.stage for s in view.stages] == list(Stage)
    assert view.stages[0].model_id == "claude-opus-5-5"
    assert view.budget == Budget("c_aurora", None, OnLimit.ALERT)
    estimates = {m.info.id: m.estimated_per_1k for m in view.models}
    assert estimates["claude-haiku-5-5"] < estimates["claude-sonnet-5-5"] < estimates["claude-opus-5-5"]
    assert estimates["text-embedding-3-small"] < Decimal("1")


async def test_estimativa_usa_a_media_da_empresa_com_uso_suficiente() -> None:
    env = Env(ProviderId.ANTHROPIC)
    typical = {m.info.id: m.estimated_per_1k for m in (await env.service().config(actor())).models}
    for i in range(25):
        env.usage(env.clock.now() - timedelta(days=1), "0.1", conversation_id=f"c_{i}", input_tokens=50_000)
    measured = {m.info.id: m.estimated_per_1k for m in (await env.service().config(actor())).models}
    assert measured["claude-opus-5-5"] > typical["claude-opus-5-5"]


async def test_salvar_chave_valida_e_guarda_so_mascarada_na_tela() -> None:
    env = Env()
    service = env.service()
    view = await service.save_key(actor(), ProviderId.GEMINI, f"  {KEYS[ProviderId.GEMINI]} ")
    assert env.providers[ProviderId.GEMINI].checked == [KEYS[ProviderId.GEMINI]]
    gemini = next(p for p in view.providers if p.id is ProviderId.GEMINI)
    assert gemini.key_masked == "AIza••••wxyz" and gemini.checked_at == env.clock.now()
    assert KEYS[ProviderId.GEMINI] not in repr(view)

    for provider, key in (
        (ProviderId.OPENAI, "AIza-qualquer-coisa-123456"),
        (ProviderId.OPENAI, KEYS[ProviderId.ANTHROPIC]),
        (ProviderId.ANTHROPIC, "sk-ant-curta"),
    ):
        with pytest.raises(InvalidInput) as wrong:
            await service.save_key(actor(), provider, key)
        assert wrong.value.code == "invalid_key"

    env.providers[ProviderId.OPENAI].rejected_keys.add(KEYS[ProviderId.OPENAI])
    with pytest.raises(InvalidInput) as rejected:
        await service.save_key(actor(), ProviderId.OPENAI, KEYS[ProviderId.OPENAI])
    assert rejected.value.code == "key_rejected"
    assert ("c_aurora", ProviderId.OPENAI) not in env.store.keys

    env.providers[ProviderId.ANTHROPIC].unreachable = True
    with pytest.raises(InvalidInput) as offline:
        await service.save_key(actor(), ProviderId.ANTHROPIC, KEYS[ProviderId.ANTHROPIC])
    assert offline.value.code == "provider_unreachable"


async def test_nao_remove_chave_de_provedor_em_uso() -> None:
    env = Env(ProviderId.ANTHROPIC, ProviderId.OPENAI, ProviderId.GEMINI)
    service = env.service()
    with pytest.raises(Conflict) as in_use:
        await service.remove_key(actor(), ProviderId.OPENAI)  # é o reserva do roteador
    assert in_use.value.code == "provider_in_use"
    view = await service.remove_key(actor(), ProviderId.GEMINI)
    assert next(p for p in view.providers if p.id is ProviderId.GEMINI).status is ProviderStatus.DISCONNECTED


async def test_trocar_modelo_da_etapa() -> None:
    env = Env(ProviderId.ANTHROPIC)
    service = env.service()
    view = await service.save_stage(actor(), Stage.ROUTER, "claude-haiku-5-5", "claude-sonnet-5-5")
    assert view.stages[0] == StageConfig("c_aurora", Stage.ROUTER, "claude-haiku-5-5", "claude-sonnet-5-5")
    cases = [
        (Stage.EMBEDDINGS, "claude-haiku-5-5", None, "model_not_allowed"),
        (Stage.ROUTER, "modelo-que-nao-existe", None, "model_not_allowed"),
        (Stage.ROUTER, "gpt-6.2-sol", None, "provider_not_connected"),
        (Stage.ROUTER, "claude-haiku-5-5", "claude-haiku-5-5", "same_fallback"),
    ]
    for stage, model_id, fallback, code in cases:
        with pytest.raises(InvalidInput) as error:
            await service.save_stage(actor(), stage, model_id, fallback)
        assert error.value.code == code


async def test_orcamento() -> None:
    service = Env().service()
    view = await service.save_budget(actor(), Decimal("750.5"), OnLimit.DOWNGRADE)
    assert view.budget == Budget("c_aurora", Decimal("750.50"), OnLimit.DOWNGRADE)
    assert (await service.save_budget(actor(), None, OnLimit.ALERT)).budget.monthly_limit is None
    with pytest.raises(InvalidInput):
        await service.save_budget(actor(), Decimal(0), OnLimit.ALERT)


async def test_uso_e_custo_por_periodo() -> None:
    env = Env(ProviderId.ANTHROPIC)
    now = env.clock.now()  # 2026-12-01 12:00 UTC, 09:00 em São Paulo
    env.usage(now - timedelta(hours=1), "2.00", stage=Stage.ROUTER, model_id="claude-haiku-5-5")
    env.usage(now - timedelta(hours=2), "3.00", is_fallback=True)
    env.usage(now - timedelta(hours=2), "9.00", error="timeout")  # falha não entra na conta
    env.usage(now - timedelta(days=3), "5.00", provider=ProviderId.OPENAI, model_id="gpt-6.2-sol")
    env.usage(now - timedelta(days=10), "7.00")  # período anterior aos 7 dias
    env.store.budgets["c_aurora"] = Budget("c_aurora", Decimal(100), OnLimit.ALERT)

    week = await env.service().usage(actor(), UsagePeriod.LAST_7_DAYS)
    assert week.total_cost == Decimal("10.00") and week.previous_total_cost == Decimal("7.00")
    assert (week.conversations, week.resolved_by_ai) == (40, 25)
    assert week.cost_per_resolved == Decimal("0.4")
    assert len(week.by_day) == 7 and week.by_day[-1][0].isoformat() == "2026-12-01"
    assert week.by_day[-1][1][ProviderId.ANTHROPIC] == Decimal("5.00")
    assert week.by_day[3][1][ProviderId.OPENAI] == Decimal("5.00")
    stages = {s.stage: s for s in week.by_stage}
    assert (stages[Stage.ROUTER].calls, stages[Stage.ROUTER].tokens) == (1, 1200)
    assert stages[Stage.OCR].calls == 0
    assert [m.model_id for m in week.by_model] == ["gpt-6.2-sol", "claude-opus-5-5", "claude-haiku-5-5"]
    assert week.by_model[1].fallback_calls == 1

    month = await env.service().usage(actor(), UsagePeriod.MONTH)
    # Hoje é dia 1: só o que foi gasto hoje (no fuso da empresa) conta no mês.
    assert month.month_spent == Decimal("5.00") and month.month_limit == Decimal(100)
    assert month.month_projected == Decimal("5.00") * 31  # dezembro tem 31 dias
    assert len(month.by_day) == 1

    thirty = await env.service().usage(actor(), UsagePeriod.LAST_30_DAYS)
    assert thirty.total_cost == Decimal("17.00") and len(thirty.by_day) == 30
