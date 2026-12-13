"""Casos de uso dos agentes: a tela de Agentes, o simulador e a resposta no atendimento.

- Configurar e colocar no ar: `agents:manage` (administrador e gerente).
- Simulador: `agents:test` (todos). Roda o mesmo grafo do atendimento, no rascunho ou no publicado.
- Atendimento (`answer`): só a versão publicada. Sem nada publicado, passa para a equipe.

Privacidade: o simulador redige a conversa de teste antes do modelo, como o atendimento, e desfaz
os marcadores na resposta. As execuções ficam em `agent_runs`, sem texto.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from assessoria.modules.identity.domain.models import Actor
from assessoria.shared.domain.errors import Conflict, Forbidden, InvalidInput, NotFound
from assessoria.shared.domain.ids import new_id
from assessoria.shared.domain.injection import detect, leaks, shingles
from assessoria.shared.domain.memory import NO_UPDATE, ConversationState, StateUpdate
from assessoria.shared.domain.permissions import Permission
from assessoria.shared.domain.ports import Clock
from assessoria.shared.domain.privacy import PiiRedactor
from assessoria.shared.domain.prompts import PROMPTS
from assessoria.shared.domain.telemetry import NoTelemetry, RunOutcome, RunStart, Telemetry

from ..domain.models import (
    DEFAULT_ROUTER,
    AgentRun,
    HandoffKind,
    Outcome,
    Publication,
    PublishedSpecialist,
    PublishState,
    RouterConfig,
    Specialist,
    SpecialistDraft,
    VersionChanges,
    changes_between,
    state_of,
)
from .playbook import RECEPTION
from .ports import (
    AgentsUnitOfWork,
    AgentsUnitOfWorkFactory,
    AssistantIntro,
    KnowledgeDirectory,
    Orchestrator,
    Part,
    RunContext,
    RunResult,
    Team,
    TeamMember,
    Turn,
    TurnLine,
)

MAX_TEST_HISTORY = 40
MAX_TEST_TEXT = 4000
NOTHING_PUBLISHED_TEXT = "Vou chamar alguém da equipe para te ajudar. Já te respondem por aqui."
#: O que o cliente recebe quando a mensagem dele ou a resposta do modelo é barrada (decisão 0025).
#: Neutra de propósito: não acusa o cliente nem explica o que foi detectado.
BLOCKED_TEXT = (
    "Não consigo seguir com esse pedido por aqui. Vou chamar alguém da equipe para continuar o seu atendimento."
)
LEAK_LABEL = "Resposta barrada: ela repetia as instruções internas do assistente"
#: Moldes cujo texto fixo não pode aparecer numa resposta ao cliente.
_GUARDED_PROMPTS = ("recepcao", "assistente", "junta", "revisao", "busca")
_INSTRUCTIONS: frozenset[tuple[str, ...]] | None = None

log = logging.getLogger(__name__)


def _instructions() -> frozenset[tuple[str, ...]]:
    """As sequências de palavras das instruções fixas, calculadas uma vez."""
    global _INSTRUCTIONS
    if _INSTRUCTIONS is None:
        _INSTRUCTIONS = shingles(PROMPTS.systems(*_GUARDED_PROMPTS))
    return _INSTRUCTIONS


class SimulatorVersion(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"


@dataclass(frozen=True, slots=True)
class SpecialistView:
    specialist: Specialist
    state: PublishState


@dataclass(frozen=True, slots=True)
class AgentsConfigView:
    router: RouterConfig
    router_state: PublishState
    specialists: list[SpecialistView]
    published_version: int
    published_at: datetime | None
    published_by: str | None

    @property
    def pending_changes(self) -> int:
        changed = sum(1 for s in self.specialists if s.state is not PublishState.PUBLISHED)
        return changed + (0 if self.router_state is PublishState.PUBLISHED else 1)


@dataclass(frozen=True, slots=True)
class VersionSummary:
    """Uma publicação na lista do histórico: quem, quando e o que mudou em relação à anterior."""

    version: int
    published_at: datetime
    published_by: str
    changes: VersionChanges
    current: bool


@dataclass(frozen=True, slots=True)
class TestReply:
    result: RunResult
    latency_ms: int


@dataclass(frozen=True, slots=True)
class AgentAnswer:
    """A resposta do atendimento automático para uma conversa."""

    text: str
    label: str
    handoff: HandoffKind | None
    handoff_label: str | None
    #: O que a execução aprendeu para o estado da conversa (ainda redigido: quem grava desfaz os marcadores).
    memory: StateUpdate = NO_UPDATE
    #: O atendimento gravado em `agent_runs`. None quando nenhum agente está no ar.
    run_id: str | None = None


class AgentsService:
    def __init__(
        self,
        uow: AgentsUnitOfWorkFactory,
        orchestrator: Orchestrator,
        redactor: PiiRedactor,
        clock: Clock,
        directory: KnowledgeDirectory | None = None,
        intro: AssistantIntro | None = None,
        telemetry: Telemetry | None = None,
    ) -> None:
        self._telemetry: Telemetry = telemetry or NoTelemetry()
        self._directory = directory
        self._intro = intro
        self._uow = uow
        self._orchestrator = orchestrator
        self._redactor = redactor
        self._clock = clock

    # ---------- configuração ----------

    async def config(self, actor: Actor) -> AgentsConfigView:
        _require(actor, Permission.AGENTS_MANAGE)
        async with self._uow() as uow:
            return await _view(uow, actor.company.id)

    async def save_router(
        self, actor: Actor, config: RouterConfig, *, keep_always_human: bool = False
    ) -> AgentsConfigView:
        """Salva o rascunho da Recepção. `keep_always_human`: o pedido não trouxe as regras de
        encaminhamento (front de antes da fatia 2.1), então valem as que já estão salvas."""
        _require(actor, Permission.AGENTS_MANAGE)
        async with self._uow() as uow:
            if keep_always_human:
                current = (await _router(uow, actor.company.id)).handoff_rules.always_human
                config = replace(config, handoff_rules=replace(config.handoff_rules, always_human=current))
        config = config.validated()
        async with self._uow() as uow:
            await uow.routers.save(actor.company.id, config, self._clock.now())
            await uow.commit()
            return await _view(uow, actor.company.id)

    async def create_specialist(self, actor: Actor, draft: SpecialistDraft) -> SpecialistView:
        _require(actor, Permission.AGENTS_MANAGE)
        draft = draft.validated()
        await self._check_bases(actor.company.id, draft.base_ids)
        async with self._uow() as uow:
            await _unique_name(uow, actor.company.id, draft.name, None)
            specialist = Specialist(new_id("a"), actor.company.id, draft, self._clock.now())
            await uow.specialists.add(specialist)
            await uow.commit()
            return SpecialistView(specialist, PublishState.NEW)

    async def save_specialist(self, actor: Actor, specialist_id: str, draft: SpecialistDraft) -> SpecialistView:
        _require(actor, Permission.AGENTS_MANAGE)
        draft = draft.validated()
        await self._check_bases(actor.company.id, draft.base_ids)
        async with self._uow() as uow:
            current = await _mine(uow, actor.company.id, specialist_id)
            if current.removed:
                raise Conflict(
                    "Este agente está marcado para remoção. Desfaça a remoção antes de editar.", code="agent_removed"
                )
            await _unique_name(uow, actor.company.id, draft.name, specialist_id)
            specialist = replace(current, draft=draft, updated_at=self._clock.now())
            await uow.specialists.save(specialist)
            await uow.commit()
            publication = await uow.publications.latest(actor.company.id)
            published = publication.specialist(specialist_id) if publication else None
            return SpecialistView(specialist, state_of(draft, published))

    async def publish(self, actor: Actor) -> AgentsConfigView:
        _require(actor, Permission.AGENTS_MANAGE)
        company_id = actor.company.id
        async with self._uow() as uow:
            everyone = await uow.specialists.list(company_id)
            specialists = [s for s in everyone if not s.removed]
            if not any(s.draft.active for s in specialists):
                raise InvalidInput("Deixe pelo menos um agente ativo antes de publicar.", code="no_active_agents")
            latest = await uow.publications.latest(company_id)
            await uow.publications.add(
                Publication(
                    company_id=company_id,
                    version=(latest.version if latest else 0) + 1,
                    published_at=self._clock.now(),
                    published_by=actor.user.name,
                    router=await _router(uow, company_id),
                    specialists=tuple(PublishedSpecialist(s.id, s.draft) for s in specialists),
                )
            )
            # Quem estava marcado para remoção saiu do ar agora: a linha do rascunho vai embora. As
            # publicações antigas e as conversas continuam com o nome dele.
            for gone in (s for s in everyone if s.removed):
                await uow.specialists.delete(gone.id)
            await uow.commit()
            return await _view(uow, company_id)

    async def remove_specialist(self, actor: Actor, specialist_id: str) -> AgentsConfigView:
        """Excluir um assistente (decisão 0022). Nunca publicado: some na hora. Já publicado: fica marcado
        e sai do atendimento na próxima publicação, como qualquer outra mudança do rascunho."""
        _require(actor, Permission.AGENTS_MANAGE)
        company_id = actor.company.id
        async with self._uow() as uow:
            specialist = await _mine(uow, company_id, specialist_id)
            remaining = [s for s in await uow.specialists.list(company_id) if s.id != specialist_id and not s.removed]
            if specialist.draft.active and not any(s.draft.active for s in remaining):
                raise InvalidInput(
                    "Este é o único agente ativo. Ative ou crie outro antes de excluir este.", code="last_active_agent"
                )
            latest = await uow.publications.latest(company_id)
            if latest is None or latest.specialist(specialist_id) is None:
                await uow.specialists.delete(specialist_id)
            elif not specialist.removed:
                await uow.specialists.save(replace(specialist, removed_at=self._clock.now()))
            await uow.commit()
            return await _view(uow, company_id)

    async def keep_specialist(self, actor: Actor, specialist_id: str) -> AgentsConfigView:
        """Desfaz a remoção pendente de um assistente."""
        _require(actor, Permission.AGENTS_MANAGE)
        async with self._uow() as uow:
            specialist = await _mine(uow, actor.company.id, specialist_id)
            if specialist.removed:
                await _unique_name(uow, actor.company.id, specialist.draft.name, specialist_id)
                await uow.specialists.save(replace(specialist, removed_at=None))
                await uow.commit()
            return await _view(uow, actor.company.id)

    async def discard_changes(self, actor: Actor) -> AgentsConfigView:
        """Descarta o rascunho: tudo volta a ser igual ao que está no ar."""
        _require(actor, Permission.AGENTS_MANAGE)
        async with self._uow() as uow:
            latest = await uow.publications.latest(actor.company.id)
            if latest is None:
                raise Conflict("Ainda não há versão no ar para voltar.", code="not_published")
            await self._load_into_draft(uow, actor.company.id, latest)
            await uow.commit()
            return await _view(uow, actor.company.id)

    async def versions(self, actor: Actor) -> list[VersionSummary]:
        """O histórico de publicações, da mais nova para a mais antiga, com o que cada uma mudou."""
        _require(actor, Permission.AGENTS_MANAGE)
        async with self._uow() as uow:
            publications = list(await uow.publications.list(actor.company.id))
        return [
            VersionSummary(
                version=p.version,
                published_at=p.published_at,
                published_by=p.published_by,
                changes=changes_between(publications[n + 1] if n + 1 < len(publications) else None, p),
                current=n == 0,
            )
            for n, p in enumerate(publications)
        ]

    async def version(self, actor: Actor, version: int) -> Publication:
        """Uma publicação inteira (Recepção e assistentes), para ver e comparar com outra."""
        _require(actor, Permission.AGENTS_MANAGE)
        async with self._uow() as uow:
            return await _publication(uow, actor.company.id, version)

    async def restore_version(self, actor: Actor, version: int) -> AgentsConfigView:
        """Carrega uma versão antiga no rascunho. Nada muda no atendimento até alguém colocar no ar, o que
        gera uma versão nova com esse conteúdo: o histórico nunca é reescrito."""
        _require(actor, Permission.AGENTS_MANAGE)
        async with self._uow() as uow:
            publication = await _publication(uow, actor.company.id, version)
            await self._load_into_draft(uow, actor.company.id, publication)
            await uow.commit()
            return await _view(uow, actor.company.id)

    async def _load_into_draft(self, uow: AgentsUnitOfWork, company_id: str, publication: Publication) -> None:
        """O rascunho passa a ser igual à publicação. Assistente que não está nela: some se nunca foi ao ar,
        ou fica marcado para remoção se está no ar. Assistente dela que não existe mais volta, com o mesmo id."""
        now = self._clock.now()
        await uow.routers.save(company_id, publication.router, now)
        live = await uow.publications.latest(company_id)
        current = {s.id: s for s in await uow.specialists.list(company_id)}
        for published in publication.specialists:
            existing = current.pop(published.id, None)
            if existing is None:
                await uow.specialists.add(Specialist(published.id, company_id, published.draft, now))
            else:
                await uow.specialists.save(replace(existing, draft=published.draft, updated_at=now, removed_at=None))
        for leftover in current.values():
            if live is not None and live.specialist(leftover.id) is not None:
                await uow.specialists.save(replace(leftover, removed_at=leftover.removed_at or now))
            else:
                await uow.specialists.delete(leftover.id)

    async def _check_bases(self, company_id: str, base_ids: Sequence[str]) -> None:
        """Base que não existe ou é interna nunca vai para um agente que fala com cliente."""
        if self._directory is None or not base_ids:
            return
        known = await self._directory.bases(company_id)
        for base_id in base_ids:
            info = known.get(base_id)
            if info is None:
                raise InvalidInput("Uma das bases não existe mais.", code="base_not_found")
            if info.internal:
                raise InvalidInput(
                    f"A base “{info.name}” é interna e não pode ser usada por agentes.", code="internal_base"
                )

    # ---------- execução ----------

    async def test(self, actor: Actor, version: SimulatorVersion, history: Sequence[TurnLine], text: str) -> TestReply:
        _require(actor, Permission.AGENTS_TEST)
        text = text.strip()
        if not text:
            raise InvalidInput("Escreva a mensagem antes de enviar.", code="empty_message")
        if len(text) > MAX_TEST_TEXT or len(history) > MAX_TEST_HISTORY:
            raise InvalidInput("A conversa de teste ficou longa demais. Comece outra.", code="test_too_long")
        company_id = actor.company.id
        async with self._uow() as uow:
            if version is SimulatorVersion.PUBLISHED:
                publication = await uow.publications.latest(company_id)
                if publication is None:
                    raise Conflict("Ainda não há versão publicada.", code="not_published")
                team = _published_team(publication)
            else:
                team = Team(
                    await _router(uow, company_id),
                    tuple(
                        TeamMember(s.id, s.draft)
                        for s in await uow.specialists.list(company_id)
                        if s.draft.active and not s.removed
                    ),
                    None,
                )
        # O simulador não manda o aviso de privacidade: a Recepção se apresenta com ele, como no chat.
        if self._intro is not None:
            team = replace(team, introduction=await self._intro.introduction(company_id))
        result, latency, _ = await self._run(team, list(history), text, company_id, None, is_test=True)
        return TestReply(result, latency)

    async def answer(
        self,
        company_id: str,
        conversation_id: str,
        history: Sequence[TurnLine],
        text: str,
        state: ConversationState | None = None,
    ) -> AgentAnswer:
        """Resposta do atendimento automático. O texto, o histórico e o estado já chegam redigidos."""
        async with self._uow() as uow:
            publication = await uow.publications.latest(company_id)
        if publication is None:
            return AgentAnswer(NOTHING_PUBLISHED_TEXT, RECEPTION, HandoffKind.TOOL_FAILURE, "Nenhum agente no ar")
        team = _published_team(publication)
        result, _, run_id = await self._run(
            team, list(history), text, company_id, conversation_id, is_test=False, redact=False, state=state
        )
        named = [p.agent_name for p in result.parts]
        label = f"{' + '.join(dict.fromkeys(named)) or RECEPTION} v{publication.version}"
        reply = "\n\n".join(p.text for p in result.parts)
        return AgentAnswer(reply, label, result.handoff, result.handoff_label, result.memory, run_id)

    async def _run(
        self,
        team: Team,
        history: list[TurnLine],
        text: str,
        company_id: str,
        conversation_id: str | None,
        *,
        is_test: bool,
        redact: bool = True,
        state: ConversationState | None = None,
    ) -> tuple[RunResult, int, str]:
        """Roda o grafo e grava o atendimento. Devolve o resultado, a demora e o id do atendimento.

        Proteção contra prompt injection (decisão 0025): uma mensagem com tentativa de manipulação nem
        chega ao modelo, e uma resposta que vaza as instruções não chega ao cliente. Nos dois casos o
        atendimento é gravado como transbordo (`injection` ou `leak`), que é o registro do incidente.
        """
        # Mensagens antigas do cliente que já foram barradas não voltam ao modelo como contexto.
        history = [line for line in history if line.role != "customer" or detect(line.text) is None]
        turn = Turn(tuple(history), text, state)
        restore = None
        if redact:
            redaction = self._redactor.redact(*(line.text for line in history), text)
            lines = tuple(replace(line, text=t) for line, t in zip(history, redaction.texts, strict=False))
            turn = Turn(lines, redaction.texts[-1])
            restore = redaction.restore
        run_id = new_id("r")
        span = self._telemetry.start_run(RunStart(run_id, company_id, conversation_id, team.version, is_test))
        started = time.perf_counter()
        try:
            ctx = RunContext(company_id, run_id, conversation_id, self._clock.now())
            attempt = detect(text)
            if attempt is not None:
                result = _blocked(HandoffKind.INJECTION, attempt.label)
                log.warning("prompt injection bloqueado", extra={"company_id": company_id, "run_id": run_id})
            else:
                result = await self._orchestrator.run(team, turn, ctx)
                if leaks("\n".join(p.text for p in result.parts), _instructions()):
                    result = _blocked(HandoffKind.LEAK, LEAK_LABEL, result)
                    log.warning("resposta com vazamento barrada", extra={"company_id": company_id, "run_id": run_id})
        except Exception:
            # Fecha a linha do tempo mesmo assim; o erro segue para quem chamou.
            span.end(RunOutcome("error", None, (), 0, round((time.perf_counter() - started) * 1000), "unexpected"))
            raise
        latency = round((time.perf_counter() - started) * 1000)
        span.end(
            RunOutcome(
                outcome=result.outcome.value,
                handoff=result.handoff.value if result.handoff else None,
                intents=tuple((i.agent_id, i.confidence) for i in result.intents if i.selected),
                steps=result.steps,
                latency_ms=latency,
                error=result.error,
            )
        )
        if restore is not None:
            parts = tuple(replace(p, text=restore(p.text)) for p in result.parts)
            result = replace(result, parts=parts)
        async with self._uow() as uow:
            await uow.runs.add(
                AgentRun(
                    id=run_id,
                    company_id=company_id,
                    conversation_id=conversation_id,
                    version=team.version,
                    is_test=is_test,
                    outcome=result.outcome,
                    handoff=result.handoff,
                    intents=result.intents,
                    steps=result.steps,
                    latency_ms=latency,
                    created_at=self._clock.now(),
                    error=result.error,
                    cited_documents=result.cited_documents,
                )
            )
            await uow.commit()
        return result, latency, run_id


def _blocked(kind: HandoffKind, label: str, original: RunResult | None = None) -> RunResult:
    """Resultado no lugar do que foi barrado: resposta neutra e transbordo para a equipe. Do original
    ficam só os assuntos e os passos (para o raio-x), nunca o texto nem o que ele aprenderia."""
    return RunResult(
        parts=(Part(None, RECEPTION, BLOCKED_TEXT),),
        intents=original.intents if original else (),
        outcome=Outcome.HANDOFF,
        handoff=kind,
        handoff_label=label,
        steps=original.steps if original else 0,
    )


def _require(actor: Actor, permission: Permission) -> None:
    if permission not in actor.permissions:
        raise Forbidden()


async def _router(uow: AgentsUnitOfWork, company_id: str) -> RouterConfig:
    return await uow.routers.get(company_id) or DEFAULT_ROUTER


async def _mine(uow: AgentsUnitOfWork, company_id: str, specialist_id: str) -> Specialist:
    specialist = await uow.specialists.get(specialist_id)
    if specialist is None or specialist.company_id != company_id:
        raise NotFound("Agente não encontrado.", code="agent_not_found")
    return specialist


async def _publication(uow: AgentsUnitOfWork, company_id: str, version: int) -> Publication:
    publication = await uow.publications.get(company_id, version)
    if publication is None:
        raise NotFound("Versão não encontrada.", code="version_not_found")
    return publication


async def _unique_name(uow: AgentsUnitOfWork, company_id: str, name: str, ignore_id: str | None) -> None:
    # Quem está marcado para remoção não ocupa o nome: dá para criar outro com o mesmo nome antes de publicar.
    for other in await uow.specialists.list(company_id):
        if other.id != ignore_id and not other.removed and other.draft.name.casefold() == name.casefold():
            raise Conflict("Já existe um agente com esse nome.", code="agent_exists")


def _published_team(publication: Publication) -> Team:
    members = tuple(TeamMember(s.id, s.draft) for s in publication.specialists if s.draft.active)
    return Team(publication.router, members, publication.version)


async def _view(uow: AgentsUnitOfWork, company_id: str) -> AgentsConfigView:
    router = await _router(uow, company_id)
    publication = await uow.publications.latest(company_id)
    specialists = [
        SpecialistView(
            s,
            PublishState.REMOVED
            if s.removed
            else state_of(s.draft, publication.specialist(s.id) if publication else None),
        )
        for s in await uow.specialists.list(company_id)
    ]
    return AgentsConfigView(
        router=router,
        router_state=state_of(router, publication.router if publication else None),
        specialists=specialists,
        published_version=publication.version if publication else 0,
        published_at=publication.published_at if publication else None,
        published_by=publication.published_by if publication else None,
    )
