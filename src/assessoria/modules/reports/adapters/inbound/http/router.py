"""Rotas do Painel. Contratos de `src/features/reports/types.ts` no front."""

from __future__ import annotations

from fastapi import APIRouter

from assessoria.modules.identity.adapters.inbound.http.dependencies import ActorDep, ContainerDep
from assessoria.modules.reports.application.service import Live, Metric, Overview, Period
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
