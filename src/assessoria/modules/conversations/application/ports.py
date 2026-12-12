"""Portas do módulo de conversas: o que os casos de uso precisam do mundo de fora."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from types import TracebackType
from typing import Protocol, Self

from assessoria.shared.domain.memory import NO_UPDATE, ConversationState, StateUpdate

from ..domain.models import (
    Author,
    Channel,
    ChatSettings,
    Contact,
    Conversation,
    Handoff,
    HandoffReason,
    Message,
    Mode,
    WidgetSession,
)


class ChatSettingsRepository(Protocol):
    async def get(self, company_id: str) -> ChatSettings | None: ...
    async def get_by_widget_key(self, widget_key: str) -> ChatSettings | None: ...
    async def add(self, settings: ChatSettings) -> None: ...
    async def save(self, settings: ChatSettings) -> None: ...


class ContactRepository(Protocol):
    async def get(self, contact_id: str) -> Contact | None: ...
    async def get_many(self, contact_ids: Sequence[str]) -> dict[str, Contact]: ...
    async def find(self, company_id: str, channel: Channel, handle: str) -> Contact | None:
        """Pelo índice cego: o identificador em claro nunca vai para a consulta."""
        ...

    async def add(self, contact: Contact) -> None: ...
    async def save(self, contact: Contact) -> None: ...


class WidgetSessionRepository(Protocol):
    async def get_by_token_hash(self, token_hash: str) -> WidgetSession | None: ...
    async def add(self, session: WidgetSession) -> None: ...


@dataclass(frozen=True, slots=True)
class InboxQuery:
    company_id: str
    mode: Mode | None = None
    assignee_id: str | None = None
    #: Funcionário: só a fila e o que está com ele.
    queue_or_assignee: str | None = None


class ConversationRepository(Protocol):
    async def get(self, conversation_id: str) -> Conversation | None: ...
    async def list(self, query: InboxQuery) -> Sequence[Conversation]:
        """Da mais recente para a mais antiga (`last_message_at`)."""
        ...

    async def open_for_contact(self, contact_id: str) -> Conversation | None:
        """A conversa ainda não encerrada do contato, se houver."""
        ...

    async def assigned_to(self, company_id: str, user_id: str) -> Sequence[Conversation]: ...
    async def counts(self, company_id: str, start: datetime, end: datetime) -> tuple[int, int]:
        """Conversas que começaram no período e, delas, quantas nunca foram transferidas."""
        ...

    async def add(self, conversation: Conversation) -> None: ...
    async def save(self, conversation: Conversation) -> None: ...


class MessageRepository(Protocol):
    async def thread(self, conversation_id: str) -> Sequence[Message]:
        """Em ordem de criação."""
        ...

    async def last_for(self, conversation_ids: Sequence[str]) -> dict[str, Message]: ...
    async def add(self, message: Message) -> None: ...


class HandoffRepository(Protocol):
    async def latest_for(self, conversation_ids: Sequence[str]) -> dict[str, Handoff]: ...
    async def add(self, handoff: Handoff) -> None: ...
    async def mark_taken(self, conversation_id: str, at: datetime) -> None:
        """Marca quando alguém assumiu, no transbordo mais recente que ainda não tinha sido assumido."""
        ...


class ConversationStateRepository(Protocol):
    """O estado estruturado de cada conversa (memória). Guardado cifrado, inteiro, numa linha por conversa."""

    async def get(self, conversation_id: str) -> ConversationState | None: ...
    async def save(self, company_id: str, conversation_id: str, state: ConversationState) -> None: ...


class ConversationUnitOfWork(Protocol):
    @property
    def chat_settings(self) -> ChatSettingsRepository: ...
    @property
    def contacts(self) -> ContactRepository: ...
    @property
    def widget_sessions(self) -> WidgetSessionRepository: ...
    @property
    def conversations(self) -> ConversationRepository: ...
    @property
    def messages(self) -> MessageRepository: ...
    @property
    def handoffs(self) -> HandoffRepository: ...
    @property
    def states(self) -> ConversationStateRepository: ...

    async def __aenter__(self) -> Self: ...
    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None: ...
    async def commit(self) -> None: ...


class ConversationUnitOfWorkFactory(Protocol):
    def __call__(self) -> ConversationUnitOfWork: ...


@dataclass(frozen=True, slots=True)
class Member:
    id: str
    name: str
    active: bool


class TeamDirectory(Protocol):
    """Quem é da equipe da empresa. Implementado sobre o módulo de identidade."""

    async def get(self, company_id: str, user_id: str) -> Member | None: ...
    async def names(self, company_id: str, user_ids: Sequence[str]) -> dict[str, str]: ...


@dataclass(frozen=True, slots=True)
class TurnMessage:
    author: Author
    text: str


@dataclass(frozen=True, slots=True)
class AgentInput:
    """O que o agente recebe. Os textos já vêm redigidos: nada de dado pessoal sai daqui."""

    company_id: str
    conversation_id: str
    history: tuple[TurnMessage, ...]
    text: str
    #: Estado da conversa já redigido, com o pedido só como marcador.
    state: ConversationState | None = None


@dataclass(frozen=True, slots=True)
class AgentReply:
    text: str
    label: str
    #: Preenchido quando o agente decide passar para a equipe.
    handoff_reason: HandoffReason | None = None
    handoff_note: str | None = None
    #: O que o agente aprendeu para o estado (com marcadores: quem grava desfaz antes).
    state_update: StateUpdate = NO_UPDATE
    #: O atendimento que produziu a resposta. None quando nenhum agente está no ar.
    run_id: str | None = None


class AgentRuntime(Protocol):
    async def reply(self, data: AgentInput) -> AgentReply: ...


class MessageSender(Protocol):
    """Entrega uma mensagem da equipe ou do bot ao cliente, pelo canal da conversa."""

    async def send(self, conversation: Conversation, contact: Contact, message: Message) -> None: ...
