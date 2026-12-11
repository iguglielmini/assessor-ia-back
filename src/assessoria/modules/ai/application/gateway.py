"""Toda chamada de modelo passa por aqui (CLAUDE.md, LGPD, regras 2 e 9).

1. Lê o modelo principal e o reserva da etapa, as chaves e o orçamento da empresa.
2. Com o orçamento estourado e `on_limit = downgrade`, usa o modelo mais barato da etapa.
3. Tenta o principal; se ele falha, demora demais ou não tem chave, tenta o reserva.
4. Cada tentativa vira uma linha em `llm_usage` (empresa, conversa, etapa, provedor, região,
   modelo, tokens, latência, custo em reais), **sem o texto**.
5. E o mesmo, também sem texto, vai para a telemetria (Langfuse, decisão 0015), que monta a linha
   do tempo de cada atendimento.

Pedido que marca cache (`cache_system`, `cache_messages`) ganha a `cache_key` da sua etapa: o mesmo
valor para todos os pedidos que começam igual (mesma empresa, etapa e assistente), para o provedor
mandar para a mesma máquina que já tem o começo em cache.
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal

from assessoria.shared.domain.ids import new_id
from assessoria.shared.domain.llm import (
    AudioClip,
    CallContext,
    Embeddings,
    LlmRequest,
    LlmResult,
    ModelUnavailable,
    Transcript,
)
from assessoria.shared.domain.ports import Clock
from assessoria.shared.domain.telemetry import CallOutcome, CallStart, NoTelemetry, Telemetry

from ..domain import catalog
from ..domain.models import LlmUsage, ModelInfo, OnLimit, ProviderId, ProviderKey
from .ports import AiUnitOfWorkFactory, LLMProvider, ProviderFailure, UsdBrl

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _Tokens:
    input_tokens: int
    output_tokens: int
    region: str | None
    cache_read: int = 0
    cache_write: int = 0
    audio_tokens: int = 0
    audio_seconds: int = 0


@dataclass(frozen=True, slots=True)
class _Attempt:
    model: ModelInfo
    is_fallback: bool


def cache_key(ctx: CallContext) -> str:
    """Chave de cache do começo do pedido: hash de empresa, etapa e assistente (sem expor nenhum id)."""
    group = f"{ctx.company_id}:{ctx.stage.value}:{ctx.agent_id or '-'}"
    return hashlib.sha256(group.encode()).hexdigest()[:32]


def month_start(now: datetime) -> datetime:
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


class ModelGateway:
    def __init__(
        self,
        uow: AiUnitOfWorkFactory,
        providers: Mapping[ProviderId, LLMProvider],
        clock: Clock,
        rates: UsdBrl,
        timeout_seconds: float,
        telemetry: Telemetry | None = None,
    ) -> None:
        self._uow = uow
        self._telemetry: Telemetry = telemetry or NoTelemetry()
        self._providers = providers
        self._clock = clock
        self._rates = rates
        self._timeout = timeout_seconds

    async def generate(self, ctx: CallContext, request: LlmRequest) -> LlmResult:
        if request.prompt and not ctx.prompt:
            ctx = replace(ctx, prompt=request.prompt)
        if (request.cache_system or request.cache_messages) and not request.cache_key:
            request = replace(request, cache_key=cache_key(ctx))

        async def call(provider: LLMProvider, key: str, model: ModelInfo) -> tuple[LlmResult, _Tokens]:
            result = await provider.generate(key, model.id, request, self._timeout)
            tokens = _Tokens(
                result.input_tokens,
                result.output_tokens,
                result.region,
                result.cache_read_tokens,
                result.cache_write_tokens,
            )
            return result, tokens

        result, _ = await self._run(ctx, call)
        return result

    async def embed(self, ctx: CallContext, texts: Sequence[str]) -> Embeddings:
        async def call(provider: LLMProvider, key: str, model: ModelInfo) -> tuple[Embeddings, _Tokens]:
            result = await provider.embed(key, model.id, texts, self._timeout)
            return Embeddings(result.vectors, model.id), _Tokens(result.input_tokens, 0, None)

        embeddings, _ = await self._run(ctx, call)
        return embeddings

    async def transcribe(self, ctx: CallContext, clip: AudioClip) -> Transcript:
        """Transcreve o áudio (etapa Áudio, decisão 0018). O texto volta só para quem pediu: o `llm_usage`
        e a telemetria recebem a duração, os tokens e o custo."""

        async def call(provider: LLMProvider, key: str, model: ModelInfo) -> tuple[Transcript, _Tokens]:
            result = await provider.transcribe(key, model.id, clip, self._timeout)
            seconds = round(result.seconds) if result.seconds is not None else clip.seconds
            tokens = _Tokens(
                result.input_tokens,
                result.output_tokens,
                result.region,
                audio_tokens=result.audio_tokens,
                audio_seconds=seconds or 0,
            )
            return Transcript(result.text.strip(), seconds), tokens

        transcript, _ = await self._run(ctx, call)
        return transcript

    async def _run[T](
        self, ctx: CallContext, call: Callable[[LLMProvider, str, ModelInfo], Awaitable[tuple[T, _Tokens]]]
    ) -> tuple[T, ModelInfo]:
        attempts, keys = await self._plan(ctx)
        for attempt in attempts:
            model = attempt.model
            span = self._telemetry.start_call(CallStart(ctx, model.provider.value, model.id, attempt.is_fallback))
            key = keys.get(model.provider)
            if key is None:
                span.end(await self._record(ctx, attempt, None, 0, "provider_not_connected"))
                continue
            started = time.perf_counter()
            try:
                result, tokens = await call(self._providers[model.provider], key.key, model)
            except ProviderFailure as failure:
                # Só o código do erro: nada do texto enviado entra no log.
                log.warning("modelo %s falhou (%s) na etapa %s", model.id, failure.kind, ctx.stage.value)
                span.end(await self._record(ctx, attempt, None, _ms(started), failure.kind))
                continue
            span.end(await self._record(ctx, attempt, tokens, _ms(started), None))
            return result, model
        raise ModelUnavailable(ctx.stage.value)

    async def _plan(self, ctx: CallContext) -> tuple[list[_Attempt], dict[ProviderId, ProviderKey]]:
        async with self._uow() as uow:
            keys = {k.provider: k for k in await uow.keys.list(ctx.company_id)}
            stages = {s.stage: s for s in await uow.stages.list(ctx.company_id)}
            budget = await uow.budgets.get(ctx.company_id)
            over_budget = False
            if budget is not None and budget.monthly_limit is not None and budget.on_limit is OnLimit.DOWNGRADE:
                spent = await uow.usage.spent_since(ctx.company_id, month_start(self._clock.now()))
                over_budget = spent >= budget.monthly_limit
        config = stages.get(ctx.stage) or catalog.default_stage(ctx.company_id, ctx.stage)
        if over_budget:
            cheap = catalog.cheapest(ctx.stage, set(keys))
            if cheap is not None:
                return [_Attempt(cheap, False)], keys
        attempts = []
        for model_id, is_fallback in ((config.model_id, False), (config.fallback_model_id, True)):
            info = catalog.model(model_id) if model_id else None
            if info is not None:
                attempts.append(_Attempt(info, is_fallback))
        return attempts, keys

    async def _record(
        self, ctx: CallContext, attempt: _Attempt, result: _Tokens | None, latency_ms: int, error: str | None
    ) -> CallOutcome:
        model = attempt.model
        input_tokens = result.input_tokens if result else 0
        output_tokens = result.output_tokens if result else 0
        cache_read = result.cache_read if result else 0
        cache_write = result.cache_write if result else 0
        audio_tokens = result.audio_tokens if result else 0
        usd_brl = await self._rates.current()
        seconds = result.audio_seconds if result else 0
        cost_usd = model.cost_usd(input_tokens, output_tokens, cache_read, cache_write, audio_tokens, seconds)
        cost = (cost_usd * usd_brl).quantize(Decimal("0.000001"))
        # Economia do cache: o que a mesma chamada custaria sem cache menos o que custou.
        savings_usd = model.cost_usd(input_tokens, output_tokens, 0, 0, audio_tokens, seconds) - cost_usd
        savings = (savings_usd * usd_brl).quantize(Decimal("0.000001"))
        usage = LlmUsage(
            id=new_id("lu"),
            company_id=ctx.company_id,
            stage=ctx.stage,
            provider=model.provider,
            model_id=model.id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=latency_ms,
            is_fallback=attempt.is_fallback,
            cost_brl=cost,
            price_version=catalog.PRICE_VERSION,
            usd_brl=usd_brl,
            created_at=self._clock.now(),
            conversation_id=ctx.conversation_id,
            run_id=ctx.run_id,
            agent_id=ctx.agent_id,
            region=(result.region if result else None) or catalog.DEFAULT_REGION[model.provider],
            error=error,
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
            cache_savings_brl=savings,
            audio_seconds=seconds,
            prompt=ctx.prompt or None,
        )
        async with self._uow() as uow:
            await uow.usage.add(usage)
            await uow.commit()
        return CallOutcome(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
            cost_usd=cost_usd,
            cost_brl=cost,
            usd_brl=usd_brl,
            region=usage.region,
            latency_ms=latency_ms,
            error=error,
        )


def _ms(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)
