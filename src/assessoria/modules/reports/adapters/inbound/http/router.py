"""Rotas do Painel. Contratos de `src/features/reports/types.ts` no front."""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter

from assessoria.modules.identity.adapters.inbound.http.dependencies import ActorDep, ContainerDep
from assessoria.modules.reports.application.service import (
    AgentsQuality,
    Alert,
    HandoffCount,
    Live,
    Metric,
    Overview,
    Period,
    RunInsight,
    VersionQuality,
)
from assessoria.shared.infrastructure.http.schemas import CamelModel, UtcDatetime

router = APIRouter(prefix="/reports", tags=["reports"])


class MetricOut(CamelModel):
    value: float
    previous: float


class HandoffsMetricOut(MetricOut):
    auto: int
    manual: int


class KpisOut(CamelModel):
    conversations: MetricOut
    bot_resolution_rate: MetricOut
    handoffs: HandoffsMetricOut
    median_time_to_assume_sec: MetricOut
    p95_first_response_ms: MetricOut
    failed_runs: MetricOut


class TimelineOut(CamelModel):
    label: str
    bot_resolved: int
    handed_off: int


class ReasonOut(CamelModel):
    reason: str
    auto: int
    manual: int


class AgentOut(CamelModel):
    id: str
    name: str
    version: str
    conversations: int
    resolution_rate: float
    p50_latency_ms: int
    p95_latency_ms: int
    failures: int
    tokens: int


class TopDocumentOut(CamelModel):
    id: str
    title: str
    base: str
    citations: int


class UnansweredOut(CamelModel):
    question: str
    count: int
    last_at: UtcDatetime


class KnowledgeOut(CamelModel):
    top_documents: list[TopDocumentOut]
    unanswered: list[UnansweredOut]


class ChannelOut(CamelModel):
    channel: str
    conversations: int
    errors: int


class OverviewOut(CamelModel):
    period: Period
    generated_at: UtcDatetime
    kpis: KpisOut
    timeline: list[TimelineOut]
    handoff_reasons: list[ReasonOut]
    agents: list[AgentOut]
    knowledge: KnowledgeOut
    channels: list[ChannelOut]

    @classmethod
    def of(cls, o: Overview) -> OverviewOut:
        k = o.kpis

        def metric(m: Metric) -> MetricOut:
            return MetricOut(value=m.value, previous=m.previous)

        return cls(
            period=o.period,
            generated_at=o.generated_at,
            kpis=KpisOut(
                conversations=metric(k.conversations),
                bot_resolution_rate=metric(k.bot_resolution_rate),
                handoffs=HandoffsMetricOut(
                    value=k.handoffs.value, previous=k.handoffs.previous, auto=k.handoffs_auto, manual=k.handoffs_manual
                ),
                median_time_to_assume_sec=metric(k.median_time_to_assume_sec),
                p95_first_response_ms=metric(k.p95_first_response_ms),
                failed_runs=metric(k.failed_runs),
            ),
            timeline=[
                TimelineOut(label=t.label, bot_resolved=t.bot_resolved, handed_off=t.handed_off) for t in o.timeline
            ],
            handoff_reasons=[ReasonOut(reason=r.reason, auto=r.auto, manual=r.manual) for r in o.handoff_reasons],
            agents=[
                AgentOut(
                    id=a.id,
                    name=a.name,
                    version=a.version,
                    conversations=a.conversations,
                    resolution_rate=a.resolution_rate,
                    p50_latency_ms=a.p50_latency_ms,
                    p95_latency_ms=a.p95_latency_ms,
                    failures=a.failures,
                    tokens=a.tokens,
                )
                for a in o.agents
            ],
            knowledge=KnowledgeOut(
                top_documents=[
                    TopDocumentOut(id=d.id, title=d.title, base=d.base, citations=d.citations) for d in o.top_documents
                ],
                unanswered=[UnansweredOut(question=u.question, count=u.count, last_at=u.last_at) for u in o.unanswered],
            ),
            channels=[
                ChannelOut(channel=c.channel, conversations=c.conversations, errors=c.errors) for c in o.channels
            ],
        )


