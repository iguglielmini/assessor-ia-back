"""O que o Painel lê. Só leitura: os números saem do que os outros módulos já gravam."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True, slots=True)
class ConversationFact:
    id: str
    channel: str
    created_at: datetime
    handed_off: bool


@dataclass(frozen=True, slots=True)
class OpenConversation:
    mode: str
    #: Desde quando está na fila (o transbordo mais recente), para a maior espera.
    waiting_since: datetime | None


@dataclass(frozen=True, slots=True)
class HandoffFact:
    conversation_id: str
    reason: str
    origin: str
    at: datetime
    taken_at: datetime | None


@dataclass(frozen=True, slots=True)
class RunFact:
    conversation_id: str | None
    created_at: datetime
    latency_ms: int
    answered: bool
    failed: bool
    #: Especialistas escolhidos pelo roteador nesta execução.
    agents: tuple[str, ...]
    cited_documents: tuple[str, ...]
    #: Resultado (`answered`, `asked`, `handoff`, `greeted`) e motivo do transbordo, quando houve.
    outcome: str = ""
    handoff: str | None = None
    #: Nome de cada especialista escolhido, como estava na hora (o assistente pode ter saído depois).
    agent_names: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PublishedAgent:
    id: str
    name: str


@dataclass(frozen=True, slots=True)
class VersionFact:
    """Números dos atendimentos de verdade de uma versão publicada (sem o simulador)."""

    version: int
    runs: int
    #: Passou para a equipe.
    handoffs: int
    failures: int
    p50_latency_ms: int
    p95_latency_ms: int
    cost_brl: Decimal
    #: Motivo do transbordo → quantas vezes.
    handoff_reasons: dict[str, int]


#: Motivos de transbordo da proteção contra prompt injection (`HandoffKind.INJECTION` e `LEAK`).
BLOCKED_HANDOFFS = ("injection", "leak")


@dataclass(frozen=True, slots=True)
class RecentActivity:
    """Atendimentos de verdade e chamadas ao modelo de uma janela curta, para os avisos."""

    runs: int
    failures: int
    p95_latency_ms: int
    calls: int
    fallback_calls: int


@dataclass(frozen=True, slots=True)
class BudgetFact:
    #: None: a empresa não definiu limite.
    monthly_limit: Decimal | None
    on_limit: str
    #: Gasto no mês até agora e nos últimos dias (para a previsão), como a tela de IA calcula.
    month_spent: Decimal
    recent_spent: Decimal


@dataclass(frozen=True, slots=True)
class DocumentRef:
    title: str
    base_name: str
    base_id: str = ""


# ---------- raio-x de um atendimento (decisão 0023) ----------


@dataclass(frozen=True, slots=True)
class IntentFact:
    agent_id: str
    agent_name: str
    confidence: float
    selected: bool


@dataclass(frozen=True, slots=True)
class CallFact:
    """Uma chamada ao modelo dentro do atendimento. Só números e códigos, nunca texto."""

    stage: str
    #: Molde de prompt (`nome@versão`, decisão 0022). None nas chamadas antigas e nos vetores.
    prompt: str | None
    agent_id: str | None
    provider: str
    model_id: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    cost_brl: Decimal
    is_fallback: bool
    error: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class RunDetail:
    id: str
    created_at: datetime
    version: int | None
    outcome: str
    handoff: str | None
    intents: tuple[IntentFact, ...]
    steps: int
    latency_ms: int
    error: str | None
    cited_documents: tuple[str, ...]
    calls: tuple[CallFact, ...]


@dataclass(frozen=True, slots=True)
class Question:
    """A mensagem do cliente que o bot não soube responder (já redigida, sem dado pessoal)."""

    text: str
    at: datetime


class ReportsReader(Protocol):
    async def conversations(self, company_id: str, start: datetime, end: datetime) -> Sequence[ConversationFact]:
        """Conversas que começaram no período."""
        ...

    async def open_conversations(self, company_id: str) -> Sequence[OpenConversation]: ...
    async def handoffs(self, company_id: str, start: datetime, end: datetime) -> Sequence[HandoffFact]: ...
    async def runs(self, company_id: str, start: datetime, end: datetime) -> Sequence[RunFact]:
        """Execuções do atendimento (sem as do simulador)."""
        ...

    async def tokens_by_agent(self, company_id: str, start: datetime, end: datetime) -> dict[str, int]: ...
    async def published_agents(self, company_id: str) -> tuple[int, Sequence[PublishedAgent]]:
        """Versão no ar e os especialistas ativos dela."""
        ...

    async def documents(self, ids: Sequence[str]) -> dict[str, DocumentRef]: ...
    async def cost_by_agent(self, company_id: str, start: datetime, end: datetime) -> dict[str | None, Decimal]:
        """Custo em reais das chamadas dos atendimentos de verdade (sem o simulador), por assistente.
        A chave None junta o que não é de um assistente: Recepção, busca, junta e revisão."""
        ...

    async def recent_activity(self, company_id: str, since: datetime) -> RecentActivity: ...

    async def blocked_attempts(self, company_id: str, since: datetime) -> tuple[int, str | None]:
        """Atendimentos barrados pela proteção contra prompt injection desde `since` (sem o simulador):
        quantos e o id do mais recente."""
        ...

    async def budget(self, company_id: str, month_start: datetime, recent_start: datetime) -> BudgetFact: ...

    async def suspicious_documents(self, company_id: str) -> tuple[int, int, str | None]:
        """Documentos ativos com trechos deixados de fora por parecerem instrução para o assistente:
        quantos documentos, quantos trechos e o id do mais recente."""
        ...

    async def version_facts(self, company_id: str) -> Sequence[VersionFact]:
        """Números de cada versão publicada que já atendeu, somados no banco (o histórico pode ser grande)."""
        ...

    async def conversation_runs(self, company_id: str, conversation_id: str) -> Sequence[RunDetail] | None:
        """Os atendimentos das respostas do bot numa conversa, do mais antigo ao mais novo, com as
        chamadas ao modelo de cada um. None se a conversa não é da empresa."""
        ...

    async def unanswered(self, company_id: str, start: datetime, end: datetime) -> Sequence[Question]:
        """A última mensagem do cliente antes de cada transbordo automático por falta de resposta."""
        ...
