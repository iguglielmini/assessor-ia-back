"""Portas do módulo de IA."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from types import TracebackType
from typing import Protocol, Self

from assessoria.shared.domain.llm import AudioClip, LlmRequest, LlmResult

from ..domain.models import Budget, ExchangeRate, LlmUsage, ProviderId, ProviderKey, StageConfig


class ProviderFailure(Exception):
    """A chamada ao provedor não deu certo. `kind` é o código curto gravado no `llm_usage`."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        super().__init__(kind)


@dataclass(frozen=True, slots=True)
class EmbedResult:
    vectors: tuple[tuple[float, ...], ...]
    input_tokens: int


@dataclass(frozen=True, slots=True)
class TranscriptionResult:
    """O texto falado e o que a chamada consumiu. `audio_tokens` é a parte de `input_tokens` que era áudio;
    `seconds`, a duração que o provedor cobrou (quem cobra por minuto informa)."""

    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    audio_tokens: int = 0
    seconds: float | None = None
    region: str | None = None


class KeyRejected(Exception):
    """O provedor recusou a chave (revogada, digitada errado ou sem permissão)."""


class LLMProvider(Protocol):
    """Um provedor de modelos (OpenAI, Gemini, Anthropic). O adaptador usa o SDK oficial."""

    async def generate(self, key: str, model_id: str, request: LlmRequest, time_limit: float) -> LlmResult:
        """Levanta `ProviderFailure` em erro, tempo esgotado ou recusa do modelo."""
        ...

    async def embed(self, key: str, model_id: str, texts: Sequence[str], time_limit: float) -> EmbedResult:
        """Vetores de 1536 dimensões, um por texto. Levanta `ProviderFailure` em erro."""
        ...

    async def transcribe(self, key: str, model_id: str, clip: AudioClip, time_limit: float) -> TranscriptionResult:
        """Texto falado no áudio, em português. Levanta `ProviderFailure` em erro, tempo esgotado ou se o
        provedor não transcreve (Anthropic)."""
        ...

    async def check_key(self, key: str) -> None:
        """Uma chamada barata (listar modelos). Levanta `KeyRejected` se a chave não vale."""
        ...


class ProviderKeyRepository(Protocol):
    async def list(self, company_id: str) -> Sequence[ProviderKey]: ...
    async def save(self, key: ProviderKey) -> None: ...
    async def delete(self, company_id: str, provider: ProviderId) -> None: ...


class StageRepository(Protocol):
    async def list(self, company_id: str) -> Sequence[StageConfig]: ...
    async def save(self, config: StageConfig) -> None: ...


class BudgetRepository(Protocol):
    async def get(self, company_id: str) -> Budget | None: ...
    async def save(self, budget: Budget) -> None: ...


class UsageRepository(Protocol):
    async def add(self, usage: LlmUsage) -> None: ...
    async def between(self, company_id: str, start: datetime, end: datetime) -> Sequence[LlmUsage]:
        """Chamadas com `start <= created_at < end`."""
        ...

    async def spent_since(self, company_id: str, start: datetime) -> Decimal: ...


class ExchangeRateRepository(Protocol):
    async def latest(self, on_or_before: date) -> ExchangeRate | None:
        """A cotação mais recente até o dia informado (fim de semana usa a do último dia útil)."""
        ...

    async def save(self, rate: ExchangeRate) -> None: ...


class RateUnavailable(Exception):
    """A fonte da cotação não respondeu ou respondeu algo que não dá para ler."""


class RateSource(Protocol):
    """De onde vem a cotação do dia (o Banco Central)."""

    async def fetch(self, until: date) -> ExchangeRate | None:
        """A cotação mais recente publicada até o dia. None se não houver nenhuma na janela pesquisada."""
        ...


class UsdBrl(Protocol):
    """A cotação que vale agora, para converter custo em dólar para reais."""

    async def current(self) -> Decimal: ...


class AiUnitOfWork(Protocol):
    @property
    def keys(self) -> ProviderKeyRepository: ...
    @property
    def rates(self) -> ExchangeRateRepository: ...
    @property
    def stages(self) -> StageRepository: ...
    @property
    def budgets(self) -> BudgetRepository: ...
    @property
    def usage(self) -> UsageRepository: ...

    async def __aenter__(self) -> Self: ...
    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None: ...
    async def commit(self) -> None: ...


class AiUnitOfWorkFactory(Protocol):
    def __call__(self) -> AiUnitOfWork: ...


@dataclass(frozen=True, slots=True)
class ConversationCounts:
    total: int
    #: Sem nenhum transbordo: a IA resolveu sozinha.
    resolved_by_ai: int


class EmbeddingsListener(Protocol):
    """Avisado quando o modelo de embeddings muda: os documentos precisam ser lidos de novo."""

    async def embeddings_changed(self, company_id: str) -> None: ...


class ConversationStats(Protocol):
    """Quantas conversas começaram no período. Implementado sobre o módulo de conversas."""

    async def counts(self, company_id: str, start: datetime, end: datetime) -> ConversationCounts: ...
