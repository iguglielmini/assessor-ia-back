"""Contratos HTTP de IA. Mesmos campos de `src/features/ai/types.ts` no front."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import Field

from assessoria.modules.ai.application.service import AiConfigView, UsagePeriod, UsageView
from assessoria.modules.ai.domain.models import OnLimit, ProviderId, ProviderStatus, Tier
from assessoria.shared.domain.llm import Stage
from assessoria.shared.infrastructure.http.schemas import CamelModel, UtcDatetime


def _money(value: Decimal) -> float:
    """Reais com 4 casas. Quem arredonda para exibir é o front: com 2 casas aqui, uma etapa barata
    (busca no conhecimento, alguns segundos de áudio) chegava como 0 e a tela mostrava R$ 0,00."""
    return float(value.quantize(Decimal("0.0001")))


class ProviderOut(CamelModel):
    id: ProviderId
    status: ProviderStatus
    key_masked: str | None
    checked_at: UtcDatetime | None
    error_message: str | None


class ModelOut(CamelModel):
    id: str
    provider: ProviderId
    name: str
    stages: list[Stage]
    tier: Tier
    #: O gerador de camelCase escreveria "estimatedPer1K"; o front usa "estimatedPer1k".
    estimated_per_1k: float = Field(alias="estimatedPer1k")
    #: Custo por minuto de áudio, em reais, nos modelos que transcrevem (etapa Áudio). None nos outros.
    per_minute: float | None


class StageConfigOut(CamelModel):
    stage: Stage
    model_id: str
    fallback_model_id: str | None
    #: O principal já é o mais barato entre os provedores conectados: rebaixar por orçamento não muda nada.
    at_cheapest: bool


class BudgetOut(CamelModel):
    monthly_limit: float | None
    on_limit: OnLimit


class AiConfigOut(CamelModel):
    providers: list[ProviderOut]
    models: list[ModelOut]
    stages: list[StageConfigOut]
    budget: BudgetOut

    @classmethod
    def of(cls, view: AiConfigView) -> AiConfigOut:
        return cls(
            providers=[
                ProviderOut(
                    id=p.id,
                    status=p.status,
                    key_masked=p.key_masked,
                    checked_at=p.checked_at,
                    error_message=p.error_message,
                )
                for p in view.providers
            ],
            models=[
                ModelOut(
                    id=m.info.id,
                    provider=m.info.provider,
                    name=m.info.name,
                    stages=list(m.info.stages),
                    tier=m.info.tier,
                    estimated_per_1k=_money(m.estimated_per_1k),
                    per_minute=float(m.per_minute) if m.per_minute is not None else None,
                )
                for m in view.models
            ],
            stages=[
                StageConfigOut(
                    stage=s.stage,
                    model_id=s.model_id,
                    fallback_model_id=s.fallback_model_id,
                    at_cheapest=s.stage in view.at_cheapest,
                )
                for s in view.stages
            ],
            budget=BudgetOut(
                monthly_limit=_money(view.budget.monthly_limit) if view.budget.monthly_limit is not None else None,
                on_limit=view.budget.on_limit,
            ),
        )


class KeyIn(CamelModel):
    key: str = Field(max_length=500)


class StageConfigIn(CamelModel):
    stage: Stage
    model_id: str = Field(max_length=60)
    fallback_model_id: str | None = Field(default=None, max_length=60)


class BudgetIn(CamelModel):
    monthly_limit: Decimal | None = Field(default=None, max_digits=12, decimal_places=2)
    on_limit: OnLimit


class MonthOut(CamelModel):
    spent: float
    projected: float
    limit: float | None


class DayOut(CamelModel):
    date: date
    costs: dict[ProviderId, float]


class StageUsageOut(CamelModel):
    stage: Stage
    calls: int
    tokens: int
    cost: float
    #: Segundos de áudio transcritos no período (só a etapa Áudio; zero nas outras).
    seconds: int


class ModelUsageOut(CamelModel):
    model_id: str
    provider: ProviderId
    name: str
    calls: int
    input_tokens: int
    output_tokens: int
    cost: float
    fallback_calls: int


class CacheOut(CamelModel):
    """Cache do provedor no período: entrada lida do cache e gravada nele, e a economia (em reais;
    negativa quando gravar custou mais do que ler economizou)."""

    read_tokens: int
    write_tokens: int
    savings: float


class UsageOut(CamelModel):
    period: UsagePeriod
    currency: str = "BRL"
    total_cost: float
    previous_total_cost: float
    conversations: int
    previous_conversations: int
    resolved_by_ai: int
    cost_per_resolved: float
    previous_cost_per_resolved: float
    month: MonthOut
    by_day: list[DayOut]
    by_stage: list[StageUsageOut]
    by_model: list[ModelUsageOut]
    cache: CacheOut

    @classmethod
    def of(cls, view: UsageView) -> UsageOut:
        return cls(
            period=view.period,
            cache=CacheOut(
                read_tokens=view.cache_read_tokens,
                write_tokens=view.cache_write_tokens,
                savings=_money(view.cache_savings),
            ),
            total_cost=_money(view.total_cost),
            previous_total_cost=_money(view.previous_total_cost),
            conversations=view.conversations,
            previous_conversations=view.previous_conversations,
            resolved_by_ai=view.resolved_by_ai,
            cost_per_resolved=_money(view.cost_per_resolved),
            previous_cost_per_resolved=_money(view.previous_cost_per_resolved),
            month=MonthOut(
                spent=_money(view.month_spent),
                projected=_money(view.month_projected),
                limit=_money(view.month_limit) if view.month_limit is not None else None,
            ),
            by_day=[DayOut(date=d, costs={p: _money(c) for p, c in costs.items()}) for d, costs in view.by_day],
            by_stage=[
                StageUsageOut(stage=s.stage, calls=s.calls, tokens=s.tokens, cost=_money(s.cost), seconds=s.seconds)
                for s in view.by_stage
            ],
            by_model=[
                ModelUsageOut(
                    model_id=m.model_id,
                    provider=m.provider,
                    name=m.name,
                    calls=m.calls,
                    input_tokens=m.input_tokens,
                    output_tokens=m.output_tokens,
                    cost=_money(m.cost),
                    fallback_calls=m.fallback_calls,
                )
                for m in view.by_model
            ],
        )
