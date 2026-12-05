"""Casos de uso da tela de Inteligência artificial (só quem tem `usage:view`, o administrador).

- Chaves: validadas com uma chamada barata ao provedor antes de salvar; ficam cifradas e voltam
  só mascaradas (CLAUDE.md, LGPD, regra 11).
- Modelo por etapa: só modelos que servem para a etapa e cujo provedor tem chave.
- Uso e custo: agregados de `llm_usage`, por dia (no fuso da empresa), etapa e modelo.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from zoneinfo import ZoneInfo

from assessoria.modules.identity.domain.models import Actor
from assessoria.shared.domain.errors import Conflict, Forbidden, InvalidInput
from assessoria.shared.domain.llm import Stage
from assessoria.shared.domain.permissions import Permission
from assessoria.shared.domain.ports import Clock

from ..domain import catalog
from ..domain.models import (
    KEY_PREFIX,
    MIN_KEY_LENGTH,
    PROVIDER_NAMES,
    Budget,
    LlmUsage,
    ModelInfo,
    OnLimit,
    ProviderId,
    ProviderKey,
    ProviderStatus,
    StageConfig,
)
from .ports import (
    AiUnitOfWork,
    AiUnitOfWorkFactory,
    ConversationStats,
    EmbeddingsListener,
    KeyRejected,
    LLMProvider,
    ProviderFailure,
    UsdBrl,
)

#: Abaixo disso, a estimativa por mil conversas usa um perfil típico, não a média da empresa.
MIN_CONVERSATIONS_FOR_AVERAGE = 20


class UsagePeriod(StrEnum):
    LAST_7_DAYS = "7d"
    LAST_30_DAYS = "30d"
    MONTH = "month"


@dataclass(frozen=True, slots=True)
class ProviderView:
    id: ProviderId
    status: ProviderStatus
    key_masked: str | None
    checked_at: datetime | None
    error_message: str | None = None


@dataclass(frozen=True, slots=True)
class ModelView:
    info: ModelInfo
    #: Custo estimado por mil conversas, em reais.
    estimated_per_1k: Decimal
    #: Custo estimado por minuto de áudio, em reais (só os modelos que transcrevem).
    per_minute: Decimal | None = None


@dataclass(frozen=True, slots=True)
class AiConfigView:
    providers: list[ProviderView]
    models: list[ModelView]
    stages: list[StageConfig]
    budget: Budget
    #: Etapas cujo modelo principal já é o mais barato entre os provedores conectados: o rebaixamento
    #: por orçamento não muda nada nelas (a tela avisa que só o alerta vale).
    at_cheapest: frozenset[Stage] = frozenset()


@dataclass(frozen=True, slots=True)
class StageUsage:
    stage: Stage
    calls: int
    tokens: int
    cost: Decimal
    #: Segundos de áudio transcritos (só a etapa Áudio).
    seconds: int = 0


@dataclass(frozen=True, slots=True)
class ModelUsage:
    model_id: str
    provider: ProviderId
    name: str
    calls: int
    input_tokens: int
    output_tokens: int
    cost: Decimal
    fallback_calls: int


@dataclass(frozen=True, slots=True)
class UsageView:
    period: UsagePeriod
    total_cost: Decimal
    previous_total_cost: Decimal
    conversations: int
    previous_conversations: int
    resolved_by_ai: int
    cost_per_resolved: Decimal
    previous_cost_per_resolved: Decimal
    month_spent: Decimal
    month_projected: Decimal
    month_limit: Decimal | None
    by_day: list[tuple[date, dict[ProviderId, Decimal]]]
    by_stage: list[StageUsage]
    by_model: list[ModelUsage]
    #: Cache do provedor no período: tokens lidos e gravados, e quanto economizou (em reais).
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cache_savings: Decimal = Decimal(0)


class AiService:
    def __init__(
        self,
        uow: AiUnitOfWorkFactory,
        providers: dict[ProviderId, LLMProvider],
        stats: ConversationStats,
        clock: Clock,
        rates: UsdBrl,
        embeddings_listener: EmbeddingsListener | None = None,
    ) -> None:
        self._embeddings_listener = embeddings_listener
        self._uow = uow
        self._providers = providers
        self._stats = stats
        self._clock = clock
        self._rates = rates

    async def config(self, actor: Actor) -> AiConfigView:
        _require(actor)
        async with self._uow() as uow:
            return await self._view(uow, actor.company.id)

    async def save_key(self, actor: Actor, provider: ProviderId, key: str) -> AiConfigView:
        _require(actor)
        key = key.strip()
        prefix = KEY_PREFIX[provider]
        # A chave da OpenAI começa com "sk-", e a da Anthropic também: confere a mais específica.
        wrong = provider is ProviderId.OPENAI and key.startswith(KEY_PREFIX[ProviderId.ANTHROPIC])
        if not key.startswith(prefix) or len(key) < MIN_KEY_LENGTH or wrong:
            raise InvalidInput(
                f"Essa chave não parece do {PROVIDER_NAMES[provider]}. Ela começa com {prefix}.", code="invalid_key"
            )
        try:
            await self._providers[provider].check_key(key)
        except KeyRejected:
            raise InvalidInput(
                "O provedor recusou essa chave. Ela pode ter sido revogada.", code="key_rejected"
            ) from None
        except ProviderFailure:
            raise InvalidInput(
                f"Não conseguimos falar com o {PROVIDER_NAMES[provider]} agora. Tente de novo em instantes.",
                code="provider_unreachable",
            ) from None
        async with self._uow() as uow:
            await uow.keys.save(ProviderKey(actor.company.id, provider, key, self._clock.now()))
            await uow.commit()
            return await self._view(uow, actor.company.id)

    async def remove_key(self, actor: Actor, provider: ProviderId) -> AiConfigView:
        _require(actor)
        async with self._uow() as uow:
            for stage in await _stages(uow, actor.company.id):
                used = [catalog.model(m) for m in (stage.model_id, stage.fallback_model_id) if m]
                if any(m is not None and m.provider is provider for m in used):
                    raise Conflict(
                        "Este provedor está em uso numa etapa. Troque o modelo dessa etapa antes de remover a chave.",
                        code="provider_in_use",
                    )
            await uow.keys.delete(actor.company.id, provider)
            await uow.commit()
            return await self._view(uow, actor.company.id)

    async def save_stage(
        self, actor: Actor, stage: Stage, model_id: str, fallback_model_id: str | None
    ) -> AiConfigView:
        _require(actor)
        async with self._uow() as uow:
            connected = {k.provider for k in await uow.keys.list(actor.company.id)}
            for chosen in (model_id, fallback_model_id):
                if chosen is None:
                    continue
                info = catalog.model(chosen)
                if info is None or stage not in info.stages:
                    raise InvalidInput("Esse modelo não serve para esta etapa.", code="model_not_allowed")
                if info.provider not in connected:
                    raise InvalidInput(
                        "Conecte a chave do provedor antes de usar este modelo.", code="provider_not_connected"
                    )
            if fallback_model_id == model_id:
                raise InvalidInput("O modelo reserva precisa ser diferente do principal.", code="same_fallback")
            previous = next(s for s in await _stages(uow, actor.company.id) if s.stage is stage)
            await uow.stages.save(StageConfig(actor.company.id, stage, model_id, fallback_model_id))
            await uow.commit()
            view = await self._view(uow, actor.company.id)
        # Vetores de modelos diferentes não se comparam: com outro modelo, os documentos são lidos de novo.
        if stage is Stage.EMBEDDINGS and previous.model_id != model_id and self._embeddings_listener:
            await self._embeddings_listener.embeddings_changed(actor.company.id)
        return view

    async def save_budget(self, actor: Actor, monthly_limit: Decimal | None, on_limit: OnLimit) -> AiConfigView:
        _require(actor)
        if monthly_limit is not None and monthly_limit <= 0:
            raise InvalidInput("Informe um valor em reais maior que zero, ou deixe sem limite.", code="invalid_limit")
        async with self._uow() as uow:
            limit = monthly_limit.quantize(Decimal("0.01")) if monthly_limit is not None else None
            await uow.budgets.save(Budget(actor.company.id, limit, on_limit))
            await uow.commit()
            return await self._view(uow, actor.company.id)

    async def usage(self, actor: Actor, period: UsagePeriod) -> UsageView:
        _require(actor)
        company_id = actor.company.id
        tz = ZoneInfo(actor.company.timezone)
        today = self._clock.now().astimezone(tz).date()
        if period is UsagePeriod.MONTH:
            first = today.replace(day=1)
        else:
            first = today - timedelta(days=6 if period is UsagePeriod.LAST_7_DAYS else 29)
        span = (today - first).days + 1
        prev_first = first - timedelta(days=span)
        month_first = today.replace(day=1)
        start, end = _at(prev_first, tz), _at(today + timedelta(days=1), tz)
        oldest = min(start, _at(month_first, tz))

        async with self._uow() as uow:
            rows = [r for r in await uow.usage.between(company_id, oldest, end) if r.error is None]
            budget = await _budget(uow, company_id)
        current = [r for r in rows if r.created_at >= _at(first, tz)]
        previous = [r for r in rows if start <= r.created_at < _at(first, tz)]
        now_counts = await self._stats.counts(company_id, _at(first, tz), end)
        prev_counts = await self._stats.counts(company_id, start, _at(first, tz))

        total, prev_total = _sum(current), _sum(previous)
        month_rows = [r for r in rows if r.created_at >= _at(month_first, tz)]
        spent = _sum(month_rows)
        last7 = [r for r in month_rows if r.created_at >= _at(max(month_first, today - timedelta(days=6)), tz)]
        days_in_window = min(7, today.day)
        days_in_month = ((month_first + timedelta(days=32)).replace(day=1) - month_first).days
        projected = spent + _sum(last7) / days_in_window * (days_in_month - today.day)

        return UsageView(
            period=period,
            total_cost=total,
            previous_total_cost=prev_total,
            conversations=now_counts.total,
            previous_conversations=prev_counts.total,
            resolved_by_ai=now_counts.resolved_by_ai,
            cost_per_resolved=total / max(now_counts.resolved_by_ai, 1),
            previous_cost_per_resolved=prev_total / max(prev_counts.resolved_by_ai, 1),
            month_spent=spent,
            month_projected=projected,
            month_limit=budget.monthly_limit,
            by_day=_by_day(current, first, span, tz),
            by_stage=_by_stage(current),
            by_model=_by_model(current),
            cache_read_tokens=sum(r.cache_read_tokens for r in current),
            cache_write_tokens=sum(r.cache_write_tokens for r in current),
            cache_savings=sum((r.cache_savings_brl for r in current), Decimal(0)),
        )

    async def _view(self, uow: AiUnitOfWork, company_id: str) -> AiConfigView:
        keys = {k.provider: k for k in await uow.keys.list(company_id)}
        providers = [
            ProviderView(p, ProviderStatus.CONNECTED, keys[p].masked, keys[p].checked_at)
            if p in keys
            else ProviderView(p, ProviderStatus.DISCONNECTED, None, None)
            for p in ProviderId
        ]
        now = self._clock.now()
        recent = [r for r in await uow.usage.between(company_id, now - timedelta(days=30), now) if r.error is None]
        profile = _profile(recent)
        usd_brl = await self._rates.current()
        models = [ModelView(m, _estimate(m, profile, usd_brl), _per_minute(m, usd_brl)) for m in catalog.MODELS]
        stages = await _stages(uow, company_id)
        return AiConfigView(providers, models, stages, await _budget(uow, company_id), _at_cheapest(stages, set(keys)))


def _estimate(model: ModelInfo, profile: dict[Stage, tuple[float, float]], usd_brl: Decimal) -> Decimal:
    stage = Stage.SPECIALISTS if Stage.SPECIALISTS in model.stages else model.stages[0]
    if stage is Stage.AUDIO:
        # Minutos de áudio por conversa, pelo perfil típico (o mesmo da tabela de tokens).
        calls, _, _ = catalog.TYPICAL_CONVERSATION[Stage.AUDIO]
        usd = (model.per_minute_usd() or Decimal(0)) * Decimal(str(calls)) * 1000
        return (usd * usd_brl).quantize(Decimal("0.01"))
    input_tokens, output_tokens = profile[stage]
    usd = model.cost_usd(round(input_tokens * 1000), round(output_tokens * 1000))
    return (usd * usd_brl).quantize(Decimal("0.01"))


def _per_minute(model: ModelInfo, usd_brl: Decimal) -> Decimal | None:
    usd = model.per_minute_usd()
    return None if usd is None else (usd * usd_brl).quantize(Decimal("0.0001"))


def _at_cheapest(stages: Sequence[StageConfig], connected: set[ProviderId]) -> frozenset[Stage]:
    """Etapas em que o rebaixamento por orçamento não teria efeito: o principal já custa o mesmo que o
    mais barato que o rebaixamento escolheria (`catalog.cheapest`, o mesmo do gateway)."""
    out = set()
    for config in stages:
        cheap, chosen = catalog.cheapest(config.stage, connected), catalog.model(config.model_id)
        if (
            cheap is not None
            and chosen is not None
            and catalog.price(chosen, config.stage) <= catalog.price(cheap, config.stage)
        ):
            out.add(config.stage)
    return frozenset(out)


def _require(actor: Actor) -> None:
    if Permission.USAGE_VIEW not in actor.permissions:
        raise Forbidden()


async def record_default_stages(uow_factory: AiUnitOfWorkFactory, company_id: str) -> list[Stage]:
    """Grava, na criação da empresa, o padrão vigente de cada etapa (decisão 0016).

    Depois disso, a escolha só muda quando alguém salvar na tela de IA: mudar `DEFAULT_STAGES` vale
    só para as empresas criadas depois. Etapa já salva fica como está. Devolve as etapas gravadas.
    Quem cria empresa (hoje, só o seed) chama isto logo depois de criar.
    """
    async with uow_factory() as uow:
        saved = {s.stage for s in await uow.stages.list(company_id)}
        missing = [stage for stage in Stage if stage not in saved]
        for stage in missing:
            await uow.stages.save(catalog.default_stage(company_id, stage))
        await uow.commit()
    return missing


async def _stages(uow: AiUnitOfWork, company_id: str) -> list[StageConfig]:
    saved = {s.stage: s for s in await uow.stages.list(company_id)}
    return [saved.get(stage) or catalog.default_stage(company_id, stage) for stage in Stage]


async def _budget(uow: AiUnitOfWork, company_id: str) -> Budget:
    return await uow.budgets.get(company_id) or Budget(company_id, None, OnLimit.ALERT)


def _at(day: date, tz: ZoneInfo) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=tz)


def _sum(rows: Sequence[LlmUsage]) -> Decimal:
    return sum((r.cost_brl for r in rows), Decimal(0))


def _profile(rows: Sequence[LlmUsage]) -> dict[Stage, tuple[float, float]]:
    """Tokens de entrada e saída por conversa em cada etapa: a média da empresa ou o perfil típico."""
    conversations = {r.conversation_id for r in rows if r.conversation_id}
    profile = {s: (calls * inp, calls * out) for s, (calls, inp, out) in catalog.TYPICAL_CONVERSATION.items()}
    if len(conversations) < MIN_CONVERSATIONS_FOR_AVERAGE:
        return profile
    for stage in Stage:
        of_stage = [r for r in rows if r.stage is stage and r.conversation_id]
        if of_stage:
            n = len(conversations)
            profile[stage] = (sum(r.input_tokens for r in of_stage) / n, sum(r.output_tokens for r in of_stage) / n)
    return profile


def _by_day(
    rows: Sequence[LlmUsage], first: date, span: int, tz: ZoneInfo
) -> list[tuple[date, dict[ProviderId, Decimal]]]:
    days = {first + timedelta(days=i): dict.fromkeys(ProviderId, Decimal(0)) for i in range(span)}
    for r in rows:
        day = r.created_at.astimezone(tz).date()
        if day in days:
            days[day][r.provider] += r.cost_brl
    return list(days.items())


def _by_stage(rows: Sequence[LlmUsage]) -> list[StageUsage]:
    result = []
    for stage in Stage:
        of_stage = [r for r in rows if r.stage is stage]
        tokens = sum(r.input_tokens + r.output_tokens for r in of_stage)
        seconds = sum(r.audio_seconds for r in of_stage)
        result.append(StageUsage(stage, len(of_stage), tokens, _sum(of_stage), seconds))
    return result


def _by_model(rows: Sequence[LlmUsage]) -> list[ModelUsage]:
    groups: dict[str, list[LlmUsage]] = defaultdict(list)
    for r in rows:
        groups[r.model_id].append(r)
    result = []
    for model_id, of_model in groups.items():
        info = catalog.model(model_id)
        result.append(
            ModelUsage(
                model_id=model_id,
                provider=of_model[0].provider,
                name=info.name if info else model_id,
                calls=len(of_model),
                input_tokens=sum(r.input_tokens for r in of_model),
                output_tokens=sum(r.output_tokens for r in of_model),
                cost=_sum(of_model),
                fallback_calls=sum(1 for r in of_model if r.is_fallback),
            )
        )
    return sorted(result, key=lambda m: m.cost, reverse=True)
