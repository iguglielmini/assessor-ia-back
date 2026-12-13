"""Leitura do Painel direto nas tabelas dos outros módulos (só consultas, nada é gravado).

O texto das mensagens continua cifrado: para "perguntas sem resposta", a leitura passa pelo
repositório de conversas, que decifra (e o serviço redige antes de mostrar).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from assessoria.modules.agents.adapters.outbound.persistence.tables import AgentPublicationRow, AgentRunRow
from assessoria.modules.ai.adapters.outbound.persistence.tables import AiBudgetRow, LlmUsageRow
from assessoria.modules.conversations.adapters.outbound.persistence.tables import (
    ConversationRow,
    HandoffRow,
    MessageRow,
)
from assessoria.modules.conversations.application.ports import ConversationUnitOfWorkFactory
from assessoria.modules.conversations.domain.models import Author
from assessoria.modules.knowledge.adapters.outbound.persistence.tables import DocumentRow, KnowledgeBaseRow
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


class SqlReportsReader:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], conversations: ConversationUnitOfWorkFactory
    ) -> None:
        self._sessions = sessions
        self._conversations = conversations

    async def conversations(self, company_id: str, start: datetime, end: datetime) -> Sequence[ConversationFact]:
        handed = exists().where(HandoffRow.conversation_id == ConversationRow.id)
        async with self._sessions() as db:
            rows = await db.execute(
                select(ConversationRow.id, ConversationRow.channel, ConversationRow.created_at, handed).where(
                    ConversationRow.company_id == company_id,
                    ConversationRow.created_at >= start,
                    ConversationRow.created_at < end,
                )
            )
            return [ConversationFact(i, channel, at, bool(h)) for i, channel, at, h in rows.all()]

    async def open_conversations(self, company_id: str) -> Sequence[OpenConversation]:
        latest = (
            select(func.max(HandoffRow.at))
            .where(HandoffRow.conversation_id == ConversationRow.id)
            .correlate(ConversationRow)
            .scalar_subquery()
        )
        async with self._sessions() as db:
            rows = await db.execute(
                select(ConversationRow.mode, latest).where(
                    ConversationRow.company_id == company_id, ConversationRow.mode != "closed"
                )
            )
            return [OpenConversation(mode, since) for mode, since in rows.all()]

    async def handoffs(self, company_id: str, start: datetime, end: datetime) -> Sequence[HandoffFact]:
        async with self._sessions() as db:
            rows = await db.scalars(
                select(HandoffRow).where(
                    HandoffRow.company_id == company_id, HandoffRow.at >= start, HandoffRow.at < end
                )
            )
            return [HandoffFact(r.conversation_id, r.reason, r.origin, r.at, r.taken_at) for r in rows]

    async def runs(self, company_id: str, start: datetime, end: datetime) -> Sequence[RunFact]:
        async with self._sessions() as db:
            rows = await db.scalars(
                select(AgentRunRow).where(
                    AgentRunRow.company_id == company_id,
                    AgentRunRow.is_test.is_(False),
                    AgentRunRow.created_at >= start,
                    AgentRunRow.created_at < end,
                )
            )
            return [
                RunFact(
                    conversation_id=r.conversation_id,
                    created_at=r.created_at,
                    latency_ms=r.latency_ms,
                    # Cumprimento respondido pela Recepção também é atendimento resolvido pelo robô.
                    answered=r.outcome in ("answered", "greeted"),
                    failed=r.error is not None,
                    agents=tuple(i["agentId"] for i in r.intents if i.get("selected")),
                    cited_documents=tuple(r.cited_documents or ()),
                    outcome=r.outcome,
                    handoff=r.handoff,
                    agent_names=tuple(i["agentName"] for i in r.intents if i.get("selected")),
                )
                for r in rows
            ]

    async def tokens_by_agent(self, company_id: str, start: datetime, end: datetime) -> dict[str, int]:
        async with self._sessions() as db:
            rows = await db.execute(
                select(LlmUsageRow.agent_id, func.sum(LlmUsageRow.input_tokens + LlmUsageRow.output_tokens))
                .where(
                    LlmUsageRow.company_id == company_id,
                    LlmUsageRow.agent_id.is_not(None),
                    LlmUsageRow.created_at >= start,
                    LlmUsageRow.created_at < end,
                )
                .group_by(LlmUsageRow.agent_id)
            )
            return {agent: int(total or 0) for agent, total in rows.all() if agent}

    async def published_agents(self, company_id: str) -> tuple[int, Sequence[PublishedAgent]]:
        async with self._sessions() as db:
            row = await db.scalar(
                select(AgentPublicationRow)
                .where(AgentPublicationRow.company_id == company_id)
                .order_by(AgentPublicationRow.version.desc())
                .limit(1)
            )
        if row is None:
            return 0, []
        active = [s for s in row.snapshot["specialists"] if s["draft"]["active"]]
        return row.version, [PublishedAgent(s["id"], s["draft"]["name"]) for s in active]

    async def documents(self, ids: Sequence[str]) -> dict[str, DocumentRef]:
        if not ids:
            return {}
        async with self._sessions() as db:
            rows = await db.execute(
                select(DocumentRow.id, DocumentRow.title, KnowledgeBaseRow.name, KnowledgeBaseRow.id)
                .join(KnowledgeBaseRow, KnowledgeBaseRow.id == DocumentRow.base_id)
                .where(DocumentRow.id.in_(list(ids)))
            )
            return {i: DocumentRef(title, base, base_id) for i, title, base, base_id in rows.all()}

    async def cost_by_agent(self, company_id: str, start: datetime, end: datetime) -> dict[str | None, Decimal]:
        async with self._sessions() as db:
            rows = await db.execute(
                select(LlmUsageRow.agent_id, func.sum(LlmUsageRow.cost_brl))
                .join(AgentRunRow, AgentRunRow.id == LlmUsageRow.run_id)
                .where(
                    LlmUsageRow.company_id == company_id,
                    AgentRunRow.is_test.is_(False),
                    LlmUsageRow.created_at >= start,
                    LlmUsageRow.created_at < end,
                )
                .group_by(LlmUsageRow.agent_id)
            )
            return {agent: Decimal(total or 0) for agent, total in rows.all()}

    async def recent_activity(self, company_id: str, since: datetime) -> RecentActivity:
        async with self._sessions() as db:
            runs, failures, p95 = (
                await db.execute(
                    select(
                        func.count(),
                        func.count().filter(AgentRunRow.error.is_not(None)),
                        func.percentile_disc(0.95).within_group(AgentRunRow.latency_ms),
                    ).where(
                        AgentRunRow.company_id == company_id,
                        AgentRunRow.is_test.is_(False),
                        AgentRunRow.created_at >= since,
                    )
                )
            ).one()
            calls, fallbacks = (
                await db.execute(
                    select(func.count(), func.count().filter(LlmUsageRow.is_fallback.is_(True))).where(
                        LlmUsageRow.company_id == company_id, LlmUsageRow.created_at >= since
                    )
                )
            ).one()
        return RecentActivity(runs, failures, int(p95 or 0), calls, fallbacks)

    async def blocked_attempts(self, company_id: str, since: datetime) -> tuple[int, str | None]:
        where = (
            AgentRunRow.company_id == company_id,
            AgentRunRow.is_test.is_(False),
            AgentRunRow.created_at >= since,
            AgentRunRow.handoff.in_(BLOCKED_HANDOFFS),
        )
        async with self._sessions() as db:
            count = await db.scalar(select(func.count()).where(*where)) or 0
            latest = await db.scalar(
                select(AgentRunRow.id).where(*where).order_by(AgentRunRow.created_at.desc()).limit(1)
            )
        return count, latest

    async def suspicious_documents(self, company_id: str) -> tuple[int, int, str | None]:
        where = (DocumentRow.company_id == company_id, DocumentRow.active.is_(True), DocumentRow.suspicious_chunks > 0)
        async with self._sessions() as db:
            documents, chunks = (
                await db.execute(
                    select(func.count(), func.coalesce(func.sum(DocumentRow.suspicious_chunks), 0)).where(*where)
                )
            ).one()
            latest = await db.scalar(
                select(DocumentRow.id).where(*where).order_by(DocumentRow.updated_at.desc()).limit(1)
            )
        return documents, int(chunks), latest

    async def budget(self, company_id: str, month_start: datetime, recent_start: datetime) -> BudgetFact:
        async with self._sessions() as db:
            row = await db.get(AiBudgetRow, company_id)
            # Como a tela de IA: só chamadas que deram certo contam como gasto.
            month, recent = (
                await db.execute(
                    select(
                        func.coalesce(func.sum(LlmUsageRow.cost_brl), 0),
                        func.coalesce(func.sum(LlmUsageRow.cost_brl).filter(LlmUsageRow.created_at >= recent_start), 0),
                    ).where(
                        LlmUsageRow.company_id == company_id,
                        LlmUsageRow.error.is_(None),
                        LlmUsageRow.created_at >= month_start,
                    )
                )
            ).one()
        return BudgetFact(
            monthly_limit=row.monthly_limit if row else None,
            on_limit=row.on_limit if row else "alert",
            month_spent=Decimal(month),
            recent_spent=Decimal(recent),
        )

    async def version_facts(self, company_id: str) -> Sequence[VersionFact]:
        real = (
            AgentRunRow.company_id == company_id,
            AgentRunRow.is_test.is_(False),
            AgentRunRow.version.is_not(None),
        )
        async with self._sessions() as db:
            stats = await db.execute(
                select(
                    AgentRunRow.version,
                    func.count(),
                    func.count().filter(AgentRunRow.outcome == "handoff"),
                    func.count().filter(AgentRunRow.error.is_not(None)),
                    # percentile_disc = posto mais próximo, o mesmo cálculo de `percentile` no serviço.
                    func.percentile_disc(0.5).within_group(AgentRunRow.latency_ms),
                    func.percentile_disc(0.95).within_group(AgentRunRow.latency_ms),
                )
                .where(*real)
                .group_by(AgentRunRow.version)
            )
            reasons = await db.execute(
                select(AgentRunRow.version, AgentRunRow.handoff, func.count())
                .where(*real, AgentRunRow.outcome == "handoff", AgentRunRow.handoff.is_not(None))
                .group_by(AgentRunRow.version, AgentRunRow.handoff)
            )
            costs = await db.execute(
                select(AgentRunRow.version, func.sum(LlmUsageRow.cost_brl))
                .join(AgentRunRow, AgentRunRow.id == LlmUsageRow.run_id)
                .where(*real, LlmUsageRow.company_id == company_id)
                .group_by(AgentRunRow.version)
            )
            by_reason: dict[int, dict[str, int]] = {}
            for version, reason, count in reasons.all():
                by_reason.setdefault(int(version or 0), {})[str(reason)] = count
            cost = {int(version or 0): Decimal(total or 0) for version, total in costs.all()}
            return [
                VersionFact(
                    version=int(version or 0),
                    runs=runs,
                    handoffs=handoffs,
                    failures=failures,
                    p50_latency_ms=int(p50 or 0),
                    p95_latency_ms=int(p95 or 0),
                    cost_brl=cost.get(int(version or 0), Decimal(0)),
                    handoff_reasons=by_reason.get(int(version or 0), {}),
                )
                for version, runs, handoffs, failures, p50, p95 in stats.all()
            ]

    async def conversation_runs(self, company_id: str, conversation_id: str) -> Sequence[RunDetail] | None:
        async with self._sessions() as db:
            mine = await db.scalar(
                select(ConversationRow.id).where(
                    ConversationRow.id == conversation_id, ConversationRow.company_id == company_id
                )
            )
            if mine is None:
                return None
            run_ids = list(
                await db.scalars(
                    select(MessageRow.run_id).where(
                        MessageRow.conversation_id == conversation_id,
                        MessageRow.company_id == company_id,
                        MessageRow.run_id.is_not(None),
                    )
                )
            )
            if not run_ids:
                return []
            runs = await db.scalars(
                select(AgentRunRow)
                .where(AgentRunRow.company_id == company_id, AgentRunRow.id.in_(run_ids))
                .order_by(AgentRunRow.created_at)
            )
            usage = await db.scalars(
                select(LlmUsageRow)
                .where(LlmUsageRow.company_id == company_id, LlmUsageRow.run_id.in_(run_ids))
                .order_by(LlmUsageRow.created_at)
            )
            calls: dict[str, list[CallFact]] = {}
            for u in usage:
                calls.setdefault(u.run_id or "", []).append(
                    CallFact(
                        stage=u.stage,
                        prompt=u.prompt,
                        agent_id=u.agent_id,
                        provider=u.provider,
                        model_id=u.model_id,
                        input_tokens=u.input_tokens,
                        output_tokens=u.output_tokens,
                        latency_ms=u.latency_ms,
                        cost_brl=u.cost_brl,
                        is_fallback=u.is_fallback,
                        error=u.error,
                        created_at=u.created_at,
                    )
                )
            return [
                RunDetail(
                    id=r.id,
                    created_at=r.created_at,
                    version=r.version,
                    outcome=r.outcome,
                    handoff=r.handoff,
                    intents=tuple(
                        IntentFact(i["agentId"], i["agentName"], float(i["confidence"]), bool(i["selected"]))
                        for i in r.intents
                    ),
                    steps=r.steps,
                    latency_ms=r.latency_ms,
                    error=r.error,
                    cited_documents=tuple(r.cited_documents or ()),
                    calls=tuple(calls.get(r.id, ())),
                )
                for r in runs
            ]

    async def unanswered(self, company_id: str, start: datetime, end: datetime) -> Sequence[Question]:
        async with self._sessions() as db:
            rows = await db.execute(
                select(HandoffRow.conversation_id, HandoffRow.at).where(
                    HandoffRow.company_id == company_id,
                    HandoffRow.origin == "auto",
                    HandoffRow.reason == "no_answer",
                    HandoffRow.at >= start,
                    HandoffRow.at < end,
                )
            )
            handoffs = rows.all()
        questions = []
        async with self._conversations() as uow:
            for conversation_id, at in handoffs:
                asked = [
                    m
                    for m in await uow.messages.thread(conversation_id)
                    # O marcador de arquivo (decisão 0017) não é pergunta.
                    if m.author is Author.CUSTOMER and not m.is_marker and m.created_at <= at
                ]
                if asked:
                    questions.append(Question(asked[-1].text, at))
        return questions
