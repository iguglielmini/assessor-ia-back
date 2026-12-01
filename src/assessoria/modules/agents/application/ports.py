"""Portas do módulo de agentes."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from types import TracebackType
from typing import Literal, Protocol, Self

from ..domain.models import (
    AgentRun,
    HandoffKind,
    IntentScore,
    Outcome,
    Publication,
    RouterConfig,
    Specialist,
    SpecialistDraft,
)


class RouterDraftRepository(Protocol):
    async def get(self, company_id: str) -> RouterConfig | None: ...
    async def save(self, company_id: str, config: RouterConfig, at: datetime) -> None: ...


class SpecialistRepository(Protocol):
    async def list(self, company_id: str) -> Sequence[Specialist]:
        """Na ordem de criação."""
        ...

    async def get(self, specialist_id: str) -> Specialist | None: ...
    async def add(self, specialist: Specialist) -> None: ...
    async def save(self, specialist: Specialist) -> None: ...


class PublicationRepository(Protocol):
    async def latest(self, company_id: str) -> Publication | None: ...
    async def add(self, publication: Publication) -> None: ...


class RunRepository(Protocol):
    async def add(self, run: AgentRun) -> None: ...


class AgentsUnitOfWork(Protocol):
    @property
    def routers(self) -> RouterDraftRepository: ...
    @property
    def specialists(self) -> SpecialistRepository: ...
    @property
    def publications(self) -> PublicationRepository: ...
    @property
    def runs(self) -> RunRepository: ...

    async def __aenter__(self) -> Self: ...
    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None: ...
    async def commit(self) -> None: ...


class AgentsUnitOfWorkFactory(Protocol):
    def __call__(self) -> AgentsUnitOfWork: ...


# ---------- execução ----------


@dataclass(frozen=True, slots=True)
class TurnLine:
    role: Literal["customer", "assistant"]
    text: str


@dataclass(frozen=True, slots=True)
class Turn:
    """A mensagem do cliente e o histórico, já redigidos (sem dado pessoal)."""

    history: tuple[TurnLine, ...]
    text: str


@dataclass(frozen=True, slots=True)
class TeamMember:
    id: str
    draft: SpecialistDraft


@dataclass(frozen=True, slots=True)
class Team:
    """O que roda numa execução: o roteador e os especialistas **ativos** de uma versão."""

    router: RouterConfig
    members: tuple[TeamMember, ...]
    version: int | None

    def member(self, agent_id: str) -> TeamMember | None:
        return next((m for m in self.members if m.id == agent_id), None)


@dataclass(frozen=True, slots=True)
class RunContext:
    company_id: str
    run_id: str
    conversation_id: str | None


@dataclass(frozen=True, slots=True)
class Source:
    title: str
    base_name: str


@dataclass(frozen=True, slots=True)
class Part:
    """A resposta de um especialista (ou da Recepção, quando ela pergunta ou transfere)."""

    agent_id: str | None
    agent_name: str
    text: str
    sources: tuple[Source, ...] = ()


@dataclass(frozen=True, slots=True)
class RunResult:
    parts: tuple[Part, ...]
    intents: tuple[IntentScore, ...]
    outcome: Outcome
    handoff: HandoffKind | None
    #: Motivo do transbordo em português, como a tela mostra.
    handoff_label: str | None
    steps: int
    error: str | None = None


class Orchestrator(Protocol):
    """Roda o grafo: roteador → especialistas em paralelo → regras de transbordo."""

    async def run(self, team: Team, turn: Turn, ctx: RunContext) -> RunResult: ...
