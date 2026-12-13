"""Casos de uso do Painel (`reports:view`, todos os perfis).

Os dias e as horas são contados no fuso da empresa. Cada indicador vem com o período anterior de
mesmo tamanho, para a variação. "Perguntas sem resposta" mostra texto de cliente: só para quem vê
todas as conversas (administrador e gerente), sempre redigido (LGPD).
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from statistics import median
from zoneinfo import ZoneInfo

from assessoria.modules.identity.domain.models import Actor
from assessoria.shared.domain.errors import Forbidden, NotFound
from assessoria.shared.domain.permissions import Permission
from assessoria.shared.domain.ports import Clock
from assessoria.shared.domain.privacy import PiiRedactor

from .ports import CallFact, ConversationFact, HandoffFact, IntentFact, Question, ReportsReader, RunFact

#: Mesma ordem dos motivos no front (`handoffReasonSchema`).
REASONS = ("no_answer", "customer_requested", "complaint", "system_action", "negotiation", "rule", "other")
CHANNELS = ("whatsapp", "telegram", "internal")
WEEKDAYS = ("seg", "ter", "qua", "qui", "sex", "sáb", "dom")
TOP = 5


class Period(StrEnum):
    TODAY = "today"
    LAST_7_DAYS = "7d"
    LAST_30_DAYS = "30d"


@dataclass(frozen=True, slots=True)
class Metric:
    value: float
    previous: float


@dataclass(frozen=True, slots=True)
class Kpis:
    conversations: Metric
    bot_resolution_rate: Metric
    handoffs: Metric
    handoffs_auto: int
    handoffs_manual: int
    median_time_to_assume_sec: Metric
    p95_first_response_ms: Metric
    failed_runs: Metric


@dataclass(frozen=True, slots=True)
class TimelinePoint:
    label: str
    bot_resolved: int
    handed_off: int


@dataclass(frozen=True, slots=True)
class ReasonCount:
    reason: str
    auto: int
    manual: int


@dataclass(frozen=True, slots=True)
class AgentStats:
    id: str
    name: str
    version: str
    conversations: int
    resolution_rate: float
    p50_latency_ms: int
    p95_latency_ms: int
    failures: int
    tokens: int


@dataclass(frozen=True, slots=True)
class TopDocument:
    id: str
    title: str
    base: str
    citations: int


@dataclass(frozen=True, slots=True)
class Unanswered:
    question: str
    count: int
    last_at: datetime


@dataclass(frozen=True, slots=True)
class ChannelStats:
    channel: str
    conversations: int
    errors: int


@dataclass(frozen=True, slots=True)
class Overview:
    period: Period
    generated_at: datetime
    kpis: Kpis
    timeline: list[TimelinePoint]
    handoff_reasons: list[ReasonCount]
    agents: list[AgentStats]
    top_documents: list[TopDocument]
    unanswered: list[Unanswered]
    channels: list[ChannelStats]


@dataclass(frozen=True, slots=True)
class CitedDocument:
    id: str
    #: None quando o documento foi apagado da base depois do atendimento.
    title: str | None
    base: str | None
    base_id: str | None


@dataclass(frozen=True, slots=True)
class RunInsight:
    """O raio-x de uma resposta do bot: por que foi assim, quanto custou e quanto demorou.
    Só metadados (decisão 0023): nada do texto do cliente nem dos documentos."""

    id: str
    created_at: datetime
    version: int | None
    outcome: str
    handoff: str | None
    intents: tuple[IntentFact, ...]
    latency_ms: int
    error: str | None
    documents: tuple[CitedDocument, ...]
    calls: tuple[CallFact, ...]

    @property
    def cost_brl(self) -> Decimal:
        return sum((c.cost_brl for c in self.calls), Decimal(0))

    @property
    def tokens(self) -> int:
        return sum(c.input_tokens + c.output_tokens for c in self.calls)


# ---------- qualidade por assistente, na tela de Agentes (fase 2 da observabilidade) ----------

#: Abaixo disso a taxa de resolução de um assistente ainda não diz muita coisa; a tela avisa.
MIN_RUNS = 10


@dataclass(frozen=True, slots=True)
class HandoffCount:
    reason: str
    count: int


@dataclass(frozen=True, slots=True)
class AgentQuality:
    id: str
    name: str
    #: Está ativo na versão no ar. False: saiu ou foi desativado, mas atendeu no período.
    live: bool
    runs: int
    previous_runs: int
    conversations: int
    #: Respondeu sem passar para a equipe (inclui pedir um detalhe ao cliente), 0 a 1.
    resolution_rate: float
    previous_resolution_rate: float | None
    handoffs: tuple[HandoffCount, ...]
    p50_latency_ms: int
    p95_latency_ms: int
    failures: int
    cost_brl: Decimal
    cost_per_run: Decimal


@dataclass(frozen=True, slots=True)
class ReceptionQuality:
    """O que a Recepção resolveu sozinha (sem chamar assistente) e o custo das etapas em comum."""

    runs: int
    greeted: int
    handoffs: tuple[HandoffCount, ...]
    #: Recepção, preparo da busca, junta e revisão de todos os atendimentos.
    cost_brl: Decimal


@dataclass(frozen=True, slots=True)
class AgentsQuality:
    period: Period
    generated_at: datetime
    version: int
    runs: int
    cost_brl: Decimal
    agents: list[AgentQuality]
    reception: ReceptionQuality
    min_runs: int = MIN_RUNS


#: Abaixo disso a comparação entre versões é ruído; a tela diz "ainda é cedo".
MIN_VERSION_RUNS = 20


@dataclass(frozen=True, slots=True)
class VersionQuality:
    """Como uma versão publicada se saiu enquanto esteve no ar."""

    version: int
    runs: int
    resolution_rate: float
    handoffs: tuple[HandoffCount, ...]
    p50_latency_ms: int
    p95_latency_ms: int
    failures: int
    cost_brl: Decimal
    cost_per_run: Decimal
    #: Tem atendimentos suficientes para comparar.
    enough: bool
    #: Pontos percentuais de resolução em relação à versão anterior que atendeu. None se uma das
    #: duas não tem atendimentos suficientes.
    resolution_change: float | None


# ---------- avisos (fase 2 da observabilidade) ----------

#: Janela dos avisos de "agora": falhas, modelo reserva e demora.
ALERT_WINDOW = timedelta(hours=1)
#: Falhas: pelo menos tantas e esta parte dos atendimentos da última hora.
FAILURES_MIN, FAILURES_SHARE = 3, 0.2
#: Modelo reserva: esta parte das chamadas da última hora, com um mínimo de chamadas.
FALLBACK_MIN_CALLS, FALLBACK_SHARE = 10, 0.3
#: Demora: os mais lentos (p95) da última hora acima disto, com um mínimo de atendimentos.
SLOW_MIN_RUNS, SLOW_P95_MS = 10, 15_000
#: Encaminhamentos: a versão no ar resolve sozinha pelo menos tantos pontos a menos que a anterior.
HANDOFFS_UP_PTS = 10.0
#: Tentativas de prompt injection: quanto tempo o aviso fica na tela depois da última.
INJECTION_WINDOW = timedelta(hours=24)
#: Orçamento: aviso a partir desta parte do limite (ou se a previsão do mês passar do limite).
BUDGET_WARN_SHARE = Decimal("0.8")


class AlertCode(StrEnum):
    #: Tentativas de manipular o bot barradas nas últimas 24 h (decisão 0025).
    INJECTION = "injection"
    #: Documentos da base com trechos que mandam no bot ou falam com a IA (decisão 0025).
    SUSPICIOUS_DOCUMENTS = "suspicious_documents"
    FAILURES = "failures"
    FALLBACK = "fallback"
    SLOW = "slow"
    HANDOFFS_UP = "handoffs_up"
    BUDGET_NEAR = "budget_near"
    BUDGET_REACHED = "budget_reached"


@dataclass(frozen=True, slots=True)
class Alert:
    """Algo fora do normal. Só números; o texto é da tela."""

    code: AlertCode
    #: "critical": precisa de ação já; "warning": vale olhar.
    severity: str
    #: Estável enquanto for o mesmo problema: a tela usa para lembrar que a pessoa dispensou o aviso.
    id: str
    count: int | None = None
    total: int | None = None
    p95_latency_ms: int | None = None
    version: int | None = None
    previous_version: int | None = None
    change_pts: float | None = None
    spent_brl: Decimal | None = None
    limit_brl: Decimal | None = None
    projected_brl: Decimal | None = None
    on_limit: str | None = None


@dataclass(frozen=True, slots=True)
class Live:
    in_queue: int
    in_progress: int
    bot_active: int
    longest_wait_sec: int
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class _Window:
    start: datetime
    end: datetime
    previous_start: datetime
    #: Rótulo e início de cada barra da linha do tempo.
    buckets: list[tuple[str, datetime]] = field(default_factory=list)


def percentile(values: Sequence[float], p: float) -> int:
    """Percentil pelo posto mais próximo (p95 de 20 valores é o 19º)."""
    if not values:
        return 0
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)])


def _normalized(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text.lower())
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9\[\]_ ]+", "", re.sub(r"\s+", " ", plain)).strip()


class ReportsService:
    def __init__(self, reader: ReportsReader, redactor: PiiRedactor, clock: Clock) -> None:
        self._reader = reader
        self._redactor = redactor
        self._clock = clock

    async def live(self, actor: Actor) -> Live:
        _require(actor)
        now = self._clock.now()
        open_ = await self._reader.open_conversations(actor.company.id)
        waits = [(now - c.waiting_since).total_seconds() for c in open_ if c.mode == "queue" and c.waiting_since]
        return Live(
            in_queue=sum(1 for c in open_ if c.mode == "queue"),
            in_progress=sum(1 for c in open_ if c.mode == "human"),
            bot_active=sum(1 for c in open_ if c.mode == "bot"),
            longest_wait_sec=round(max(waits, default=0)),
            updated_at=now,
        )

    async def conversation_runs(self, actor: Actor, conversation_id: str) -> list[RunInsight]:
        """Raio-x das respostas do bot numa conversa. Só para quem edita os agentes (`agents:manage`):
        o atendente vê a conversa, não o funcionamento por dentro."""
        if Permission.AGENTS_MANAGE not in actor.permissions:
            raise Forbidden()
        runs = await self._reader.conversation_runs(actor.company.id, conversation_id)
        if runs is None:
            raise NotFound("Conversa não encontrada.", code="conversation_not_found")
        refs = await self._reader.documents(sorted({d for r in runs for d in r.cited_documents}))
        return [
            RunInsight(
                id=r.id,
                created_at=r.created_at,
                version=r.version,
                outcome=r.outcome,
                handoff=r.handoff,
                intents=r.intents,
                latency_ms=r.latency_ms,
                error=r.error,
                documents=tuple(
                    CitedDocument(d, refs[d].title, refs[d].base_name, refs[d].base_id)
                    if d in refs
                    else CitedDocument(d, None, None, None)
                    for d in r.cited_documents
                ),
                calls=r.calls,
            )
            for r in runs
        ]

    async def agents_quality(self, actor: Actor, period: Period) -> AgentsQuality:
        """Como cada assistente está indo no período, para quem edita os agentes (`agents:manage`)."""
        if Permission.AGENTS_MANAGE not in actor.permissions:
            raise Forbidden()
        company = actor.company.id
        now = self._clock.now()
        window = _window(period, now, ZoneInfo(actor.company.timezone))
        runs = await self._reader.runs(company, window.previous_start, window.end)
        current = [r for r in runs if r.created_at >= window.start]
        before = [r for r in runs if r.created_at < window.start]
        costs = await self._reader.cost_by_agent(company, window.start, window.end)
        version, published = await self._reader.published_agents(company)

        names = {a.id: a.name for a in published}
        for r in current:
            for agent_id, name in zip(r.agents, r.agent_names, strict=False):
                names.setdefault(agent_id, name)
        live = {a.id for a in published}

        agents = []
        for agent_id, name in names.items():
            mine = [r for r in current if agent_id in r.agents]
            earlier = [r for r in before if agent_id in r.agents]
            cost = costs.get(agent_id, Decimal(0))
            latencies = [r.latency_ms for r in mine]
            agents.append(
                AgentQuality(
                    id=agent_id,
                    name=name,
                    live=agent_id in live,
                    runs=len(mine),
                    previous_runs=len(earlier),
                    conversations=len({r.conversation_id for r in mine if r.conversation_id}),
                    resolution_rate=_resolved(mine),
                    previous_resolution_rate=_resolved(earlier) if earlier else None,
                    handoffs=_handoffs(mine),
                    p50_latency_ms=percentile(latencies, 50),
                    p95_latency_ms=percentile(latencies, 95),
                    failures=sum(r.failed for r in mine),
                    cost_brl=cost,
                    cost_per_run=(cost / len(mine)).quantize(Decimal("0.000001")) if mine else Decimal(0),
                )
            )
        # No ar primeiro, depois quem mais atendeu.
        agents.sort(key=lambda a: (not a.live, -a.runs, a.name))
        alone = [r for r in current if not r.agents]
        return AgentsQuality(
            period=period,
            generated_at=now,
            version=version,
            runs=len(current),
            cost_brl=sum(costs.values(), Decimal(0)),
            agents=agents,
            reception=ReceptionQuality(
                runs=len(alone),
                greeted=sum(1 for r in alone if r.outcome == "greeted"),
                handoffs=_handoffs(alone),
                cost_brl=costs.get(None, Decimal(0)),
            ),
        )

    async def versions_quality(self, actor: Actor) -> list[VersionQuality]:
        """Números de cada versão publicada, da mais nova para a mais antiga (`agents:manage`).
        Só as versões que já atenderam aparecem."""
        if Permission.AGENTS_MANAGE not in actor.permissions:
            raise Forbidden()
        facts = sorted(await self._reader.version_facts(actor.company.id), key=lambda f: f.version)
        result: list[VersionQuality] = []
        previous: VersionQuality | None = None
        for f in facts:
            rate = round((f.runs - f.handoffs) / f.runs, 4) if f.runs else 0.0
            enough = f.runs >= MIN_VERSION_RUNS
            current = VersionQuality(
                version=f.version,
                runs=f.runs,
                resolution_rate=rate,
                handoffs=tuple(
                    HandoffCount(reason, n)
                    for reason, n in sorted(f.handoff_reasons.items(), key=lambda kv: (-kv[1], kv[0]))
                ),
                p50_latency_ms=f.p50_latency_ms,
                p95_latency_ms=f.p95_latency_ms,
                failures=f.failures,
                cost_brl=f.cost_brl,
                cost_per_run=(f.cost_brl / f.runs).quantize(Decimal("0.000001")) if f.runs else Decimal(0),
                enough=enough,
                resolution_change=(
                    round((rate - previous.resolution_rate) * 100, 1)
                    if enough and previous is not None and previous.enough
                    else None
                ),
            )
            result.append(current)
            previous = current
        return result[::-1]

    async def alerts(self, actor: Actor) -> list[Alert]:
        """Avisos do momento. Quem edita os agentes vê os de funcionamento; quem vê o uso de IA vê
        os de orçamento. Os mais graves primeiro."""
        agents = Permission.AGENTS_MANAGE in actor.permissions
        usage = Permission.USAGE_VIEW in actor.permissions
        if not (agents or usage):
            raise Forbidden()
        company = actor.company.id
        now = self._clock.now()
        found: list[Alert] = []
        hour = now.strftime("%Y-%m-%dT%H")

        if agents:
            attempts, latest_attempt = await self._reader.blocked_attempts(company, now - INJECTION_WINDOW)
            if attempts:
                # O id muda a cada tentativa nova: quem dispensou o aviso é avisado de novo.
                found.append(Alert(AlertCode.INJECTION, "warning", f"injection:{latest_attempt}", attempts))
            documents, chunks, latest_document = await self._reader.suspicious_documents(company)
            if documents:
                found.append(
                    Alert(
                        AlertCode.SUSPICIOUS_DOCUMENTS,
                        "warning",
                        f"suspicious_documents:{latest_document}:{chunks}",
                        count=documents,
                        total=chunks,
                    )
                )
            recent = await self._reader.recent_activity(company, now - ALERT_WINDOW)
            if recent.failures >= FAILURES_MIN and recent.failures / recent.runs >= FAILURES_SHARE:
                found.append(Alert(AlertCode.FAILURES, "critical", f"failures:{hour}", recent.failures, recent.runs))
            if recent.calls >= FALLBACK_MIN_CALLS and recent.fallback_calls / recent.calls >= FALLBACK_SHARE:
                found.append(
                    Alert(AlertCode.FALLBACK, "warning", f"fallback:{hour}", recent.fallback_calls, recent.calls)
                )
            if recent.runs >= SLOW_MIN_RUNS and recent.p95_latency_ms >= SLOW_P95_MS:
                found.append(
                    Alert(
                        AlertCode.SLOW,
                        "warning",
                        f"slow:{hour}",
                        total=recent.runs,
                        p95_latency_ms=recent.p95_latency_ms,
                    )
                )
            versions = await self.versions_quality(actor)
            latest, _ = await self._reader.published_agents(company)
            if len(versions) >= 2 and versions[0].version == latest:
                current, before = versions[0], versions[1]
                change = current.resolution_change
                if change is not None and change <= -HANDOFFS_UP_PTS:
                    found.append(
                        Alert(
                            AlertCode.HANDOFFS_UP,
                            "warning",
                            f"handoffs_up:{current.version}",
                            total=current.runs,
                            version=current.version,
                            previous_version=before.version,
                            change_pts=change,
                        )
                    )

        if usage:
            found += await self._budget_alerts(actor, now)
        return sorted(found, key=lambda a: a.severity != "critical")

    async def _budget_alerts(self, actor: Actor, now: datetime) -> list[Alert]:
        tz = ZoneInfo(actor.company.timezone)
        today = now.astimezone(tz).date()
        month_first = today.replace(day=1)

        def at(day: date) -> datetime:
            return datetime(day.year, day.month, day.day, tzinfo=tz)

        recent_first = max(month_first, today - timedelta(days=6))
        fact = await self._reader.budget(actor.company.id, at(month_first), at(recent_first))
        if fact.monthly_limit is None or fact.monthly_limit <= 0:
            return []
        # A mesma previsão da tela de IA: o ritmo dos últimos dias até o fim do mês.
        days_in_month = ((month_first + timedelta(days=32)).replace(day=1) - month_first).days
        days_in_window = (today - recent_first).days + 1
        projected = fact.month_spent + fact.recent_spent / days_in_window * (days_in_month - today.day)
        if fact.month_spent >= fact.monthly_limit:
            code, severity = AlertCode.BUDGET_REACHED, "critical"
        elif fact.month_spent >= fact.monthly_limit * BUDGET_WARN_SHARE or projected > fact.monthly_limit:
            code, severity = AlertCode.BUDGET_NEAR, "warning"
        else:
            return []
        return [
            Alert(
                code,
                severity,
                f"{code}:{month_first:%Y-%m}",
                spent_brl=fact.month_spent,
                limit_brl=fact.monthly_limit,
                projected_brl=projected.quantize(Decimal("0.01")),
                on_limit=fact.on_limit,
            )
        ]

    async def overview(self, actor: Actor, period: Period) -> Overview:
        _require(actor)
        company = actor.company.id
        now = self._clock.now()
        window = _window(period, now, ZoneInfo(actor.company.timezone))
        reader = self._reader
        conversations = await reader.conversations(company, window.previous_start, window.end)
        handoffs = await reader.handoffs(company, window.previous_start, window.end)
        runs = await reader.runs(company, window.previous_start, window.end)

        def split[T](items: Sequence[T], at: str) -> tuple[list[T], list[T]]:
            current = [i for i in items if getattr(i, at) >= window.start]
            return current, [i for i in items if getattr(i, at) < window.start]

        conv_now, conv_before = split(conversations, "created_at")
        hand_now, hand_before = split(handoffs, "at")
        runs_now, runs_before = split(runs, "created_at")

        kpis = Kpis(
            conversations=Metric(len(conv_now), len(conv_before)),
            bot_resolution_rate=Metric(_resolution(conv_now), _resolution(conv_before)),
            handoffs=Metric(len(hand_now), len(hand_before)),
            handoffs_auto=sum(1 for h in hand_now if h.origin == "auto"),
            handoffs_manual=sum(1 for h in hand_now if h.origin == "manual"),
            median_time_to_assume_sec=Metric(_time_to_assume(hand_now), _time_to_assume(hand_before)),
            p95_first_response_ms=Metric(_first_response(runs_now), _first_response(runs_before)),
            failed_runs=Metric(sum(r.failed for r in runs_now), sum(r.failed for r in runs_before)),
        )
        unanswered: list[Unanswered] = []
        if Permission.CONVERSATIONS_VIEW_ALL in actor.permissions:
            unanswered = self._group(await reader.unanswered(company, window.start, window.end))
        return Overview(
            period=period,
            generated_at=now,
            kpis=kpis,
            timeline=_timeline(window, conv_now),
            handoff_reasons=[
                ReasonCount(
                    reason,
                    sum(1 for h in hand_now if h.reason == reason and h.origin == "auto"),
                    sum(1 for h in hand_now if h.reason == reason and h.origin == "manual"),
                )
                for reason in REASONS
            ],
            agents=await self._agents(company, window, runs_now),
            top_documents=await self._top_documents(runs_now),
            unanswered=unanswered,
            channels=[
                ChannelStats(channel, sum(1 for c in conv_now if c.channel == channel), 0) for channel in CHANNELS
            ],
        )

    async def _agents(self, company: str, window: _Window, runs: Sequence[RunFact]) -> list[AgentStats]:
        version, published = await self._reader.published_agents(company)
        tokens = await self._reader.tokens_by_agent(company, window.start, window.end)
        result = []
        for agent in published:
            mine = [r for r in runs if agent.id in r.agents]
            latencies = [r.latency_ms for r in mine]
            result.append(
                AgentStats(
                    id=agent.id,
                    name=agent.name,
                    version=f"v{version}",
                    conversations=len({r.conversation_id for r in mine if r.conversation_id}),
                    resolution_rate=round(sum(r.answered for r in mine) / len(mine), 4) if mine else 0.0,
                    p50_latency_ms=percentile(latencies, 50),
                    p95_latency_ms=percentile(latencies, 95),
                    failures=sum(r.failed for r in mine),
                    tokens=tokens.get(agent.id, 0),
                )
            )
        return result

    async def _top_documents(self, runs: Sequence[RunFact]) -> list[TopDocument]:
        counts = Counter(doc for r in runs for doc in r.cited_documents)
        top = counts.most_common(TOP)
        refs = await self._reader.documents([doc for doc, _ in top])
        return [TopDocument(doc, refs[doc].title, refs[doc].base_name, n) for doc, n in top if doc in refs]

    def _group(self, questions: Sequence[Question]) -> list[Unanswered]:
        groups: dict[str, list[tuple[str, datetime]]] = {}
        for q in questions:
            text = self._redactor.redact(q.text).text.strip()
            if text:
                groups.setdefault(_normalized(text), []).append((text, q.at))
        ranked = sorted(groups.values(), key=lambda g: (len(g), max(at for _, at in g)), reverse=True)
        result = []
        for group in ranked[:TOP]:
            latest_text, latest_at = max(group, key=lambda item: item[1])
            result.append(Unanswered(latest_text, len(group), latest_at))
        return result


def _require(actor: Actor) -> None:
    if Permission.REPORTS_VIEW not in actor.permissions:
        raise Forbidden()


def _window(period: Period, now: datetime, tz: ZoneInfo) -> _Window:
    local = now.astimezone(tz)
    today = local.date()

    def at(day: date, hour: int = 0) -> datetime:
        return datetime(day.year, day.month, day.day, hour, tzinfo=tz)

    if period is Period.TODAY:
        start = at(today)
        buckets = [(f"{h}h", at(today, h)) for h in range(local.hour + 1)]
        return _Window(start, at(today + timedelta(days=1)), start - timedelta(days=1), buckets)
    days = 7 if period is Period.LAST_7_DAYS else 30
    first = today - timedelta(days=days - 1)
    buckets = []
    for n in range(days):
        day = first + timedelta(days=n)
        label = f"{WEEKDAYS[day.weekday()]} {day:%d}" if days == 7 else f"{day:%d/%m}"
        buckets.append((label, at(day)))
    start = at(first)
    return _Window(start, at(today + timedelta(days=1)), start - timedelta(days=days), buckets)


def _timeline(window: _Window, conversations: Sequence[ConversationFact]) -> list[TimelinePoint]:
    edges = [start for _, start in window.buckets] + [window.end]
    points = []
    for (label, start), end in zip(window.buckets, edges[1:], strict=True):
        inside = [c for c in conversations if start <= c.created_at < end]
        handed = sum(1 for c in inside if c.handed_off)
        points.append(TimelinePoint(label, len(inside) - handed, handed))
    return points


def _resolved(runs: Sequence[RunFact]) -> float:
    """Parte dos atendimentos que não passaram para a equipe."""
    if not runs:
        return 0.0
    return round(sum(1 for r in runs if r.outcome != "handoff") / len(runs), 4)


def _handoffs(runs: Sequence[RunFact]) -> tuple[HandoffCount, ...]:
    counts = Counter(r.handoff for r in runs if r.outcome == "handoff" and r.handoff)
    return tuple(HandoffCount(reason, n) for reason, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


def _resolution(conversations: Sequence[ConversationFact]) -> float:
    if not conversations:
        return 0.0
    return round(sum(1 for c in conversations if not c.handed_off) / len(conversations), 4)


def _time_to_assume(handoffs: Sequence[HandoffFact]) -> float:
    """Mediana entre entrar na fila e alguém assumir. Transferência direta para alguém não conta (não esperou)."""
    waits = [(h.taken_at - h.at).total_seconds() for h in handoffs if h.taken_at and h.taken_at > h.at]
    return round(median(waits)) if waits else 0


def _first_response(runs: Sequence[RunFact]) -> float:
    first: dict[str, RunFact] = {}
    for run in sorted(runs, key=lambda r: r.created_at):
        if run.conversation_id and run.conversation_id not in first:
            first[run.conversation_id] = run
    return percentile([r.latency_ms for r in first.values()], 95)
