"""Catálogo de modelos e tabela de preços, versionada pela data em que os preços foram conferidos.

Preços em dólar por milhão de tokens, tarifa padrão (sem lote) e a faixa de contexto mais curta.
Fontes: páginas de preço da Anthropic, da OpenAI e do Google em 2026-12-01.
**Confira de novo antes de produção**: preço de provedor muda sem aviso. Ao mudar um valor, mude
também `PRICE_VERSION`. Cada linha de `llm_usage` guarda a versão usada no cálculo.
"""

from __future__ import annotations

from decimal import Decimal

from assessoria.shared.domain.llm import Stage

from .models import ModelInfo, ProviderId, StageConfig, Tier

PRICE_VERSION = "2026-12-01"

_CHAT = (Stage.ROUTER, Stage.SPECIALISTS, Stage.OCR)
_EMBED = (Stage.EMBEDDINGS,)


def _m(
    model_id: str, provider: ProviderId, name: str, stages: tuple[Stage, ...], tier: Tier, inp: str, out: str
) -> ModelInfo:
    return ModelInfo(model_id, provider, name, stages, tier, Decimal(inp), Decimal(out))


MODELS: tuple[ModelInfo, ...] = (
    _m("claude-haiku-5-5", ProviderId.ANTHROPIC, "Claude Haiku 5.5", _CHAT, Tier.FAST, "0.10", "0.50"),
    _m("claude-sonnet-5-5", ProviderId.ANTHROPIC, "Claude Sonnet 5.5", _CHAT, Tier.BALANCED, "2.00", "10.00"),
    _m("claude-opus-5-5", ProviderId.ANTHROPIC, "Claude Opus 5.5", _CHAT, Tier.BEST, "4.00", "20.00"),
    _m("gpt-5.4-mini", ProviderId.OPENAI, "GPT-5.4 mini", _CHAT, Tier.FAST, "0.75", "4.50"),
    _m("gpt-6.2-sol", ProviderId.OPENAI, "GPT-6.2 Sol", _CHAT, Tier.BALANCED, "2.00", "10.00"),
    _m("gpt-6.2-astra", ProviderId.OPENAI, "GPT-6.2 Astra", _CHAT, Tier.BEST, "8.00", "40.00"),
    _m("text-embedding-3-small", ProviderId.OPENAI, "text-embedding-3-small", _EMBED, Tier.FAST, "0.02", "0"),
    _m("gemini-3.5-flash-lite", ProviderId.GEMINI, "Gemini 3.5 Flash-Lite", _CHAT, Tier.FAST, "0.30", "2.50"),
    _m("gemini-3.8-flash", ProviderId.GEMINI, "Gemini 3.8 Flash", _CHAT, Tier.BALANCED, "0.75", "3.75"),
    _m("gemini-3.1-pro-preview", ProviderId.GEMINI, "Gemini 3.1 Pro", _CHAT, Tier.BEST, "2.00", "12.00"),
    _m("gemini-embedding-2", ProviderId.GEMINI, "Gemini Embedding 2", _EMBED, Tier.BALANCED, "0.20", "0"),
)

_BY_ID = {m.id: m for m in MODELS}

#: Onde cada provedor processa quando a resposta não informa a região (nenhum roda no Brasil).
DEFAULT_REGION: dict[ProviderId, str] = {
    ProviderId.OPENAI: "us",
    ProviderId.GEMINI: "global",
    ProviderId.ANTHROPIC: "global",
}

#: Etapas de uma empresa que ainda não escolheu os modelos.
DEFAULT_STAGES: dict[Stage, tuple[str, str | None]] = {
    Stage.ROUTER: ("claude-opus-5-5", "gpt-6.2-sol"),
    Stage.SPECIALISTS: ("claude-opus-5-5", "gpt-6.2-sol"),
    Stage.EMBEDDINGS: ("text-embedding-3-small", None),
    Stage.OCR: ("claude-opus-5-5", None),
}

#: Tokens médios por conversa em cada etapa, para estimar o custo antes de haver uso de verdade:
#: (chamadas, tokens de entrada por chamada, tokens de saída por chamada).
TYPICAL_CONVERSATION: dict[Stage, tuple[float, int, int]] = {
    Stage.ROUTER: (6.0, 900, 60),
    Stage.SPECIALISTS: (4.0, 1500, 250),
    Stage.EMBEDDINGS: (0.3, 800, 0),
    Stage.OCR: (0.05, 2000, 600),
}


def model(model_id: str) -> ModelInfo | None:
    return _BY_ID.get(model_id)


def default_stage(company_id: str, stage: Stage) -> StageConfig:
    main, fallback = DEFAULT_STAGES[stage]
    return StageConfig(company_id, stage, main, fallback)


def cheapest(stage: Stage, providers: set[ProviderId]) -> ModelInfo | None:
    """O modelo mais barato da etapa entre os provedores com chave (rebaixamento por orçamento)."""
    options = [m for m in MODELS if stage in m.stages and m.provider in providers]
    return min(options, key=lambda m: m.input_usd + m.output_usd, default=None)
