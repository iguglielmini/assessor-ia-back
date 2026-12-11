"""Contratos HTTP dos agentes. Mesmos campos de `src/features/agents/types.ts` no front."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from assessoria.modules.agents.application.ports import TurnLine
from assessoria.modules.agents.application.service import (
    AgentsConfigView,
    SimulatorVersion,
    SpecialistView,
    TestReply,
    VersionSummary,
)
from assessoria.modules.agents.domain.models import (
    Fallback,
    HandoffRules,
    Outcome,
    Publication,
    PublishState,
    RouterConfig,
    SpecialistDraft,
)
from assessoria.shared.infrastructure.http.schemas import CamelModel, UtcDatetime


class HandoffRulesIO(CamelModel):
    no_answer: bool
    customer_asks: bool
    misunderstandings: int = Field(ge=0, le=5)
    tool_failure: bool
    #: Regras de encaminhamento (quando uma pessoa assume direto). Sem o campo (front de antes da fatia
    #: 2.1), o que está salvo fica como está; lista vazia apaga. Os limites com mensagem ficam no domínio.
    always_human: list[str] | None = Field(default=None, max_length=50)


class RouterConfigIn(CamelModel):
    guidelines: str = Field(max_length=8000)
    fallback: Fallback
    confidence_threshold: float = Field(ge=0.3, le=0.95)
    max_intents_per_message: int = Field(ge=1, le=3)
    handoff_rules: HandoffRulesIO
    #: Revisão das respostas pelas regras de conduta. Sem o campo (front antigo), fica ligada.
    review_answers: bool = True

    def to_domain(self) -> RouterConfig:
        r = self.handoff_rules
        return RouterConfig(
            guidelines=self.guidelines,
            fallback=self.fallback,
            confidence_threshold=self.confidence_threshold,
            max_intents_per_message=self.max_intents_per_message,
            handoff_rules=HandoffRules(
                r.no_answer, r.customer_asks, r.misunderstandings, r.tool_failure, tuple(r.always_human or ())
            ),
            review_answers=self.review_answers,
        )


class RouterOut(RouterConfigIn):
    state: PublishState

    @classmethod
    def of(cls, config: RouterConfig, state: PublishState) -> RouterOut:
        r = config.handoff_rules
        return cls(
            guidelines=config.guidelines,
            fallback=config.fallback,
            confidence_threshold=config.confidence_threshold,
            max_intents_per_message=config.max_intents_per_message,
            handoff_rules=HandoffRulesIO(
                no_answer=r.no_answer,
                customer_asks=r.customer_asks,
                misunderstandings=r.misunderstandings,
                tool_failure=r.tool_failure,
                always_human=list(r.always_human),
            ),
            review_answers=config.review_answers,
            state=state,
        )


class SpecialistDraftIn(CamelModel):
    # Limites largos aqui só para barrar corpo gigante; as regras finas (com mensagem) ficam no domínio.
    name: str = Field(max_length=200)
    intent: str = Field(max_length=1000)
    examples: list[str] = Field(max_length=50)
    instructions: str = Field(max_length=8000)
    base_ids: list[str] = Field(max_length=50)
    can_handoff: bool
    active: bool

    def to_domain(self) -> SpecialistDraft:
        return SpecialistDraft(
            name=self.name,
            intent=self.intent,
            examples=tuple(self.examples),
            instructions=self.instructions,
            base_ids=tuple(self.base_ids),
            can_handoff=self.can_handoff,
            active=self.active,
        )


class SpecialistOut(CamelModel):
    id: str
    name: str
    intent: str
    examples: list[str]
    instructions: str
    base_ids: list[str]
    can_handoff: bool
    active: bool
    state: PublishState
    updated_at: UtcDatetime

    @classmethod
    def of(cls, view: SpecialistView) -> SpecialistOut:
        s, d = view.specialist, view.specialist.draft
        return cls(
            id=s.id,
            name=d.name,
            intent=d.intent,
            examples=list(d.examples),
            instructions=d.instructions,
            base_ids=list(d.base_ids),
            can_handoff=d.can_handoff,
            active=d.active,
            state=view.state,
            updated_at=s.updated_at,
        )


class AgentsConfigOut(CamelModel):
    router: RouterOut
    specialists: list[SpecialistOut]
    published_version: int
    published_at: UtcDatetime | None
    published_by: str | None
    pending_changes: int

    @classmethod
    def of(cls, view: AgentsConfigView) -> AgentsConfigOut:
        return cls(
            router=RouterOut.of(view.router, view.router_state),
            specialists=[SpecialistOut.of(s) for s in view.specialists],
            published_version=view.published_version,
            published_at=view.published_at,
            published_by=view.published_by,
            pending_changes=view.pending_changes,
        )


class VersionChangesOut(CamelModel):
    added: list[str]
    changed: list[str]
    removed: list[str]
    router_changed: bool


class VersionSummaryOut(CamelModel):
    """Uma linha do histórico de publicações (decisão 0022)."""

    version: int
    published_at: UtcDatetime
    published_by: str
    changes: VersionChangesOut
    current: bool

    @classmethod
    def of(cls, summary: VersionSummary) -> VersionSummaryOut:
        c = summary.changes
        return cls(
            version=summary.version,
            published_at=summary.published_at,
            published_by=summary.published_by,
            changes=VersionChangesOut(
                added=list(c.added), changed=list(c.changed), removed=list(c.removed), router_changed=c.router_changed
            ),
            current=summary.current,
        )


class PublishedSpecialistOut(SpecialistDraftIn):
    id: str


class VersionOut(CamelModel):
    """Uma publicação inteira: a Recepção e os assistentes como estavam no ar naquela versão."""

    version: int
    published_at: UtcDatetime
    published_by: str
    router: RouterConfigIn
    specialists: list[PublishedSpecialistOut]

    @classmethod
    def of(cls, publication: Publication) -> VersionOut:
        router = RouterOut.of(publication.router, PublishState.PUBLISHED)
        return cls(
            version=publication.version,
            published_at=publication.published_at,
            published_by=publication.published_by,
            router=RouterConfigIn.model_validate(router.model_dump(exclude={"state"})),
            specialists=[
                PublishedSpecialistOut(
                    id=s.id,
                    name=s.draft.name,
                    intent=s.draft.intent,
                    examples=list(s.draft.examples),
                    instructions=s.draft.instructions,
                    base_ids=list(s.draft.base_ids),
                    can_handoff=s.draft.can_handoff,
                    active=s.draft.active,
                )
                for s in publication.specialists
            ],
        )


class SuggestIn(CamelModel):
    name: str = Field(default="", max_length=200)
    base_ids: list[str] = Field(max_length=50)


class SuggestOut(CamelModel):
    intent: str
    examples: list[str]


class TestMessageIn(CamelModel):
    role: Literal["customer", "assistant"]
    text: str = Field(max_length=8000)


class SimulatorIn(CamelModel):
    version: SimulatorVersion
    history: list[TestMessageIn] = Field(max_length=100)
    text: str = Field(max_length=8000)

    def lines(self) -> list[TurnLine]:
        return [TurnLine(m.role, m.text) for m in self.history]


class SourceOut(CamelModel):
    title: str
    base_name: str


class PartOut(CamelModel):
    agent_id: str | None
    agent_name: str
    text: str
    sources: list[SourceOut]


class IntentOut(CamelModel):
    agent_id: str
    agent_name: str
    confidence: float
    selected: bool


class TraceOut(CamelModel):
    intents: list[IntentOut]
    outcome: Outcome
    handoff_reason: str | None
    steps: int
    latency_ms: int


class TestReplyOut(CamelModel):
    parts: list[PartOut]
    trace: TraceOut

    @classmethod
    def of(cls, reply: TestReply) -> TestReplyOut:
        r = reply.result
        return cls(
            parts=[
                PartOut(
                    agent_id=p.agent_id,
                    agent_name=p.agent_name,
                    text=p.text,
                    sources=[SourceOut(title=s.title, base_name=s.base_name) for s in p.sources],
                )
                for p in r.parts
            ],
            trace=TraceOut(
                intents=[
                    IntentOut(
                        agent_id=i.agent_id, agent_name=i.agent_name, confidence=i.confidence, selected=i.selected
                    )
                    for i in r.intents
                ],
                outcome=r.outcome,
                handoff_reason=r.handoff_label,
                steps=r.steps,
                latency_ms=reply.latency_ms,
            ),
        )
