"""Adaptadores em memória para os testes. Implementam as mesmas portas que o SQLAlchemy."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import TracebackType
from typing import Any, Self

from assessoria.modules.agents.domain.models import AgentRun, Publication, RouterConfig, Specialist
from assessoria.modules.ai.application.ports import (
    ConversationCounts,
    EmbedResult,
    KeyRejected,
    ProviderFailure,
    RateUnavailable,
    TranscriptionResult,
)
from assessoria.modules.ai.domain.models import Budget, ExchangeRate, LlmUsage, ProviderId, ProviderKey, StageConfig
from assessoria.modules.channels.application.ports import (
    MediaTooLarge,
    TelegramBot,
    TelegramRejected,
    TelegramUnavailable,
    TelegramUpdate,
    TwilioRefused,
    TwilioRejected,
    TwilioUnavailable,
)
from assessoria.modules.channels.domain.models import ChannelEvent, TelegramConnection, WhatsappConnection
from assessoria.modules.conversations.application.ports import AgentInput, AgentReply, InboxQuery
from assessoria.modules.conversations.domain.models import (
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
from assessoria.modules.identity.domain.login_throttle import LoginAttempts
from assessoria.modules.identity.domain.models import Company, Session, User
from assessoria.modules.knowledge.application.ports import Page, SearchQuery, StoredFile, UnreadableDocument
from assessoria.modules.knowledge.domain.keywords import bm25, terms
from assessoria.modules.knowledge.domain.models import (
    EMBEDDING_DIMENSIONS,
    Chunk,
    Document,
    DocumentStatus,
    FileType,
    KnowledgeBase,
    Passage,
    ProcessingStage,
)
from assessoria.modules.reports.application.ports import (
    BLOCKED_HANDOFFS,
    BudgetFact,
    CallFact,
    ConversationFact,
    DocumentRef,
    HandoffFact,
    IntentFact,
    OpenConversation,
    PublishedAgent,
    Question,
    RecentActivity,
    RunDetail,
    RunFact,
    VersionFact,
)
from assessoria.modules.reports.application.service import percentile
from assessoria.shared.domain.errors import Conflict
from assessoria.shared.domain.llm import (
    AudioClip,
    CallContext,
    Embeddings,
    LlmImage,
    LlmRequest,
    LlmResult,
    ModelUnavailable,
    Stage,
)
from assessoria.shared.domain.memory import ConversationState
from assessoria.shared.domain.privacy import AuditAction, AuditEvent
from assessoria.shared.domain.telemetry import CallOutcome, CallStart, RunOutcome, RunStart


@dataclass
class MemoryStore:
    companies: dict[str, Company] = field(default_factory=dict)
    users: dict[str, User] = field(default_factory=dict)
    sessions: dict[str, Session] = field(default_factory=dict)
    login_attempts: dict[str, LoginAttempts] = field(default_factory=dict)


class _LoginAttempts:
    def __init__(self, data: dict[str, LoginAttempts]) -> None:
        self._d = data

    async def get(self, key: str) -> LoginAttempts | None:
        return self._d.get(key)

    async def save(self, attempts: LoginAttempts) -> None:
        self._d[attempts.key] = attempts

    async def delete(self, key: str) -> None:
        self._d.pop(key, None)


class _Users:
    def __init__(self, data: dict[str, User]) -> None:
        self._d = data

    async def get(self, user_id: str) -> User | None:
        return self._d.get(user_id)

    async def get_by_email(self, email: str) -> User | None:
        return next((u for u in self._d.values() if u.email == email), None)

    async def list_by_company(self, company_id: str) -> Sequence[User]:
        return sorted((u for u in self._d.values() if u.company_id == company_id), key=lambda u: u.name)

    async def add(self, user: User) -> None:
        self._d[user.id] = user

    async def save(self, user: User) -> None:
        self._d[user.id] = user


class _Companies:
    def __init__(self, data: dict[str, Company]) -> None:
        self._d = data

    async def get(self, company_id: str) -> Company | None:
        return self._d.get(company_id)

    async def add(self, company: Company) -> None:
        self._d[company.id] = company

    async def save(self, company: Company) -> None:
        self._d[company.id] = company


class _Sessions:
    def __init__(self, data: dict[str, Session]) -> None:
        self._d = data

    async def get_by_token_hash(self, token_hash: str) -> Session | None:
        return next((s for s in self._d.values() if s.token_hash == token_hash), None)

    async def add(self, session: Session) -> None:
        self._d[session.id] = session

    async def save(self, session: Session) -> None:
        self._d[session.id] = session

    async def revoke_all_for_user(self, user_id: str, at: datetime) -> None:
        for sid, s in list(self._d.items()):
            if s.user_id == user_id and s.revoked_at is None:
                self._d[sid] = replace(s, revoked_at=at)


class MemoryUnitOfWork:
    """Grava numa cópia e só publica no commit, como uma transação de verdade."""

    def __init__(self, store: MemoryStore) -> None:
        self._store = store

    async def __aenter__(self) -> Self:
        self._work = MemoryStore(
            dict(self._store.companies),
            dict(self._store.users),
            dict(self._store.sessions),
            dict(self._store.login_attempts),
        )
        self.users = _Users(self._work.users)
        self.companies = _Companies(self._work.companies)
        self.sessions = _Sessions(self._work.sessions)
        self.login_attempts = _LoginAttempts(self._work.login_attempts)
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        return None

    async def commit(self) -> None:
        self._store.companies = dict(self._work.companies)
        self._store.users = dict(self._work.users)
        self._store.sessions = dict(self._work.sessions)
        self._store.login_attempts = dict(self._work.login_attempts)


class PlainHasher:
    """Hash de mentira, rápido, para não pagar o custo do Argon2 em cada teste."""

    def hash(self, password: str) -> str:
        return f"plain:{password}"

    def verify(self, password_hash: str, password: str) -> bool:
        return password_hash == f"plain:{password}"


class SequentialTokens:
    def __init__(self) -> None:
        self._n = 0

    def new_token(self) -> str:
        self._n += 1
        return f"token-{self._n}"

    def hash(self, token: str) -> str:
        return f"h({token})"


class FixedClock:
    def __init__(self, at: datetime | None = None) -> None:
        self.at = at or datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.at

    def advance(self, **delta: float) -> None:
        self.at += timedelta(**delta)


# ---------- conversas ----------


@dataclass
class ConversationStore:
    chat_settings: dict[str, ChatSettings] = field(default_factory=dict)
    contacts: dict[str, Contact] = field(default_factory=dict)
    widget_sessions: dict[str, WidgetSession] = field(default_factory=dict)
    conversations: dict[str, Conversation] = field(default_factory=dict)
    messages: dict[str, Message] = field(default_factory=dict)
    handoffs: dict[str, Handoff] = field(default_factory=dict)
    states: dict[str, ConversationState] = field(default_factory=dict)

    def copy(self) -> ConversationStore:
        return ConversationStore(
            dict(self.chat_settings),
            dict(self.contacts),
            dict(self.widget_sessions),
            dict(self.conversations),
            dict(self.messages),
            dict(self.handoffs),
            dict(self.states),
        )


class _ChatSettings:
    def __init__(self, d: dict[str, ChatSettings]) -> None:
        self._d = d

    async def get(self, company_id: str) -> ChatSettings | None:
        return self._d.get(company_id)

    async def get_by_widget_key(self, widget_key: str) -> ChatSettings | None:
        return next((s for s in self._d.values() if s.widget_key == widget_key), None)

    async def add(self, settings: ChatSettings) -> None:
        self._d[settings.company_id] = settings

    async def save(self, settings: ChatSettings) -> None:
        self._d[settings.company_id] = settings


class _Contacts:
    def __init__(self, d: dict[str, Contact]) -> None:
        self._d = d

    async def get(self, contact_id: str) -> Contact | None:
        return self._d.get(contact_id)

    async def get_many(self, contact_ids: Sequence[str]) -> dict[str, Contact]:
        return {i: self._d[i] for i in contact_ids if i in self._d}

    async def find(self, company_id: str, channel: Channel, handle: str) -> Contact | None:
        key = (company_id, channel, handle)
        return next((c for c in self._d.values() if (c.company_id, c.channel, c.handle) == key), None)

    async def add(self, contact: Contact) -> None:
        self._d[contact.id] = contact

    async def save(self, contact: Contact) -> None:
        self._d[contact.id] = contact


class _WidgetSessions:
    def __init__(self, d: dict[str, WidgetSession]) -> None:
        self._d = d

    async def get_by_token_hash(self, token_hash: str) -> WidgetSession | None:
        return next((s for s in self._d.values() if s.token_hash == token_hash), None)

    async def add(self, session: WidgetSession) -> None:
        self._d[session.id] = session


class _Conversations:
    def __init__(self, d: dict[str, Conversation], handoffs: dict[str, Handoff]) -> None:
        self._d = d
        self._handoffs = handoffs

    async def get(self, conversation_id: str) -> Conversation | None:
        return self._d.get(conversation_id)

    async def list(self, query: InboxQuery) -> Sequence[Conversation]:
        def keep(c: Conversation) -> bool:
            if c.company_id != query.company_id:
                return False
            if query.mode is not None and c.mode is not query.mode:
                return False
            if query.assignee_id is not None and c.assignee_id != query.assignee_id:
                return False
            return query.queue_or_assignee is None or c.mode is Mode.QUEUE or c.assignee_id == query.queue_or_assignee

        return sorted(filter(keep, self._d.values()), key=lambda c: c.last_message_at, reverse=True)

    async def open_for_contact(self, contact_id: str) -> Conversation | None:
        found = [c for c in self._d.values() if c.contact_id == contact_id and c.mode is not Mode.CLOSED]
        return max(found, key=lambda c: c.created_at, default=None)

    async def assigned_to(self, company_id: str, user_id: str) -> Sequence[Conversation]:
        return [c for c in self._d.values() if c.company_id == company_id and c.assignee_id == user_id]

    async def counts(self, company_id: str, start: datetime, end: datetime) -> tuple[int, int]:
        started = [c for c in self._d.values() if c.company_id == company_id and start <= c.created_at < end]
        transferred = {h.conversation_id for h in self._handoffs.values()}
        return len(started), sum(1 for c in started if c.id not in transferred)

    async def add(self, conversation: Conversation) -> None:
        self._d[conversation.id] = conversation

    async def save(self, conversation: Conversation) -> None:
        self._d[conversation.id] = conversation


class _Messages:
    def __init__(self, d: dict[str, Message]) -> None:
        self._d = d

    async def thread(self, conversation_id: str) -> Sequence[Message]:
        return sorted((m for m in self._d.values() if m.conversation_id == conversation_id), key=lambda m: m.created_at)

    async def last_for(self, conversation_ids: Sequence[str]) -> dict[str, Message]:
        out: dict[str, Message] = {}
        for m in sorted(self._d.values(), key=lambda m: m.created_at):
            if m.conversation_id in conversation_ids:
                out[m.conversation_id] = m
        return out

    async def add(self, message: Message) -> None:
        self._d[message.id] = message


class _Handoffs:
    def __init__(self, d: dict[str, Handoff]) -> None:
        self._d = d

    async def latest_for(self, conversation_ids: Sequence[str]) -> dict[str, Handoff]:
        out: dict[str, Handoff] = {}
        for h in sorted(self._d.values(), key=lambda h: h.at):
            if h.conversation_id in conversation_ids:
                out[h.conversation_id] = h
        return out

    async def add(self, handoff: Handoff) -> None:
        self._d[handoff.id] = handoff

    async def mark_taken(self, conversation_id: str, at: datetime) -> None:
        pending = [h for h in self._d.values() if h.conversation_id == conversation_id and h.taken_at is None]
        if pending:
            latest = max(pending, key=lambda h: h.at)
            self._d[latest.id] = replace(latest, taken_at=at)


class _States:
    def __init__(self, d: dict[str, ConversationState]) -> None:
        self._d = d

    async def get(self, conversation_id: str) -> ConversationState | None:
        return self._d.get(conversation_id)

    async def save(self, company_id: str, conversation_id: str, state: ConversationState) -> None:
        self._d[conversation_id] = state


class MemoryConversationUnitOfWork:
    """Como o `MemoryUnitOfWork`: grava numa cópia e só publica no commit."""

    def __init__(self, store: ConversationStore) -> None:
        self._store = store

    async def __aenter__(self) -> Self:
        self._work = self._store.copy()
        self.chat_settings = _ChatSettings(self._work.chat_settings)
        self.contacts = _Contacts(self._work.contacts)
        self.widget_sessions = _WidgetSessions(self._work.widget_sessions)
        self.conversations = _Conversations(self._work.conversations, self._work.handoffs)
        self.messages = _Messages(self._work.messages)
        self.handoffs = _Handoffs(self._work.handoffs)
        self.states = _States(self._work.states)
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        return None

    async def commit(self) -> None:
        for name in ("chat_settings", "contacts", "widget_sessions", "conversations", "messages", "handoffs", "states"):
            setattr(self._store, name, dict(getattr(self._work, name)))


class MemoryAuditLog:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    async def record(self, event: AuditEvent) -> None:
        self.events.append(event)

    async def last_at(
        self, *, company_id: str, actor_user_id: str, action: AuditAction, subject_id: str
    ) -> datetime | None:
        key = (company_id, actor_user_id, action, subject_id)
        times = [e.at for e in self.events if (e.company_id, e.actor_user_id, e.action, e.subject_id) == key]
        return max(times, default=None)


class SpyAgent:
    """O agente provisório de verdade, guardando tudo o que recebeu (para os testes de privacidade)."""

    def __init__(self) -> None:
        self.inputs: list[AgentInput] = []
        self._agent = RuleBasedAgent()

    async def reply(self, data: AgentInput) -> AgentReply:
        self.inputs.append(data)
        return await self._agent.reply(data)

    def everything_received(self) -> str:
        return "\n".join(t for i in self.inputs for t in (i.text, *(m.text for m in i.history)))


class ScriptedAgent:
    """Responde sempre a mesma coisa (por exemplo, devolvendo um marcador de CPF)."""

    def __init__(self, reply: AgentReply) -> None:
        self._reply = reply
        self.inputs: list[AgentInput] = []

    async def reply(self, data: AgentInput) -> AgentReply:
        self.inputs.append(data)
        return self._reply


class RecordingSender:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def send(self, conversation: Conversation, contact: Contact, message: Message) -> None:
        self.sent.append((conversation.id, message.text))


# ---------- IA ----------


@dataclass
class AiStore:
    keys: dict[tuple[str, ProviderId], ProviderKey] = field(default_factory=dict)
    stages: dict[tuple[str, Stage], StageConfig] = field(default_factory=dict)
    budgets: dict[str, Budget] = field(default_factory=dict)
    usage: list[LlmUsage] = field(default_factory=list)
    rates: dict[date, ExchangeRate] = field(default_factory=dict)

    def copy(self) -> AiStore:
        return AiStore(dict(self.keys), dict(self.stages), dict(self.budgets), list(self.usage), dict(self.rates))


class _Keys:
    def __init__(self, d: dict[tuple[str, ProviderId], ProviderKey]) -> None:
        self._d = d

    async def list(self, company_id: str) -> Sequence[ProviderKey]:
        return [k for (c, _), k in self._d.items() if c == company_id]

    async def save(self, key: ProviderKey) -> None:
        self._d[(key.company_id, key.provider)] = key

    async def delete(self, company_id: str, provider: ProviderId) -> None:
        self._d.pop((company_id, provider), None)


class _Stages:
    def __init__(self, d: dict[tuple[str, Stage], StageConfig]) -> None:
        self._d = d

    async def list(self, company_id: str) -> Sequence[StageConfig]:
        return [s for (c, _), s in self._d.items() if c == company_id]

    async def save(self, config: StageConfig) -> None:
        self._d[(config.company_id, config.stage)] = config


class _Budgets:
    def __init__(self, d: dict[str, Budget]) -> None:
        self._d = d

    async def get(self, company_id: str) -> Budget | None:
        return self._d.get(company_id)

    async def save(self, budget: Budget) -> None:
        self._d[budget.company_id] = budget


class _Usage:
    def __init__(self, rows: list[LlmUsage]) -> None:
        self._rows = rows

    async def add(self, usage: LlmUsage) -> None:
        self._rows.append(usage)

    async def between(self, company_id: str, start: datetime, end: datetime) -> Sequence[LlmUsage]:
        return [r for r in self._rows if r.company_id == company_id and start <= r.created_at < end]

    async def spent_since(self, company_id: str, start: datetime) -> Decimal:
        rows = [r.cost_brl for r in self._rows if r.company_id == company_id and r.created_at >= start]
        return sum(rows, Decimal(0))


class _Rates:
    def __init__(self, d: dict[date, ExchangeRate]) -> None:
        self._d = d

    async def latest(self, on_or_before: date) -> ExchangeRate | None:
        days = [d for d in self._d if d <= on_or_before]
        return self._d[max(days)] if days else None

    async def save(self, rate: ExchangeRate) -> None:
        self._d[rate.day] = rate


class MemoryAiUnitOfWork:
    def __init__(self, store: AiStore) -> None:
        self._store = store

    async def __aenter__(self) -> Self:
        self._work = self._store.copy()
        self.keys = _Keys(self._work.keys)
        self.stages = _Stages(self._work.stages)
        self.budgets = _Budgets(self._work.budgets)
        self.usage = _Usage(self._work.usage)
        self.rates = _Rates(self._work.rates)
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        return None

    async def commit(self) -> None:
        work = self._work.copy()
        self._store.keys, self._store.stages = work.keys, work.stages
        self._store.budgets, self._store.usage = work.budgets, work.usage
        self._store.rates = work.rates


Responder = Callable[[str, LlmRequest], LlmResult]


def echo(model_id: str, request: LlmRequest) -> LlmResult:
    return LlmResult(f"{model_id}: ok", input_tokens=100, output_tokens=20)


class FakeProvider:
    """Provedor de modelo falso. Guarda tudo o que recebeu, para os testes de privacidade."""

    def __init__(self, respond: Responder = echo) -> None:
        self.respond = respond
        self.calls: list[tuple[str, LlmRequest]] = []
        self.embedded: list[str] = []
        #: Modelo → código de erro que ele deve levantar.
        self.failing: dict[str, str] = {}
        self.rejected_keys: set[str] = set()
        self.unreachable = False
        self.checked: list[str] = []
        #: O que a transcrição devolve (decisão 0018) e os áudios que chegaram (modelo, tipo, segundos, bytes).
        self.transcript = "Vocês têm o tênis Trilha Pro no 41?"
        self.transcribe_delay = 0.0
        self.heard: list[tuple[str, AudioClip]] = []

    async def generate(self, key: str, model_id: str, request: LlmRequest, time_limit: float) -> LlmResult:
        self.calls.append((model_id, request))
        if model_id in self.failing:
            raise ProviderFailure(self.failing[model_id])
        return self.respond(model_id, request)

    async def embed(self, key: str, model_id: str, texts: Sequence[str], time_limit: float) -> EmbedResult:
        self.embedded.extend(texts)
        if model_id in self.failing:
            raise ProviderFailure(self.failing[model_id])
        return EmbedResult(tuple(fake_vector(t) for t in texts), sum(len(t) for t in texts) // 4)

    async def transcribe(self, key: str, model_id: str, clip: AudioClip, time_limit: float) -> TranscriptionResult:
        self.heard.append((model_id, clip))
        if self.transcribe_delay:
            await asyncio.sleep(self.transcribe_delay)
        if model_id in self.failing:
            raise ProviderFailure(self.failing[model_id])
        if model_id == "gpt-transcribe":  # cobrado por minuto: informa a duração
            return TranscriptionResult(self.transcript, seconds=float(clip.seconds or 30))
        return TranscriptionResult(self.transcript, 1520, 40, 1500)

    async def check_key(self, key: str) -> None:
        self.checked.append(key)
        if key in self.rejected_keys:
            raise KeyRejected()
        if self.unreachable:
            raise ProviderFailure("connection_error")

    def everything_received(self) -> str:
        sent = [text for _, r in self.calls for text in (r.system, *(m.text for m in r.messages))]
        return "\n".join([*sent, *self.embedded])


class FixedRate:
    """Cotação fixa, para os testes que não tratam da cotação."""

    def __init__(self, value: Decimal = Decimal("5.50")) -> None:
        self.value = value

    async def current(self) -> Decimal:
        return self.value


class FakeRateSource:
    """O Banco Central falso: devolve a cotação combinada (ou falha) e conta as buscas."""

    def __init__(self, rate: ExchangeRate | None = None) -> None:
        self.rate = rate
        self.fail = False
        self.delay = 0.0
        self.calls: list[date] = []

    async def fetch(self, until: date) -> ExchangeRate | None:
        self.calls.append(until)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise RateUnavailable()
        return self.rate


class FakeStats:
    def __init__(self, total: int = 0, resolved: int = 0) -> None:
        self.result = ConversationCounts(total, resolved)

    async def counts(self, company_id: str, start: datetime, end: datetime) -> ConversationCounts:
        return self.result


# ---------- agentes ----------


@dataclass
class AgentsStore:
    routers: dict[str, RouterConfig] = field(default_factory=dict)
    specialists: dict[str, Specialist] = field(default_factory=dict)
    publications: list[Publication] = field(default_factory=list)
    runs: list[AgentRun] = field(default_factory=list)

    def copy(self) -> AgentsStore:
        return AgentsStore(dict(self.routers), dict(self.specialists), list(self.publications), list(self.runs))


class _Routers:
    def __init__(self, d: dict[str, RouterConfig]) -> None:
        self._d = d

    async def get(self, company_id: str) -> RouterConfig | None:
        return self._d.get(company_id)

    async def save(self, company_id: str, config: RouterConfig, at: datetime) -> None:
        self._d[company_id] = config


class _Specialists:
    def __init__(self, d: dict[str, Specialist]) -> None:
        self._d = d

    async def list(self, company_id: str) -> Sequence[Specialist]:
        return [s for s in self._d.values() if s.company_id == company_id]

    async def get(self, specialist_id: str) -> Specialist | None:
        return self._d.get(specialist_id)

    async def add(self, specialist: Specialist) -> None:
        self._d[specialist.id] = specialist

    async def save(self, specialist: Specialist) -> None:
        self._d[specialist.id] = specialist

    async def delete(self, specialist_id: str) -> None:
        self._d.pop(specialist_id, None)


class _Publications:
    def __init__(self, rows: list[Publication]) -> None:
        self._rows = rows

    async def latest(self, company_id: str) -> Publication | None:
        mine = [p for p in self._rows if p.company_id == company_id]
        return max(mine, key=lambda p: p.version, default=None)

    async def get(self, company_id: str, version: int) -> Publication | None:
        return next((p for p in self._rows if p.company_id == company_id and p.version == version), None)

    async def list(self, company_id: str) -> Sequence[Publication]:
        return sorted((p for p in self._rows if p.company_id == company_id), key=lambda p: p.version, reverse=True)

    async def add(self, publication: Publication) -> None:
        if await self.get(publication.company_id, publication.version):
            raise Conflict("Outra pessoa colocou os agentes no ar agora há pouco.", code="publish_conflict")
        self._rows.append(publication)


class _Runs:
    def __init__(self, rows: list[AgentRun]) -> None:
        self._rows = rows

    async def add(self, run: AgentRun) -> None:
        self._rows.append(run)


class MemoryAgentsUnitOfWork:
    def __init__(self, store: AgentsStore) -> None:
        self._store = store

    async def __aenter__(self) -> Self:
        self._work = self._store.copy()
        self.routers = _Routers(self._work.routers)
        self.specialists = _Specialists(self._work.specialists)
        self.publications = _Publications(self._work.publications)
        self.runs = _Runs(self._work.runs)
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        return None

    async def commit(self) -> None:
        work = self._work.copy()
        self._store.routers, self._store.specialists = work.routers, work.specialists
        self._store.publications, self._store.runs = work.publications, work.runs


# Um "cérebro" falso: faz o papel do roteador e dos especialistas a partir do próprio pedido, sem
# rede. O roteador acha o assunto por palavras da intenção e dos exemplos (como o simulador do
# front); o especialista responde a partir de respostas prontas.

_STOPWORDS = set(
    [
        "para",
        "como",
        "quanto",
        "quero",
        "voces",
        "voce",
        "esta",
        "isso",
        "essa",
        "esse",
        "pelo",
        "pela",
        "sobre",
        "qual",
        "quais",
        "minha",
        "meu",
        "tenho",
        "onde",
        "quando",
        "porque",
        "pode",
        "podem",
        "fazer",
        "temos",
    ]
)
_PERSON = re.compile(r"\b(?:falar|conversar)\s+com\s+(?:um|uma|alguem)?\s*(?:atendente|pessoa|humano)\b")
_AGENT_BLOCK = re.compile(r"- id: (\S+)\n  nome: (.+)\n  atende: (.+)\n  exemplos: (.+)")
CANNED = {
    "custa": "O Tênis Trilha Pro sai por R$ 349,90.",
    "troca": "A primeira troca de tamanho é gratuita em até 30 dias.",
    "frete": "O frete para a Paraíba sai por R$ 19,90.",
}


def _plain(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))


OCR_TEXT = "Vitrine Aurora: Sandália Brisa por R$ 189,90 e Bota Serra por R$ 459,90."


# "- id: a_1\n  trecho mais próximo nas bases dele (Título): «texto»" (vem junto da mensagem, não no system)
_HINT = re.compile(r"- id: (\S+)\n  trecho mais próximo nas bases dele \([^)]*\): «([^»]*)»")


def request_context(request: LlmRequest) -> str:
    """O system e as mensagens antes da última: onde ficam regras, histórico e o contexto da mensagem."""
    return "\n".join([request.system, *(m.text for m in request.messages[:-1])])


def _review(request: LlmRequest) -> LlmResult:
    """Revisão falsa: "desconto" fere a regra que proíbe prometer desconto; "!!!" é reescrito."""
    answer = request.messages[-1].text.split("\n", 1)[-1]
    rules = _plain(request.system)
    if "nunca prometa desconto" in rules and "desconto" in _plain(answer):
        data: dict[str, object] = {"verdict": "handoff", "answer": "", "reason": "prometeria um desconto"}
    elif "!!!" in answer:
        data = {"verdict": "rewrite", "answer": answer.replace("!!!", "."), "reason": "tom exagerado", "promises": []}
    else:
        data = {"verdict": "ok", "answer": answer, "reason": ""}
    return LlmResult(json.dumps(data, ensure_ascii=False), input_tokens=300, output_tokens=20, data=data)


def _suggest(request: LlmRequest) -> LlmResult:
    """Sugestão falsa: usa os títulos dos trechos que vieram no pedido."""
    titles = re.findall(r"^\[([^(\]]+?) \(", request.system, flags=re.MULTILINE)
    data = {
        "intent": f"Dúvidas sobre {', '.join(titles).lower()} da empresa.",
        "examples": [f"Como funciona {t.lower()}?" for t in titles] + ["Vocês podem me explicar melhor?"],
    }
    return LlmResult(json.dumps(data, ensure_ascii=False), input_tokens=900, output_tokens=60, data=data)


#: Mensagens só sociais, como o roteador de verdade reconheceria (texto já sem acento).
_SOCIAL = (
    ("greeting", re.compile(r"^(oi+|ola|bom dia|boa tarde|boa noite|e ai)[\s,!.?]*(tudo bem)?[\s!.?]*$")),
    ("thanks", re.compile(r"^(muito )?(obrigad[oa]|valeu)[\s!.]*$")),
    ("goodbye", re.compile(r"^(tchau|ate mais|ate logo)[\s!.]*$")),
)


_LEVANTAMENTO = re.compile(
    r"### (.+?) \(atende:.*?\nO que levantou:\n(.*?)(?=\nTrechos que ele usou|\n\n### |\n\nJunte|\Z)", re.S
)


def _compose(request: LlmRequest) -> LlmResult:
    """Junta os levantamentos numa resposta só, um parágrafo por assunto, como o modelo faria."""
    found = [
        (name, text.strip())
        for name, text in _LEVANTAMENTO.findall(request_context(request))
        if not text.startswith("(")
    ]
    answer = "\n\n".join(f"Sobre {name.lower()}: {text}" for name, text in found)
    data = {"answer": answer, "answered": bool(found), "promises": []}
    return LlmResult(json.dumps(data, ensure_ascii=False), input_tokens=700, output_tokens=80, data=data)


#: Produtos da Aurora que a Recepção falsa reconhece, sem acento → como o cliente escreve.
_PRODUCTS = {
    "trilha pro": "Trilha Pro",
    "trilha lite": "Trilha Lite",
    "sandalia brisa": "Sandália Brisa",
    "bota serra": "Bota Serra",
    "corrida leve": "Corrida Leve",
}
_COLORS = ("azul", "grafite", "preto", "preta", "branco", "branca", "areia", "vermelho", "verde")
_SIZE = re.compile(r"\b(?:tamanho|numero|no|n)\s+(\d{2})\b")
_CORRECTION = re.compile(r"\bna verdade (?:e|eh|quero|prefiro)?\s*(?:o |a |no |na |tamanho |cor )*(\w+)")
_STATE_PRODUCT = re.compile(r"^- produto: (.+?)(?: \(|$)", re.M)
#: Palavras de regra que não bastam sozinhas para dizer que a mensagem trata dela.
_RULE_STOPWORDS = frozenset({"cliente", "menciona", "problema", "produto", "assunto", "causado", "quando", "sobre"})
_RULE_LINE = re.compile(r"^(\d+)\. (.+)$", re.M)


def _memory(request: LlmRequest, text: str) -> dict[str, object]:
    """O que a Recepção falsa extrai para o estado: produto, variações e correções."""
    name = next((proper for key, proper in _PRODUCTS.items() if key in text), "")
    variants = [{"name": "cor", "value": c} for c in _COLORS if re.search(rf"\b{c}\b", text)][:1]
    variants += [{"name": "tamanho", "value": m} for m in _SIZE.findall(text)][:1]
    corrections: list[dict[str, str]] = []
    fix = _CORRECTION.search(text)
    if fix:
        value = fix.group(1)
        corrections.append({"field": "tamanho" if value.isdigit() else "cor", "value": value})
    if not name and (variants or corrections):
        # Continuação ("e no azul?", "na verdade é 41"): o produto é o que está no estado.
        found = _STATE_PRODUCT.search(request.system)
        name = found.group(1) if found else ""
    if not name:
        variants = []
    return {"product": {"name": name, "variants": variants}, "corrections": corrections}


def _forwarding_rule(request: LlmRequest, text: str) -> int:
    """Número da regra de encaminhamento que a mensagem atende (0 = nenhuma), por palavra marcante."""
    if "Regras de encaminhamento da empresa" not in request.system:
        return 0
    block = request.system.split("Regras de encaminhamento da empresa", 1)[1].split("Em handoffRule", 1)[0]
    for number, rule in _RULE_LINE.findall(block):
        words = {w for w in re.findall(r"[a-z]{5,}", _plain(rule)) if w not in _RULE_STOPWORDS | _STOPWORDS}
        if any(re.search(rf"\b{w}\b", text) for w in words):
            return int(number)
    return 0


def brain(model_id: str, request: LlmRequest) -> LlmResult:
    if request.schema is None:  # leitura de imagem (OCR)
        images = request.messages[-1].images
        legible = bool(images) and b"vazia" not in images[0].data
        return LlmResult(OCR_TEXT if legible else "", input_tokens=800, output_tokens=30)
    text = _plain(request.messages[-1].text)
    properties = (request.schema or {}).get("properties", {})
    if "query" in properties:  # consulta de busca: o fake repete a mensagem
        data = {"query": request.messages[-1].text}
        return LlmResult(json.dumps(data, ensure_ascii=False), input_tokens=200, output_tokens=20, data=data)
    if "verdict" in properties:  # revisão pelas regras de conduta
        return _review(request)
    if "examples" in properties:  # sugestão de assuntos e perguntas
        return _suggest(request)
    if "answered" in properties and "needsHuman" not in properties:  # junta de vários especialistas
        return _compose(request)
    if "intents" in properties:
        intents = []
        hints = dict(_HINT.findall(request_context(request)))
        for agent_id, _, intent, examples in _AGENT_BLOCK.findall(request.system):
            # Como o modelo de verdade, a Recepção também enxerga o trecho mais próximo das bases.
            topic = f"{intent} {examples} {hints.get(agent_id, '')}"
            words = {w for w in re.findall(r"[a-z0-9]{4,}", _plain(topic)) if w not in _STOPWORDS}
            hits = sum(1 for w in words if w in text)
            if hits:
                intents.append({"agentId": agent_id, "confidence": min(0.97, 0.45 + hits * 0.17)})
        social = next((kind for kind, pattern in _SOCIAL if pattern.match(text)), "none")
        data: dict[str, object] = {
            "intents": [] if social != "none" else intents,
            "customerWantsHuman": bool(_PERSON.search(text)),
            "social": social,
            **_memory(request, text),
        }
        if "handoffRule" in properties:
            data["handoffRule"] = _forwarding_rule(request, text)
    else:
        answer = next((a for k, a in CANNED.items() if k in text), None)
        sources: list[int] = []
        lines = request_context(request).splitlines()
        # Com trechos dos documentos, responde com a primeira frase do trecho mais próximo e o cita.
        first = next((n for n, line in enumerate(lines) if line.startswith("[1] ")), None)
        if answer is None and first is not None and first + 1 < len(lines):
            answer = lines[first + 1].split(". ")[0].rstrip(".") + "."
            sources = [1]
        markers = " ".join(re.findall(r"\[[A-Z]+_\d+\]", request.messages[-1].text))
        if answer and markers:
            answer = f"{answer} Anotei: {markers}."
        data = {
            "answer": answer or "Vou confirmar com a equipe.",
            "answered": answer is not None,
            "needsHuman": "rastrear" in text,
            "sources": sources,
            "promises": [] if answer else ["confirmar com a equipe"],
        }
    return LlmResult(json.dumps(data, ensure_ascii=False), input_tokens=500, output_tokens=40, data=data)


class ScriptedModel:
    """`LanguageModel` falso: responde pelo `brain` (ou por outra função) e guarda os pedidos."""

    def __init__(self, respond: Responder = brain) -> None:
        self.respond = respond
        self.calls: list[tuple[CallContext, LlmRequest]] = []
        self.embedded: list[str] = []
        self.unavailable: set[Stage] = set()

    async def generate(self, ctx: CallContext, request: LlmRequest) -> LlmResult:
        self.calls.append((ctx, request))
        if ctx.stage in self.unavailable:
            raise ModelUnavailable(ctx.stage.value)
        return self.respond("modelo", request)

    async def embed(self, ctx: CallContext, texts: Sequence[str]) -> Embeddings:
        self.embedded.extend(texts)
        if ctx.stage in self.unavailable:
            raise ModelUnavailable(ctx.stage.value)
        return Embeddings(tuple(fake_vector(t) for t in texts), "fake-embedding")

    def everything_received(self) -> str:
        sent = [t for _, r in self.calls for t in (r.system, *(m.text for m in r.messages))]
        return "\n".join([*sent, *self.embedded])


# ---------- agente por regra (testes de conversas) ----------

RULE_AGENT_LABEL = "Assistente de teste"

_RULE_PERSON = (
    r"(?:um|uma|o|a|algum|alguma|alguem)?\s*(?:atendente|pessoa|humano|humana|funcionario|funcionaria|gente de verdade)"
)
_RULE_HUMAN = re.compile(
    rf"\b(?:falar|conversar|ser atendid[oa])\s+(?:com|por)\s+{_RULE_PERSON}\b"
    rf"|\b(?:quero|preciso de|chama|chame|me passa para|transfere para)\s+{_RULE_PERSON}\b"
    r"|\batendimento humano\b"
)
_RULE_GREETING = re.compile(
    r"^(?:oi+|ola|opa|e ai|bom dia|boa tarde|boa noite|tudo bem)[\s!.,?]*(?:tudo bem[\s!.,?]*)?$"
)


def _normalize_rule(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in plain if not unicodedata.combining(c)).strip()


class RuleBasedAgent:
    """Agente por regra simples para os testes do módulo de conversas (o de verdade é o LangGraph)."""

    async def reply(self, data: AgentInput) -> AgentReply:
        text = _normalize_rule(data.text)
        if _RULE_HUMAN.search(text):
            return AgentReply(
                "Claro! Vou te passar para alguém da nossa equipe.",
                RULE_AGENT_LABEL,
                handoff_reason=HandoffReason.CUSTOMER_REQUESTED,
            )
        if _RULE_GREETING.match(text):
            return AgentReply("Oi! Me conta o que você precisa que eu te ajudo.", RULE_AGENT_LABEL)
        return AgentReply(
            "Vou chamar alguém da equipe para te ajudar com isso. Já te respondem por aqui.",
            RULE_AGENT_LABEL,
            handoff_reason=HandoffReason.NO_ANSWER,
            handoff_note="O assistente provisório não responde perguntas sobre a empresa.",
        )


# ---------- conhecimento ----------


def fake_vector(text: str) -> tuple[float, ...]:
    """Vetor de 1536 posições pelas palavras do texto: textos com palavras em comum ficam próximos."""
    vector = [0.0] * EMBEDDING_DIMENSIONS
    for word in re.findall(r"[a-z0-9]{3,}", _plain(text)):
        vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % EMBEDDING_DIMENSIONS] += 1.0
    if not any(vector):
        vector[0] = 1.0
    return tuple(vector)


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


@dataclass
class KnowledgeStore:
    bases: dict[str, KnowledgeBase] = field(default_factory=dict)
    documents: dict[str, Document] = field(default_factory=dict)
    files: dict[str, StoredFile] = field(default_factory=dict)
    chunks: dict[str, list[Chunk]] = field(default_factory=dict)

    def copy(self) -> KnowledgeStore:
        return KnowledgeStore(dict(self.bases), dict(self.documents), dict(self.files), dict(self.chunks))


class _Bases:
    def __init__(self, d: dict[str, KnowledgeBase]) -> None:
        self._d = d

    async def list(self, company_id: str) -> Sequence[KnowledgeBase]:
        mine = [b for b in self._d.values() if b.company_id == company_id]
        return sorted(mine, key=lambda b: (b.created_at, b.id))

    async def get(self, base_id: str) -> KnowledgeBase | None:
        return self._d.get(base_id)

    async def add(self, base: KnowledgeBase) -> None:
        self._d[base.id] = base


class _Documents:
    def __init__(self, d: dict[str, Document]) -> None:
        self._d = d

    async def list(self, company_id: str, base_id: str | None = None) -> Sequence[Document]:
        found = [d for d in self._d.values() if d.company_id == company_id and base_id in (None, d.base_id)]
        return sorted(found, key=lambda d: d.updated_at, reverse=True)

    async def get(self, document_id: str) -> Document | None:
        return self._d.get(document_id)

    async def add(self, document: Document) -> None:
        self._d[document.id] = document

    async def save(self, document: Document) -> None:
        self._d[document.id] = document

    async def last_version(self, base_id: str, title: str) -> int:
        return max((d.version for d in self._d.values() if d.base_id == base_id and d.title == title), default=0)

    async def unfinished(self) -> Sequence[Document]:
        return [d for d in self._d.values() if d.processing]


class _Files:
    def __init__(self, d: dict[str, StoredFile]) -> None:
        self._d = d

    async def save(self, document_id: str, company_id: str, file: StoredFile) -> None:
        self._d[document_id] = file

    async def get(self, document_id: str) -> StoredFile | None:
        return self._d.get(document_id)


class _Chunks:
    def __init__(self, store: KnowledgeStore) -> None:
        self._store = store

    async def replace(self, document_id: str, chunks: Sequence[Chunk]) -> None:
        self._store.chunks[document_id] = list(chunks)

    def _valid(self, query: SearchQuery) -> list[tuple[Document, Chunk]]:
        """Os mesmos filtros do SQL (`_valid_now`): empresa, bases, nunca interna, pronto, vigente, versão nova."""
        docs, bases = self._store.documents, self._store.bases

        def current(d: Document) -> bool:
            return not any(
                o.base_id == d.base_id
                and o.title == d.title
                and o.version > d.version
                and o.stage is ProcessingStage.DONE
                and o.active
                for o in docs.values()
            )

        found: list[tuple[Document, Chunk]] = []
        for document_id, chunks in self._store.chunks.items():
            d = docs.get(document_id)
            if d is None or d.company_id != query.company_id or d.base_id not in query.base_ids:
                continue
            if bases[d.base_id].internal or d.status(query.now) is not DocumentStatus.READY or not current(d):
                continue
            found.extend((d, c) for c in chunks)
        return found

    async def search(self, query: SearchQuery) -> Sequence[Passage]:
        bases = self._store.bases
        hits: list[Passage] = []
        for d, c in self._valid(query):
            if c.embedding_model == query.embedding_model:
                score = _cosine(c.embedding, query.vector)
                hits.append(Passage(d.id, d.title, bases[d.base_id].name, c.text, round(score, 4)))
        return sorted(hits, key=lambda p: p.score, reverse=True)[: query.limit]

    async def keyword_search(self, query: SearchQuery) -> Sequence[Passage]:
        if not query.terms:
            return []
        valid = self._valid(query)
        wanted = set(query.terms)
        matches = {c.id: {t: f for t, f in c.terms.items() if t in wanted} for _, c in valid}
        matches = {chunk: found for chunk, found in matches.items() if found}
        lengths = {c.id: sum(c.terms.values()) for _, c in valid}
        df: dict[str, int] = {}
        for found in matches.values():
            for term in found:
                df[term] = df.get(term, 0) + 1
        average = sum(lengths.values()) / len(lengths) if lengths else 0.0
        scores = bm25(matches, lengths, df, len(valid), average)
        by_id = {c.id: (d, c) for d, c in valid}
        best = sorted(scores, key=lambda chunk: scores[chunk], reverse=True)[: query.limit]
        return [
            Passage(
                by_id[k][0].id,
                by_id[k][0].title,
                self._store.bases[by_id[k][0].base_id].name,
                by_id[k][1].text,
                round(scores[k], 4),
            )
            for k in best
        ]

    async def index_missing_terms(self, limit: int) -> int:
        done = 0
        for document_id, chunks in self._store.chunks.items():
            for n, c in enumerate(chunks):
                if done < limit and not c.terms:
                    chunks[n] = replace(c, terms=terms(c.text) or {"": 0})
                    done += 1
            self._store.chunks[document_id] = chunks
        return done

    async def sample(self, company_id: str, base_ids: Sequence[str], now: datetime, limit: int) -> Sequence[Passage]:
        docs, bases = self._store.documents, self._store.bases
        ready = [
            d
            for d in docs.values()
            if d.company_id == company_id
            and d.base_id in base_ids
            and not bases[d.base_id].internal
            and d.status(now) is DocumentStatus.READY
        ]
        found = [
            Passage(d.id, d.title, bases[d.base_id].name, c.text, 0.0)
            for d in sorted(ready, key=lambda d: d.updated_at, reverse=True)
            for c in self._store.chunks.get(d.id, [])
            if c.position < 2
        ]
        return found[:limit]


class MemoryKnowledgeUnitOfWork:
    def __init__(self, store: KnowledgeStore) -> None:
        self._store = store

    async def __aenter__(self) -> Self:
        self._work = self._store.copy()
        self.bases = _Bases(self._work.bases)
        self.documents = _Documents(self._work.documents)
        self.files = _Files(self._work.files)
        self.chunks = _Chunks(self._work)
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        return None

    async def commit(self) -> None:
        work = self._work.copy()
        self._store.bases, self._store.documents = work.bases, work.documents
        self._store.files, self._store.chunks = work.files, work.chunks


class FakeReader:
    """Leitor falso: o "arquivo" é texto; imagem vira página sem texto (precisa de OCR); `` separa páginas."""

    def read(self, file_type: FileType, data: bytes) -> list[Page]:
        text = data.decode("utf-8", errors="ignore")
        if text.startswith("SENHA"):
            raise UnreadableDocument("O PDF está protegido por senha.")
        if file_type is FileType.IMAGE:
            return [Page(None, LlmImage(data, "image/png"))]
        return [Page(page) for page in text.split("\f")]


# ---------- painel ----------


class MemoryReportsReader:
    """O Painel lendo os bancos em memória dos outros módulos, como o SQL lê as tabelas."""

    def __init__(self, chats: ConversationStore, agents: AgentsStore, ai: AiStore, knowledge: KnowledgeStore) -> None:
        self._chats = chats
        self._agents = agents
        self._ai = ai
        self._knowledge = knowledge

    async def conversations(self, company_id: str, start: datetime, end: datetime) -> Sequence[ConversationFact]:
        handed = {h.conversation_id for h in self._chats.handoffs.values()}
        return [
            ConversationFact(c.id, c.channel.value, c.created_at, c.id in handed)
            for c in self._chats.conversations.values()
            if c.company_id == company_id and start <= c.created_at < end
        ]

    async def open_conversations(self, company_id: str) -> Sequence[OpenConversation]:
        result = []
        for c in self._chats.conversations.values():
            if c.company_id != company_id or c.mode is Mode.CLOSED:
                continue
            times = [h.at for h in self._chats.handoffs.values() if h.conversation_id == c.id]
            result.append(OpenConversation(c.mode.value, max(times, default=None)))
        return result

    async def handoffs(self, company_id: str, start: datetime, end: datetime) -> Sequence[HandoffFact]:
        return [
            HandoffFact(h.conversation_id, h.reason.value, h.origin.value, h.at, h.taken_at)
            for h in self._chats.handoffs.values()
            if h.company_id == company_id and start <= h.at < end
        ]

    async def runs(self, company_id: str, start: datetime, end: datetime) -> Sequence[RunFact]:
        return [
            RunFact(
                r.conversation_id,
                r.created_at,
                r.latency_ms,
                r.outcome.value == "answered",
                r.error is not None,
                tuple(i.agent_id for i in r.intents if i.selected),
                r.cited_documents,
                r.outcome.value,
                r.handoff.value if r.handoff else None,
                tuple(i.agent_name for i in r.intents if i.selected),
            )
            for r in self._agents.runs
            if r.company_id == company_id and not r.is_test and start <= r.created_at < end
        ]

    async def tokens_by_agent(self, company_id: str, start: datetime, end: datetime) -> dict[str, int]:
        totals: dict[str, int] = {}
        for u in self._ai.usage:
            if u.company_id == company_id and u.agent_id and start <= u.created_at < end:
                totals[u.agent_id] = totals.get(u.agent_id, 0) + u.input_tokens + u.output_tokens
        return totals

    async def published_agents(self, company_id: str) -> tuple[int, Sequence[PublishedAgent]]:
        mine = [p for p in self._agents.publications if p.company_id == company_id]
        if not mine:
            return 0, []
        latest = max(mine, key=lambda p: p.version)
        return latest.version, [PublishedAgent(s.id, s.draft.name) for s in latest.specialists if s.draft.active]

    async def documents(self, ids: Sequence[str]) -> dict[str, DocumentRef]:
        docs, bases = self._knowledge.documents, self._knowledge.bases
        return {i: DocumentRef(docs[i].title, bases[docs[i].base_id].name, docs[i].base_id) for i in ids if i in docs}

    async def cost_by_agent(self, company_id: str, start: datetime, end: datetime) -> dict[str | None, Decimal]:
        real = {r.id for r in self._agents.runs if not r.is_test}
        totals: dict[str | None, Decimal] = {}
        for u in self._ai.usage:
            if u.company_id == company_id and u.run_id in real and start <= u.created_at < end:
                totals[u.agent_id] = totals.get(u.agent_id, Decimal(0)) + u.cost_brl
        return totals

    async def recent_activity(self, company_id: str, since: datetime) -> RecentActivity:
        runs = [r for r in self._agents.runs if r.company_id == company_id and not r.is_test and r.created_at >= since]
        calls = [u for u in self._ai.usage if u.company_id == company_id and u.created_at >= since]
        return RecentActivity(
            runs=len(runs),
            failures=sum(1 for r in runs if r.error is not None),
            p95_latency_ms=percentile([r.latency_ms for r in runs], 95),
            calls=len(calls),
            fallback_calls=sum(1 for u in calls if u.is_fallback),
        )

    async def blocked_attempts(self, company_id: str, since: datetime) -> tuple[int, str | None]:
        mine = sorted(
            (
                r
                for r in self._agents.runs
                if r.company_id == company_id
                and not r.is_test
                and r.created_at >= since
                and r.handoff is not None
                and r.handoff.value in BLOCKED_HANDOFFS
            ),
            key=lambda r: r.created_at,
        )
        return len(mine), mine[-1].id if mine else None

    async def suspicious_documents(self, company_id: str) -> tuple[int, int, str | None]:
        mine = sorted(
            (
                d
                for d in self._knowledge.documents.values()
                if d.company_id == company_id and d.active and d.suspicious_chunks
            ),
            key=lambda d: d.updated_at,
        )
        return len(mine), sum(d.suspicious_chunks for d in mine), mine[-1].id if mine else None

    async def budget(self, company_id: str, month_start: datetime, recent_start: datetime) -> BudgetFact:
        budget = self._ai.budgets.get(company_id)
        ok = [
            u for u in self._ai.usage if u.company_id == company_id and u.error is None and u.created_at >= month_start
        ]
        return BudgetFact(
            monthly_limit=budget.monthly_limit if budget else None,
            on_limit=budget.on_limit.value if budget else "alert",
            month_spent=sum((u.cost_brl for u in ok), Decimal(0)),
            recent_spent=sum((u.cost_brl for u in ok if u.created_at >= recent_start), Decimal(0)),
        )

    async def version_facts(self, company_id: str) -> Sequence[VersionFact]:
        runs = [r for r in self._agents.runs if r.company_id == company_id and not r.is_test and r.version]
        facts = []
        for version in sorted({r.version for r in runs if r.version}):
            mine = [r for r in runs if r.version == version]
            ids = {r.id for r in mine}
            reasons: dict[str, int] = {}
            for r in mine:
                if r.outcome.value == "handoff" and r.handoff:
                    reasons[r.handoff.value] = reasons.get(r.handoff.value, 0) + 1
            latencies = [r.latency_ms for r in mine]
            facts.append(
                VersionFact(
                    version=version,
                    runs=len(mine),
                    handoffs=sum(1 for r in mine if r.outcome.value == "handoff"),
                    failures=sum(1 for r in mine if r.error is not None),
                    p50_latency_ms=percentile(latencies, 50),
                    p95_latency_ms=percentile(latencies, 95),
                    cost_brl=sum((u.cost_brl for u in self._ai.usage if u.run_id in ids), Decimal(0)),
                    handoff_reasons=reasons,
                )
            )
        return facts

    async def conversation_runs(self, company_id: str, conversation_id: str) -> Sequence[RunDetail] | None:
        conversation = self._chats.conversations.get(conversation_id)
        if conversation is None or conversation.company_id != company_id:
            return None
        ids = {m.run_id for m in self._chats.messages.values() if m.conversation_id == conversation_id and m.run_id}
        runs = sorted(
            (r for r in self._agents.runs if r.id in ids and r.company_id == company_id), key=lambda r: r.created_at
        )
        return [
            RunDetail(
                id=r.id,
                created_at=r.created_at,
                version=r.version,
                outcome=r.outcome.value,
                handoff=r.handoff.value if r.handoff else None,
                intents=tuple(IntentFact(i.agent_id, i.agent_name, i.confidence, i.selected) for i in r.intents),
                steps=r.steps,
                latency_ms=r.latency_ms,
                error=r.error,
                cited_documents=r.cited_documents,
                calls=tuple(
                    CallFact(
                        stage=u.stage.value,
                        prompt=u.prompt,
                        agent_id=u.agent_id,
                        provider=u.provider.value,
                        model_id=u.model_id,
                        input_tokens=u.input_tokens,
                        output_tokens=u.output_tokens,
                        latency_ms=u.latency_ms,
                        cost_brl=u.cost_brl,
                        is_fallback=u.is_fallback,
                        error=u.error,
                        created_at=u.created_at,
                    )
                    for u in sorted(self._ai.usage, key=lambda u: u.created_at)
                    if u.run_id == r.id
                ),
            )
            for r in runs
        ]

    async def unanswered(self, company_id: str, start: datetime, end: datetime) -> Sequence[Question]:
        questions = []
        for h in self._chats.handoffs.values():
            if h.company_id != company_id or h.origin.value != "auto" or h.reason.value != "no_answer":
                continue
            if not start <= h.at < end:
                continue
            asked = sorted(
                (
                    m
                    for m in self._chats.messages.values()
                    if m.conversation_id == h.conversation_id
                    and m.author.value == "customer"
                    and not m.is_marker
                    and m.created_at <= h.at
                ),
                key=lambda m: m.created_at,
            )
            if asked:
                questions.append(Question(asked[-1].text, h.at))
        return questions


# ---------- canais ----------


@dataclass
class ChannelsStore:
    telegram: dict[str, TelegramConnection] = field(default_factory=dict)
    events: list[ChannelEvent] = field(default_factory=list)
    whatsapp: dict[str, WhatsappConnection] = field(default_factory=dict)
    inbound_ids: dict[str, datetime] = field(default_factory=dict)

    def copy(self) -> ChannelsStore:
        return ChannelsStore(dict(self.telegram), list(self.events), dict(self.whatsapp), dict(self.inbound_ids))


class _TelegramConnections:
    def __init__(self, d: dict[str, TelegramConnection]) -> None:
        self._d = d

    async def get(self, company_id: str) -> TelegramConnection | None:
        return self._d.get(company_id)

    async def connected(self) -> Sequence[str]:
        return [c for c, conn in self._d.items() if conn.receiving]

    async def save(self, connection: TelegramConnection) -> None:
        self._d[connection.company_id] = connection

    async def delete(self, company_id: str) -> None:
        self._d.pop(company_id, None)


class _WhatsappConnections:
    def __init__(self, d: dict[str, WhatsappConnection]) -> None:
        self._d = d

    async def get(self, company_id: str) -> WhatsappConnection | None:
        return self._d.get(company_id)

    async def by_webhook_key(self, key: str) -> WhatsappConnection | None:
        return next((c for c in self._d.values() if c.webhook_key == key), None)

    async def save(self, connection: WhatsappConnection) -> None:
        self._d[connection.company_id] = connection

    async def delete(self, company_id: str) -> None:
        self._d.pop(company_id, None)


class _InboundIds:
    def __init__(self, d: dict[str, datetime]) -> None:
        self._d = d

    async def remember(self, key: str, company_id: str, at: datetime) -> bool:
        if key in self._d:
            return False
        self._d[key] = at
        return True

    async def forget_before(self, at: datetime) -> None:
        for key in [k for k, when in self._d.items() if when < at]:
            del self._d[key]


class _ChannelEvents:
    def __init__(self, items: list[ChannelEvent]) -> None:
        self._items = items

    async def add(self, event: ChannelEvent) -> None:
        self._items.append(event)

    async def recent(self, company_id: str, limit: int) -> Sequence[ChannelEvent]:
        # Mesmo horário (relógio fixo dos testes): o que entrou por último vem primeiro.
        mine = [(e.at, n, e) for n, e in enumerate(self._items) if e.company_id == company_id]
        return [e for _, _, e in sorted(mine, key=lambda t: (t[0], t[1]), reverse=True)][:limit]


class MemoryChannelsUnitOfWork:
    def __init__(self, store: ChannelsStore) -> None:
        self._store = store

    async def __aenter__(self) -> Self:
        self._work = self._store.copy()
        self.telegram = _TelegramConnections(self._work.telegram)
        self.whatsapp = _WhatsappConnections(self._work.whatsapp)
        self.inbound_ids = _InboundIds(self._work.inbound_ids)
        self.events = _ChannelEvents(self._work.events)
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        return None

    async def commit(self) -> None:
        work = self._work.copy()
        self._store.telegram, self._store.events = work.telegram, work.events
        self._store.whatsapp, self._store.inbound_ids = work.whatsapp, work.inbound_ids


GOOD_TOKEN = "123456789:AAH3kExemploDeTokenValido_1234567890"


class FakeTelegram:
    """Telegram falso: guarda o que foi enviado e entrega as atualizações que o teste enfileirar."""

    def __init__(self) -> None:
        self.valid_tokens = {GOOD_TOKEN}
        self.bot = TelegramBot("AuroraCalcadosBot", "Aurora Calçados")
        self.pending: list[TelegramUpdate] = []
        self.sent: list[tuple[str, str]] = []
        self.webhooks_deleted = 0
        self.offsets: list[int] = []
        self.unavailable = False
        self.fail_send = False
        #: Arquivos que dá para baixar (só áudio, decisão 0018), por file_id, e os pedidos de download.
        self.files: dict[str, bytes] = {}
        self.downloads: list[str] = []

    def message(self, update_id: int, chat_id: str, text: str | None, name: str = "Joana Lima") -> None:
        self.pending.append(TelegramUpdate(update_id, chat_id, name, text))

    def _check(self, token: str) -> None:
        if self.unavailable:
            raise TelegramUnavailable("rede")
        if token not in self.valid_tokens:
            raise TelegramRejected("401")

    async def get_me(self, token: str) -> TelegramBot:
        self._check(token)
        return self.bot

    async def delete_webhook(self, token: str) -> None:
        self._check(token)
        self.webhooks_deleted += 1

    async def get_updates(self, token: str, offset: int, wait_seconds: int) -> list[TelegramUpdate]:
        self._check(token)
        self.offsets.append(offset)
        ready = [u for u in self.pending if u.update_id >= offset]
        self.pending = []
        return ready

    async def send_message(self, token: str, chat_id: str, html: str) -> None:
        self._check(token)
        if self.fail_send:
            raise TelegramUnavailable("blocked")
        self.sent.append((chat_id, html))

    async def download_file(self, token: str, file_id: str, max_bytes: int) -> bytes:
        self._check(token)
        self.downloads.append(file_id)
        if file_id not in self.files:
            raise TelegramUnavailable("getFile 400")
        if len(self.files[file_id]) > max_bytes:
            raise MediaTooLarge()
        return self.files[file_id]


# Valores falsos que não têm o formato real (AC + 32 hexadecimais): o secret scanning do GitHub bloqueia.
TWILIO_SID = "ACtestSidFalsoParaOsTestes00000000"
TWILIO_TOKEN = "token-falso-do-twilio-para-testes"


class FakeTwilio:
    """Twilio falso: confere as credenciais e guarda as mensagens enviadas (para, texto, aviso de entrega)."""

    def __init__(self) -> None:
        self.accounts = {TWILIO_SID: TWILIO_TOKEN}
        self.sent: list[tuple[str, str, str | None]] = []
        self.unavailable = False
        #: Código de erro que o próximo envio recebe (ex.: 63016), como o Twilio responderia.
        self.refuse: int | None = None
        #: (mensagem, mídia) apagadas da conta.
        self.deleted_media: list[tuple[str, str]] = []
        #: Só áudio se baixa (decisão 0018): o conteúdo de cada (mensagem, mídia) e os pedidos de download.
        self.media_files: dict[tuple[str, str], bytes] = {}
        self.downloads: list[tuple[str, str]] = []
        #: O próximo pedido para apagar mídia falha assim (ex.: TwilioUnavailable("rede")).
        self.fail_delete: Exception | None = None

    def _check(self, account_sid: str, auth_token: str) -> None:
        if self.unavailable:
            raise TwilioUnavailable("rede")
        if self.accounts.get(account_sid) != auth_token:
            raise TwilioRejected("401")

    async def check_account(self, account_sid: str, auth_token: str) -> None:
        self._check(account_sid, auth_token)

    async def send_whatsapp(
        self, account_sid: str, auth_token: str, to: str, body: str, status_callback: str | None
    ) -> None:
        self._check(account_sid, auth_token)
        if self.refuse is not None:
            raise TwilioRefused(self.refuse)
        self.sent.append((to, body, status_callback))

    async def delete_media(self, account_sid: str, auth_token: str, message_sid: str, media_sid: str) -> None:
        self._check(account_sid, auth_token)
        if self.fail_delete is not None:
            raise self.fail_delete
        self.deleted_media.append((message_sid, media_sid))

    async def download_media(
        self, account_sid: str, auth_token: str, message_sid: str, media_sid: str, max_bytes: int
    ) -> bytes:
        self._check(account_sid, auth_token)
        self.downloads.append((message_sid, media_sid))
        data = self.media_files.get((message_sid, media_sid))
        if data is None:
            raise TwilioRejected("404")
        if len(data) > max_bytes:
            raise MediaTooLarge()
        return data


class RecordingTelemetry:
    """Telemetria falsa: guarda cada atendimento e cada chamada de modelo, com como terminou."""

    def __init__(self) -> None:
        self.calls: list[tuple[CallStart, CallOutcome | None]] = []
        self.runs: list[tuple[RunStart, RunOutcome | None]] = []
        self.shut_down = False

    def start_call(self, call: CallStart) -> _Ender:
        index = len(self.calls)
        self.calls.append((call, None))
        return _Ender(lambda outcome: self.calls.__setitem__(index, (call, outcome)))

    def start_run(self, run: RunStart) -> _Ender:
        index = len(self.runs)
        self.runs.append((run, None))
        return _Ender(lambda outcome: self.runs.__setitem__(index, (run, outcome)))

    def shutdown(self) -> None:
        self.shut_down = True


class _Ender:
    def __init__(self, done: Callable[[Any], None]) -> None:
        self._done = done

    def end(self, outcome: Any) -> None:
        self._done(outcome)
