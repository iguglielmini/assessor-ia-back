"""Portas do módulo de agentes."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from types import TracebackType
from typing import Literal, Protocol, Self

from assessoria.shared.domain.memory import NO_UPDATE, ConversationState, StateUpdate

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
    async def delete(self, specialist_id: str) -> None: ...


class PublicationRepository(Protocol):
    async def latest(self, company_id: str) -> Publication | None: ...
    async def get(self, company_id: str, version: int) -> Publication | None: ...
    async def list(self, company_id: str) -> Sequence[Publication]:
        """Todas as publicações da empresa, da mais nova para a mais antiga."""
        ...

    async def add(self, publication: Publication) -> None:
        """Grava a publicação. Se a mesma versão já existe (duas publicações ao mesmo tempo), `Conflict`."""
        ...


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
    """A mensagem do cliente, o histórico e o estado da conversa, já redigidos (sem dado pessoal)."""

    history: tuple[TurnLine, ...]
    text: str
    #: Estado estruturado da conversa (memória). None no simulador e na primeira mensagem.
    state: ConversationState | None = None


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
    #: Como a Recepção se apresenta no primeiro contato. Vazio no atendimento de verdade, em que o
    #: aviso de privacidade (que já apresenta o assessor) sai antes, pelo módulo de conversas.
    introduction: str = ""

    def member(self, agent_id: str) -> TeamMember | None:
        return next((m for m in self.members if m.id == agent_id), None)


class AssistantIntro(Protocol):
    """A apresentação do assessor (nome e aviso de privacidade), para o simulador abrir como o chat."""

    async def introduction(self, company_id: str) -> str: ...


@dataclass(frozen=True, slots=True)
class RunContext:
    company_id: str
    run_id: str
    conversation_id: str | None
    #: Hora da execução: carimba as mudanças de estado vistas pelos nós seguintes do grafo.
    now: datetime | None = None


@dataclass(frozen=True, slots=True)
class Source:
    title: str
    base_name: str
    document_id: str = ""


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
    #: O que esta execução aprendeu para o estado da conversa (assunto, produto, correções, promessas).
    memory: StateUpdate = NO_UPDATE

    @property
    def cited_documents(self) -> tuple[str, ...]:
        ids = (s.document_id for p in self.parts for s in p.sources if s.document_id)
        return tuple(dict.fromkeys(ids))


@dataclass(frozen=True, slots=True)
class Reference:
    """Um trecho de documento encontrado para o especialista."""

    document_id: str
    title: str
    base_name: str
    text: str


class KnowledgeSearch(Protocol):
    """Busca nos documentos das bases dos assistentes. Implementado sobre o módulo de conhecimento."""

    async def peek(
        self,
        company_id: str,
        groups: Mapping[str, Sequence[str]],
        question: str,
        *,
        run_id: str,
        conversation_id: str | None,
    ) -> dict[str, Reference]:
        """O trecho mais próximo da pergunta nas bases de cada assistente (id do assistente → trecho)."""
        ...

    async def sample(self, company_id: str, base_ids: Sequence[str], limit: int) -> list[Reference]:
        """O começo dos documentos dessas bases, para sugerir assuntos e perguntas."""
        ...

    async def search(
        self,
        company_id: str,
        base_ids: Sequence[str],
        question: str,
        *,
        run_id: str,
        conversation_id: str | None,
        agent_id: str,
    ) -> list[Reference]: ...


@dataclass(frozen=True, slots=True)
class BaseInfo:
    name: str
    internal: bool


class KnowledgeDirectory(Protocol):
    """As bases da empresa, para conferir as bases de um especialista."""

    async def bases(self, company_id: str) -> dict[str, BaseInfo]: ...


class Orchestrator(Protocol):
    """Roda o grafo: roteador → especialistas em paralelo → regras de transbordo."""

    async def run(self, team: Team, turn: Turn, ctx: RunContext) -> RunResult: ...
