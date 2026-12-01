"""Adaptadores em memória para os testes. Implementam as mesmas portas que o SQLAlchemy."""

from __future__ import annotations

import asyncio
import json
import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import TracebackType
from typing import Self

from assessoria.modules.agents.domain.models import AgentRun, Publication, RouterConfig, Specialist
from assessoria.modules.ai.application.ports import ConversationCounts, KeyRejected, ProviderFailure, RateUnavailable
from assessoria.modules.ai.domain.models import Budget, ExchangeRate, LlmUsage, ProviderId, ProviderKey, StageConfig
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
from assessoria.modules.identity.domain.models import Company, Session, User
from assessoria.shared.domain.llm import CallContext, LlmRequest, LlmResult, ModelUnavailable, Stage
from assessoria.shared.domain.privacy import AuditAction, AuditEvent


@dataclass
class MemoryStore:
    companies: dict[str, Company] = field(default_factory=dict)
    users: dict[str, User] = field(default_factory=dict)
    sessions: dict[str, Session] = field(default_factory=dict)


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
        self._work = MemoryStore(dict(self._store.companies), dict(self._store.users), dict(self._store.sessions))
        self.users = _Users(self._work.users)
        self.companies = _Companies(self._work.companies)
        self.sessions = _Sessions(self._work.sessions)
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        return None

    async def commit(self) -> None:
        self._store.companies = dict(self._work.companies)
        self._store.users = dict(self._work.users)
        self._store.sessions = dict(self._work.sessions)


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

    def copy(self) -> ConversationStore:
        return ConversationStore(
            dict(self.chat_settings),
            dict(self.contacts),
            dict(self.widget_sessions),
            dict(self.conversations),
            dict(self.messages),
            dict(self.handoffs),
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
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        return None

    async def commit(self) -> None:
        for name in ("chat_settings", "contacts", "widget_sessions", "conversations", "messages", "handoffs"):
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
        #: Modelo → código de erro que ele deve levantar.
        self.failing: dict[str, str] = {}
        self.rejected_keys: set[str] = set()
        self.unreachable = False
        self.checked: list[str] = []

    async def generate(self, key: str, model_id: str, request: LlmRequest, time_limit: float) -> LlmResult:
        self.calls.append((model_id, request))
        if model_id in self.failing:
            raise ProviderFailure(self.failing[model_id])
        return self.respond(model_id, request)

    async def check_key(self, key: str) -> None:
        self.checked.append(key)
        if key in self.rejected_keys:
            raise KeyRejected()
        if self.unreachable:
            raise ProviderFailure("connection_error")

    def everything_received(self) -> str:
        return "\n".join(text for _, r in self.calls for text in (r.system, *(m.text for m in r.messages)))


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


class _Publications:
    def __init__(self, rows: list[Publication]) -> None:
        self._rows = rows

    async def latest(self, company_id: str) -> Publication | None:
        mine = [p for p in self._rows if p.company_id == company_id]
        return max(mine, key=lambda p: p.version, default=None)

    async def add(self, publication: Publication) -> None:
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


def brain(model_id: str, request: LlmRequest) -> LlmResult:
    text = _plain(request.messages[-1].text)
    properties = (request.schema or {}).get("properties", {})
    if "intents" in properties:
        intents = []
        for agent_id, _, intent, examples in _AGENT_BLOCK.findall(request.system):
            words = {w for w in re.findall(r"[a-z0-9]{4,}", _plain(f"{intent} {examples}")) if w not in _STOPWORDS}
            hits = sum(1 for w in words if w in text)
            if hits:
                intents.append({"agentId": agent_id, "confidence": min(0.97, 0.45 + hits * 0.17)})
        data: dict[str, object] = {"intents": intents, "customerWantsHuman": bool(_PERSON.search(text))}
    else:
        answer = next((a for k, a in CANNED.items() if k in text), None)
        markers = " ".join(re.findall(r"\[[A-Z]+_\d+\]", request.messages[-1].text))
        if answer and markers:
            answer = f"{answer} Anotei: {markers}."
        data = {
            "answer": answer or "Vou confirmar com a equipe.",
            "answered": answer is not None,
            "needsHuman": "rastrear" in text,
        }
    return LlmResult(json.dumps(data, ensure_ascii=False), input_tokens=500, output_tokens=40, data=data)


class ScriptedModel:
    """`LanguageModel` falso: responde pelo `brain` (ou por outra função) e guarda os pedidos."""

    def __init__(self, respond: Responder = brain) -> None:
        self.respond = respond
        self.calls: list[tuple[CallContext, LlmRequest]] = []
        self.unavailable: set[Stage] = set()

    async def generate(self, ctx: CallContext, request: LlmRequest) -> LlmResult:
        self.calls.append((ctx, request))
        if ctx.stage in self.unavailable:
            raise ModelUnavailable(ctx.stage.value)
        return self.respond("modelo", request)

    def everything_received(self) -> str:
        return "\n".join(t for _, r in self.calls for t in (r.system, *(m.text for m in r.messages)))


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