class LiveOut(CamelModel):
    in_queue: int
    in_progress: int
    bot_active: int
    longest_wait_sec: int
    updated_at: UtcDatetime

    @classmethod
    def of(cls, live: Live) -> LiveOut:
        return cls(
            in_queue=live.in_queue,
            in_progress=live.in_progress,
            bot_active=live.bot_active,
            longest_wait_sec=live.longest_wait_sec,
            updated_at=live.updated_at,
        )


@router.get("/overview")
async def overview(actor: ActorDep, container: ContainerDep, period: Period = Period.LAST_7_DAYS) -> OverviewOut:
    return OverviewOut.of(await container.reports.overview(actor, period))


@router.get("/live")
async def live(actor: ActorDep, container: ContainerDep) -> LiveOut:
    return LiveOut.of(await container.reports.live(actor))


# ---------- raio-x de uma conversa (decisão 0023) ----------


class IntentOut(CamelModel):
    agent_id: str
    agent_name: str
    confidence: float
    selected: bool


class CitedDocumentOut(CamelModel):
    id: str
    title: str | None
    base: str | None
    base_id: str | None


class CallOut(CamelModel):
    stage: str
    prompt: str | None
    agent_id: str | None
    provider: str
    model_id: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    cost_brl: float
    is_fallback: bool
    error: str | None


class RunInsightOut(CamelModel):
    id: str
    created_at: UtcDatetime
    version: int | None
    outcome: str
    handoff: str | None
    intents: list[IntentOut]
    latency_ms: int
    error: str | None
    documents: list[CitedDocumentOut]
    calls: list[CallOut]
    cost_brl: float
    tokens: int

    @classmethod
    def of(cls, r: RunInsight) -> RunInsightOut:
        return cls(
            id=r.id,
            created_at=r.created_at,
            version=r.version,
            outcome=r.outcome,
            handoff=r.handoff,
            intents=[
                IntentOut(agent_id=i.agent_id, agent_name=i.agent_name, confidence=i.confidence, selected=i.selected)
                for i in r.intents
            ],
            latency_ms=r.latency_ms,
            error=r.error,
            documents=[CitedDocumentOut(id=d.id, title=d.title, base=d.base, base_id=d.base_id) for d in r.documents],
            calls=[
                CallOut(
                    stage=c.stage,
                    prompt=c.prompt,
                    agent_id=c.agent_id,
                    provider=c.provider,
                    model_id=c.model_id,
                    input_tokens=c.input_tokens,
                    output_tokens=c.output_tokens,
                    latency_ms=c.latency_ms,
                    cost_brl=float(c.cost_brl),
                    is_fallback=c.is_fallback,
                    error=c.error,
                )
                for c in r.calls
            ],
            cost_brl=float(r.cost_brl),
            tokens=r.tokens,
        )


@router.get("/conversations/{conversation_id}/runs")
async def conversation_runs(actor: ActorDep, container: ContainerDep, conversation_id: str) -> list[RunInsightOut]:
    """Raio-x das respostas do bot numa conversa (`agents:manage`). Só metadados, nunca texto."""
    return [RunInsightOut.of(r) for r in await container.reports.conversation_runs(actor, conversation_id)]


# ---------- qualidade por assistente, na tela de Agentes ----------


class HandoffCountOut(CamelModel):
    reason: str
    count: int


def _counts(items: tuple[HandoffCount, ...]) -> list[HandoffCountOut]:
    return [HandoffCountOut(reason=h.reason, count=h.count) for h in items]


class AgentQualityOut(CamelModel):
    id: str
    name: str
    live: bool
    runs: int
    previous_runs: int
    conversations: int
    resolution_rate: float
    previous_resolution_rate: float | None
    handoffs: list[HandoffCountOut]
    p50_latency_ms: int
    p95_latency_ms: int
    failures: int
    cost_brl: float
    cost_per_run: float


class ReceptionQualityOut(CamelModel):
    runs: int
    greeted: int
    handoffs: list[HandoffCountOut]
    cost_brl: float


