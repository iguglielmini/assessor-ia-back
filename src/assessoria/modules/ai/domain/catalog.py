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

PRICE_VERSION = "2026-12-05"

_CHAT = (Stage.ROUTER, Stage.SPECIALISTS, Stage.OCR)
_EMBED = (Stage.EMBEDDINGS,)
_AUDIO = (Stage.AUDIO,)


def _m(
    model_id: str,
    provider: ProviderId,
    name: str,
    stages: tuple[Stage, ...],
    tier: Tier,
    inp: str,
    out: str,
    read: str | None = None,
    write: str | None = None,
    audio: str | None = None,
    audio_per_minute: int = 0,
    minute: str | None = None,
) -> ModelInfo:
    return ModelInfo(
        model_id,
        provider,
        name,
        stages,
        tier,
        Decimal(inp),
        Decimal(out),
        None if read is None else Decimal(read),
        None if write is None else Decimal(write),
        None if minute is None else Decimal(minute),
        None if audio is None else Decimal(audio),
        audio_per_minute,
    )


#: Preços conferidos em 2026-12-05 nas páginas dos provedores (US$ por milhão de tokens): entrada, saída,
#: entrada lida do cache e entrada gravada no cache.
#: - Anthropic: ler do cache custa 0,1x a entrada; gravar (cache de 5 minutos), 1,25x.
#: - OpenAI: ler do cache custa 0,1x; gravar só é cobrado à parte nos gpt-6.x (1,25x, cache de 30 min).
#: - Gemini: cache implícito; ler custa 0,1x e gravar não tem cobrança à parte (nem armazenamento).
#: Áudio (etapa Áudio, decisão 0018), conferido em 2026-12-05:
#: - OpenAI: gpt-transcribe, US$ 0,0045 por minuto de áudio (cobrado pela duração). Os gpt-4o-*-transcribe
#:   ficam de fora: o SDK os marca como descontinuados, com desligamento em 2027-02-26.
#: - Gemini: áudio de entrada a US$ 0,50 por milhão no Flash-Lite, 25 tokens por segundo (1.500 por minuto).
#: A Anthropic não transcreve áudio.
MODELS: tuple[ModelInfo, ...] = (
    _m("claude-haiku-5-5", ProviderId.ANTHROPIC, "Claude Haiku 5.5", _CHAT, Tier.FAST, "0.10", "0.50", "0.01", "0.125"),
    _m(
        "claude-sonnet-5-5",
        ProviderId.ANTHROPIC,
        "Claude Sonnet 5.5",
        _CHAT,
        Tier.BALANCED,
        "2.00",
        "10.00",
        "0.20",
        "2.50",
    ),
    _m("claude-opus-5-5", ProviderId.ANTHROPIC, "Claude Opus 5.5", _CHAT, Tier.BEST, "4.00", "20.00", "0.40", "5.00"),
    _m("gpt-5.4-mini", ProviderId.OPENAI, "GPT-5.4 mini", _CHAT, Tier.FAST, "0.75", "4.50", "0.075"),
    _m("gpt-6.2-sol", ProviderId.OPENAI, "GPT-6.2 Sol", _CHAT, Tier.BALANCED, "2.00", "10.00", "0.10", "2.50"),
    _m("gpt-6.2-astra", ProviderId.OPENAI, "GPT-6.2 Astra", _CHAT, Tier.BEST, "8.00", "40.00", "0.40", "10.00"),
    _m("text-embedding-3-small", ProviderId.OPENAI, "text-embedding-3-small", _EMBED, Tier.FAST, "0.02", "0"),
    _m("gpt-transcribe", ProviderId.OPENAI, "GPT Transcribe", _AUDIO, Tier.BEST, "0", "0", minute="0.0045"),
    _m(
        "gemini-3.5-flash-lite",
        ProviderId.GEMINI,
        "Gemini 3.5 Flash-Lite",
        (*_CHAT, Stage.AUDIO),
        Tier.FAST,
        "0.30",
        "2.50",
        "0.03",
        audio="0.50",
        audio_per_minute=1500,
    ),
    _m("gemini-3.8-flash", ProviderId.GEMINI, "Gemini 3.8 Flash", _CHAT, Tier.BALANCED, "0.75", "3.75", "0.075"),
    _m("gemini-3.1-pro-preview", ProviderId.GEMINI, "Gemini 3.1 Pro", _CHAT, Tier.BEST, "2.00", "12.00", "0.20"),
    _m("gemini-embedding-2", ProviderId.GEMINI, "Gemini Embedding 2", _EMBED, Tier.BALANCED, "0.20", "0"),
)

_BY_ID = {m.id: m for m in MODELS}

#: Onde cada provedor processa quando a resposta não informa a região (nenhum roda no Brasil).
DEFAULT_REGION: dict[ProviderId, str] = {
    ProviderId.OPENAI: "us",
    ProviderId.GEMINI: "global",
    ProviderId.ANTHROPIC: "global",
}

#: Etapas de uma empresa que ainda não escolheu os modelos (decisão 0016). A escolha na tela de IA
#: sempre vence: isto vale só para a etapa que a empresa nunca salvou. Recepção e Assistentes começam
#: no modelo rápido e econômico, com reserva de outro provedor. A revisão e a junta usam o modelo dos
#: Assistentes (são chamadas da mesma etapa).
DEFAULT_STAGES: dict[Stage, tuple[str, str | None]] = {
    Stage.ROUTER: ("claude-haiku-5-5", "gpt-5.4-mini"),
    Stage.SPECIALISTS: ("claude-haiku-5-5", "gpt-5.4-mini"),
    Stage.EMBEDDINGS: ("text-embedding-3-small", None),
    Stage.OCR: ("claude-opus-5-5", None),
    Stage.AUDIO: ("gpt-transcribe", "gemini-3.5-flash-lite"),
}

#: Tokens médios por conversa em cada etapa, para estimar o custo antes de haver uso de verdade:
#: (chamadas, tokens de entrada por chamada, tokens de saída por chamada).
TYPICAL_CONVERSATION: dict[Stage, tuple[float, int, int]] = {
    Stage.ROUTER: (6.0, 900, 60),
    Stage.SPECIALISTS: (4.0, 1500, 250),
    Stage.EMBEDDINGS: (0.3, 800, 0),
    Stage.OCR: (0.05, 2000, 600),
    #: Um áudio de ~1 minuto a cada cinco conversas (tokens de áudio na entrada, como no Gemini).
    Stage.AUDIO: (0.2, 1500, 200),
}


def model(model_id: str) -> ModelInfo | None:
    return _BY_ID.get(model_id)


def default_stage(company_id: str, stage: Stage) -> StageConfig:
    main, fallback = DEFAULT_STAGES[stage]
    return StageConfig(company_id, stage, main, fallback)


def price(info: ModelInfo, stage: Stage) -> Decimal:
    """O preço que compara modelos da mesma etapa: por minuto na etapa Áudio, entrada + saída nas outras."""
    if stage is Stage.AUDIO:
        return info.per_minute_usd() or Decimal(0)
    return info.input_usd + info.output_usd


def cheapest(stage: Stage, providers: set[ProviderId]) -> ModelInfo | None:
    """O modelo mais barato da etapa entre os provedores com chave (rebaixamento por orçamento)."""
    options = [m for m in MODELS if stage in m.stages and m.provider in providers]
    return min(options, key=lambda m: price(m, stage), default=None)
