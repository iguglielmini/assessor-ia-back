"""Persistência dos agentes com SQLAlchemy (configuração em JSONB)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from types import TracebackType
from typing import Any, Self

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from assessoria.modules.agents.domain.models import (
    AgentRun,
    Fallback,
    HandoffRules,
    Publication,
    PublishedSpecialist,
    RouterConfig,
    Specialist,
    SpecialistDraft,
)
from assessoria.shared.domain.errors import Conflict

from .tables import AgentPublicationRow, AgentRouterDraftRow, AgentRunRow, AgentSpecialistRow


def router_to_json(c: RouterConfig) -> dict[str, Any]:
    r = c.handoff_rules
    return {
        "guidelines": c.guidelines,
        "fallback": c.fallback.value,
        "confidenceThreshold": c.confidence_threshold,
        "maxIntentsPerMessage": c.max_intents_per_message,
        "handoffRules": {
            "noAnswer": r.no_answer,
            "customerAsks": r.customer_asks,
            "misunderstandings": r.misunderstandings,
            "toolFailure": r.tool_failure,
            "alwaysHuman": list(r.always_human),
        },
        "reviewAnswers": c.review_answers,
    }


def router_from_json(d: dict[str, Any]) -> RouterConfig:
    r = d["handoffRules"]
    return RouterConfig(
        guidelines=d["guidelines"],
        fallback=Fallback(d["fallback"]),
        confidence_threshold=float(d["confidenceThreshold"]),
        max_intents_per_message=int(d["maxIntentsPerMessage"]),
        handoff_rules=HandoffRules(
            bool(r["noAnswer"]),
            bool(r["customerAsks"]),
            int(r["misunderstandings"]),
            bool(r["toolFailure"]),
            # Rascunhos e versões de antes das regras de encaminhamento: nenhuma.
            tuple(str(x) for x in r.get("alwaysHuman", [])),
        ),
        # Rascunhos e versões de antes da revisão: ligada, como o padrão.
        review_answers=bool(d.get("reviewAnswers", True)),
    )


def draft_to_json(d: SpecialistDraft) -> dict[str, Any]:
    return {
        "name": d.name,
        "intent": d.intent,
        "examples": list(d.examples),
        "instructions": d.instructions,
        "baseIds": list(d.base_ids),
        "canHandoff": d.can_handoff,
        "active": d.active,
    }


def draft_from_json(d: dict[str, Any]) -> SpecialistDraft:
    return SpecialistDraft(
        name=d["name"],
        intent=d["intent"],
        examples=tuple(d["examples"]),
        instructions=d["instructions"],
        base_ids=tuple(d["baseIds"]),
        can_handoff=bool(d["canHandoff"]),
        active=bool(d["active"]),
    )


class SqlRouterDraftRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def get(self, company_id: str) -> RouterConfig | None:
        row = await self._db.get(AgentRouterDraftRow, company_id, populate_existing=True)
        return router_from_json(row.config) if row else None

    async def save(self, company_id: str, config: RouterConfig, at: datetime) -> None:
        stmt = insert(AgentRouterDraftRow).values(company_id=company_id, config=router_to_json(config), updated_at=at)
        await self._db.execute(
            stmt.on_conflict_do_update(
                index_elements=["company_id"],
                set_={"config": stmt.excluded.config, "updated_at": stmt.excluded.updated_at},
            )
        )


class SqlSpecialistRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def list(self, company_id: str) -> Sequence[Specialist]:
        rows = await self._db.scalars(
            select(AgentSpecialistRow)
            .where(AgentSpecialistRow.company_id == company_id)
            .order_by(AgentSpecialistRow.created_at, AgentSpecialistRow.id)
            .execution_options(populate_existing=True)
        )
        return [_specialist(r) for r in rows]

    async def get(self, specialist_id: str) -> Specialist | None:
        row = await self._db.get(AgentSpecialistRow, specialist_id, populate_existing=True)
        return _specialist(row) if row else None

    async def add(self, specialist: Specialist) -> None:
        self._db.add(
            AgentSpecialistRow(
                id=specialist.id,
                company_id=specialist.company_id,
                draft=draft_to_json(specialist.draft),
                created_at=specialist.updated_at,
                updated_at=specialist.updated_at,
                removed_at=specialist.removed_at,
            )
        )
        await self._db.flush()

    async def save(self, specialist: Specialist) -> None:
        await self._db.execute(
            update(AgentSpecialistRow)
            .where(AgentSpecialistRow.id == specialist.id)
            .values(
                draft=draft_to_json(specialist.draft),
                updated_at=specialist.updated_at,
                removed_at=specialist.removed_at,
            )
        )

    async def delete(self, specialist_id: str) -> None:
        await self._db.execute(delete(AgentSpecialistRow).where(AgentSpecialistRow.id == specialist_id))


def _specialist(row: AgentSpecialistRow) -> Specialist:
    return Specialist(row.id, row.company_id, draft_from_json(row.draft), row.updated_at, row.removed_at)


class SqlPublicationRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def latest(self, company_id: str) -> Publication | None:
        row = await self._db.scalar(
            select(AgentPublicationRow)
            .where(AgentPublicationRow.company_id == company_id)
            .order_by(AgentPublicationRow.version.desc())
            .limit(1)
        )
        return _publication(row) if row else None

    async def get(self, company_id: str, version: int) -> Publication | None:
        row = await self._db.get(AgentPublicationRow, (company_id, version))
        return _publication(row) if row else None

    async def list(self, company_id: str) -> Sequence[Publication]:
        rows = await self._db.scalars(
            select(AgentPublicationRow)
            .where(AgentPublicationRow.company_id == company_id)
            .order_by(AgentPublicationRow.version.desc())
        )
        return [_publication(r) for r in rows]

    async def add(self, publication: Publication) -> None:
        self._db.add(
            AgentPublicationRow(
                company_id=publication.company_id,
                version=publication.version,
                published_at=publication.published_at,
                published_by=publication.published_by,
                snapshot={
                    "router": router_to_json(publication.router),
                    "specialists": [{"id": s.id, "draft": draft_to_json(s.draft)} for s in publication.specialists],
                },
            )
        )
        try:
            await self._db.flush()
        except IntegrityError:
            # Mesma (empresa, versão): outra pessoa publicou entre a leitura da última versão e esta gravação.
            raise Conflict(
                "Outra pessoa colocou os agentes no ar agora há pouco. Recarregue a tela e confira antes de publicar.",
                code="publish_conflict",
            ) from None


def _publication(row: AgentPublicationRow) -> Publication:
    snapshot = row.snapshot
    return Publication(
        company_id=row.company_id,
        version=row.version,
        published_at=row.published_at,
        published_by=row.published_by,
        router=router_from_json(snapshot["router"]),
        specialists=tuple(PublishedSpecialist(s["id"], draft_from_json(s["draft"])) for s in snapshot["specialists"]),
    )


class SqlRunRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def add(self, run: AgentRun) -> None:
        self._db.add(
            AgentRunRow(
                id=run.id,
                company_id=run.company_id,
                conversation_id=run.conversation_id,
                version=run.version,
                is_test=run.is_test,
                outcome=run.outcome.value,
                handoff=run.handoff.value if run.handoff else None,
                intents=[
                    {
                        "agentId": i.agent_id,
                        "agentName": i.agent_name,
                        "confidence": i.confidence,
                        "selected": i.selected,
                    }
                    for i in run.intents
                ],
                steps=run.steps,
                latency_ms=run.latency_ms,
                error=run.error,
                cited_documents=list(run.cited_documents),
                created_at=run.created_at,
            )
        )


class SqlAgentsUnitOfWork:
    routers: SqlRouterDraftRepository
    specialists: SqlSpecialistRepository
    publications: SqlPublicationRepository
    runs: SqlRunRepository

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = session_factory

    async def __aenter__(self) -> Self:
        self._db = self._factory()
        self.routers = SqlRouterDraftRepository(self._db)
        self.specialists = SqlSpecialistRepository(self._db)
        self.publications = SqlPublicationRepository(self._db)
        self.runs = SqlRunRepository(self._db)
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self._db.rollback()
        await self._db.close()

    async def commit(self) -> None:
        await self._db.commit()