class AgentsQualityOut(CamelModel):
    period: Period
    generated_at: UtcDatetime
    version: int
    runs: int
    cost_brl: float
    min_runs: int
    agents: list[AgentQualityOut]
    reception: ReceptionQualityOut

    @classmethod
    def of(cls, q: AgentsQuality) -> AgentsQualityOut:
        return cls(
            period=q.period,
            generated_at=q.generated_at,
            version=q.version,
            runs=q.runs,
            cost_brl=float(q.cost_brl),
            min_runs=q.min_runs,
            agents=[
                AgentQualityOut(
                    id=a.id,
                    name=a.name,
                    live=a.live,
                    runs=a.runs,
                    previous_runs=a.previous_runs,
                    conversations=a.conversations,
                    resolution_rate=a.resolution_rate,
                    previous_resolution_rate=a.previous_resolution_rate,
                    handoffs=_counts(a.handoffs),
                    p50_latency_ms=a.p50_latency_ms,
                    p95_latency_ms=a.p95_latency_ms,
                    failures=a.failures,
                    cost_brl=float(a.cost_brl),
                    cost_per_run=float(a.cost_per_run),
                )
                for a in q.agents
            ],
            reception=ReceptionQualityOut(
                runs=q.reception.runs,
                greeted=q.reception.greeted,
                handoffs=_counts(q.reception.handoffs),
                cost_brl=float(q.reception.cost_brl),
            ),
        )


@router.get("/agents")
async def agents_quality(
    actor: ActorDep, container: ContainerDep, period: Period = Period.LAST_7_DAYS
) -> AgentsQualityOut:
    """Qualidade e custo de cada assistente no período (`agents:manage`)."""
    return AgentsQualityOut.of(await container.reports.agents_quality(actor, period))


# ---------- números de cada versão, no histórico ----------


class VersionQualityOut(CamelModel):
    version: int
    runs: int
    resolution_rate: float
    handoffs: list[HandoffCountOut]
    p50_latency_ms: int
    p95_latency_ms: int
    failures: int
    cost_brl: float
    cost_per_run: float
    enough: bool
    resolution_change: float | None

    @classmethod
    def of(cls, v: VersionQuality) -> VersionQualityOut:
        return cls(
            version=v.version,
            runs=v.runs,
            resolution_rate=v.resolution_rate,
            handoffs=_counts(v.handoffs),
            p50_latency_ms=v.p50_latency_ms,
            p95_latency_ms=v.p95_latency_ms,
            failures=v.failures,
            cost_brl=float(v.cost_brl),
            cost_per_run=float(v.cost_per_run),
            enough=v.enough,
            resolution_change=v.resolution_change,
        )


@router.get("/versions")
async def versions_quality(actor: ActorDep, container: ContainerDep) -> list[VersionQualityOut]:
    """Como cada versão publicada se saiu no ar (`agents:manage`)."""
    return [VersionQualityOut.of(v) for v in await container.reports.versions_quality(actor)]


# ---------- avisos ----------


def _money(value: Decimal | None) -> float | None:
    return float(value) if value is not None else None


class AlertOut(CamelModel):
    code: str
    severity: str
    id: str
    count: int | None
    total: int | None
    p95_latency_ms: int | None
    version: int | None
    previous_version: int | None
    change_pts: float | None
    spent_brl: float | None
    limit_brl: float | None
    projected_brl: float | None
    on_limit: str | None

    @classmethod
    def of(cls, a: Alert) -> AlertOut:
        return cls(
            code=a.code,
            severity=a.severity,
            id=a.id,
            count=a.count,
            total=a.total,
            p95_latency_ms=a.p95_latency_ms,
            version=a.version,
            previous_version=a.previous_version,
            change_pts=a.change_pts,
            spent_brl=_money(a.spent_brl),
            limit_brl=_money(a.limit_brl),
            projected_brl=_money(a.projected_brl),
            on_limit=a.on_limit,
        )


@router.get("/alerts")
async def alerts(actor: ActorDep, container: ContainerDep) -> list[AlertOut]:
    """Avisos do momento (`agents:manage` vê os de funcionamento; `usage:view`, os de orçamento)."""
    return [AlertOut.of(a) for a in await container.reports.alerts(actor)]
