"""Domínio de IA: provedores, modelo por etapa, orçamento e o registro de cada chamada.

O custo é sempre calculado aqui, no backend, pela tabela de preços versionada (`catalog.py`) e
convertido para reais. O front só lê agregados.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from assessoria.shared.domain.llm import Stage


class ProviderId(StrEnum):
    OPENAI = "openai"
    GEMINI = "gemini"
    ANTHROPIC = "anthropic"


class ProviderStatus(StrEnum):
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    ERROR = "error"


class Tier(StrEnum):
    FAST = "fast"
    BALANCED = "balanced"
    BEST = "best"


class OnLimit(StrEnum):
    #: Só avisa na tela.
    ALERT = "alert"
    #: Troca para o modelo mais barato da etapa até o mês virar.
    DOWNGRADE = "downgrade"


#: Como cada chave começa. Serve para avisar cedo que a chave colada é de outro provedor.
KEY_PREFIX: dict[ProviderId, str] = {
    ProviderId.OPENAI: "sk-",
    ProviderId.GEMINI: "AIza",
    ProviderId.ANTHROPIC: "sk-ant-",
}
PROVIDER_NAMES: dict[ProviderId, str] = {
    ProviderId.OPENAI: "OpenAI",
    ProviderId.GEMINI: "Gemini",
    ProviderId.ANTHROPIC: "Claude",
}
MIN_KEY_LENGTH = 20


@dataclass(frozen=True, slots=True)
class ModelInfo:
    id: str
    provider: ProviderId
    name: str
    stages: tuple[Stage, ...]
    tier: Tier
    #: Dólares por milhão de tokens.
    input_usd: Decimal
    output_usd: Decimal
    #: Entrada lida do cache e gravada nele. Sem preço próprio, custa como entrada comum.
    cache_read_usd: Decimal | None = None
    cache_write_usd: Decimal | None = None

    def cost_usd(self, input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0) -> Decimal:
        """`input_tokens` é tudo o que entrou; a parte lida do cache e a gravada nele têm preço próprio."""
        plain = max(input_tokens - cache_read - cache_write, 0)
        read_usd = self.input_usd if self.cache_read_usd is None else self.cache_read_usd
        write_usd = self.input_usd if self.cache_write_usd is None else self.cache_write_usd
        total = self.input_usd * plain + read_usd * cache_read + write_usd * cache_write
        return (total + self.output_usd * output_tokens) / Decimal(1_000_000)


@dataclass(frozen=True, slots=True)
class ProviderKey:
    """Chave de um provedor. Em claro só aqui dentro; no banco fica cifrada e na tela, mascarada."""

    company_id: str
    provider: ProviderId
    key: str
    checked_at: datetime

    @property
    def masked(self) -> str:
        return f"{KEY_PREFIX[self.provider]}••••{self.key[-4:]}"


@dataclass(frozen=True, slots=True)
class StageConfig:
    company_id: str
    stage: Stage
    model_id: str
    fallback_model_id: str | None


@dataclass(frozen=True, slots=True)
class Budget:
    company_id: str
    #: Limite do mês em reais. None: sem limite.
    monthly_limit: Decimal | None
    on_limit: OnLimit


@dataclass(frozen=True, slots=True)
class ExchangeRate:
    """Cotação do dólar em reais de um dia útil (PTAX de venda do Banco Central)."""

    day: date
    usd_brl: Decimal
    source: str


@dataclass(frozen=True, slots=True)
class LlmUsage:
    """Uma chamada de modelo. Nunca guarda o texto enviado nem o recebido (LGPD, regras 2 e 9)."""

    id: str
    company_id: str
    stage: Stage
    provider: ProviderId
    model_id: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    is_fallback: bool
    cost_brl: Decimal
    price_version: str
    usd_brl: Decimal
    created_at: datetime
    conversation_id: str | None = None
    run_id: str | None = None
    agent_id: str | None = None
    region: str | None = None
    #: Código curto do erro (timeout, rate_limited, provider_error…), quando a chamada falhou.
    error: str | None = None
    #: Parte de `input_tokens` lida do cache e gravada nele.
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    #: Quanto o cache economizou nesta chamada, em reais (negativo quando gravar custou mais que ler).
    cache_savings_brl: Decimal = Decimal(0)
