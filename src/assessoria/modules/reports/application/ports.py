"""O que o Painel lê. Só leitura: os números saem do que os outros módulos já gravam."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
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


@dataclass(frozen=True, slots=True)
class PublishedAgent:
    id: str
    name: str


@dataclass(frozen=True, slots=True)
class DocumentRef:
    title: str
    base_name: str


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
    async def unanswered(self, company_id: str, start: datetime, end: datetime) -> Sequence[Question]:
        """A última mensagem do cliente antes de cada transbordo automático por falta de resposta."""
        ...
