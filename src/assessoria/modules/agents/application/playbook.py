"""As regras do atendimento automático, sem framework: prompts, leitura das respostas e transbordo.

O grafo do LangGraph (adaptador) só liga as etapas; o que cada etapa faz está aqui:

1. `route`: o roteador lê a mensagem e devolve, por saída estruturada, a confiança de cada
   especialista e se o cliente pediu uma pessoa. O pedido de pessoa vem da **intenção**, nunca de
   palavra solta ("frete para João Pessoa" é uma cidade).
2. `answer`: cada especialista escolhido responde só com as diretrizes e as próprias instruções.
   Ainda não há base de conhecimento (fatia 3): sem a informação, ele diz que não sabe.
3. `decide`: junta as respostas e aplica as regras de transbordo do roteador.

Tudo o que vai para o modelo já chegou redigido (`[CPF_1]`, `[TELEFONE_1]`…).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from assessoria.shared.domain.llm import (
    CallContext,
    Effort,
    LanguageModel,
    LlmMessage,
    LlmRequest,
    ModelUnavailable,
    Stage,
)

from ..domain.models import Fallback, HandoffKind, IntentScore, Outcome
from .ports import KnowledgeSearch, Part, Reference, RunContext, RunResult, Source, Team, TeamMember, Turn

RECEPTION = "Recepção"
#: Começo da pergunta de esclarecimento. Serve para contar quantas vezes seguidas o roteador não entendeu.
ASK_PREFIX = "Não entendi bem."
CUSTOMER_ASKED_TEXT = "Claro! Vou te passar para alguém da nossa equipe."
UNCLEAR_TEXT = "Vou chamar alguém da equipe para te ajudar com isso."
NO_ANSWER_TEXT = "Ainda não tenho essa informação aqui. Vou confirmar com a equipe e já te respondem."
FAILURE_HANDOFF_TEXT = "Tive um problema para responder agora. Vou chamar alguém da equipe para te ajudar."
FAILURE_RETRY_TEXT = "Tive um problema para responder agora. Pode mandar de novo em instantes?"

ROUTER_MAX_TOKENS = 2048
SPECIALIST_MAX_TOKENS = 4096

_PRIVACY = (
    "Alguns dados do cliente aparecem como marcadores, por exemplo [CPF_1] ou [TELEFONE_1]. "
    "Não tente adivinhar o valor; se precisar citar o dado, repita o marcador exatamente como está."
)


@dataclass(frozen=True, slots=True)
class Route:
    intents: tuple[IntentScore, ...]
    customer_wants_human: bool
    failed: bool = False

    @property
    def chosen(self) -> tuple[IntentScore, ...]:
        return tuple(i for i in self.intents if i.selected)


@dataclass(frozen=True, slots=True)
class Answer:
    member: TeamMember
    text: str
    answered: bool
    needs_human: bool
    failed: bool = False
    sources: tuple[Source, ...] = ()


def _messages(turn: Turn) -> tuple[LlmMessage, ...]:
    lines = [LlmMessage("user" if line.role == "customer" else "assistant", line.text) for line in turn.history]
    return (*lines, LlmMessage("user", turn.text))


def router_request(team: Team, turn: Turn) -> LlmRequest:
    agents = "\n".join(
        f"- id: {m.id}\n  nome: {m.draft.name}\n  atende: {m.draft.intent}\n"
        f"  exemplos: {'; '.join(m.draft.examples) or '(nenhum)'}"
        for m in team.members
    )
    system = (
        "Você é a recepção do atendimento de uma empresa. Leia a última mensagem do cliente, com o "
        "histórico como contexto, e diga quais assistentes devem responder.\n\n"
        f"Assistentes disponíveis:\n{agents}\n\n"
        "Para cada assistente que tem a ver com a mensagem, dê uma confiança de 0 a 1. Uma mensagem pode "
        "ter mais de um assunto. Deixe de fora quem não tem relação.\n"
        "Marque customerWantsHuman só quando o cliente pedir, com essas ou outras palavras, para falar com "
        'uma pessoa da equipe. Nome de cidade ou de produto não é pedido ("frete para João Pessoa" não é).\n'
        f"{_PRIVACY}"
    )
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "intents": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "agentId": {"type": "string", "enum": [m.id for m in team.members]},
                        "confidence": {"type": "number"},
                    },
                    "required": ["agentId", "confidence"],
                    "additionalProperties": False,
                },
            },
            "customerWantsHuman": {"type": "boolean"},
        },
        "required": ["intents", "customerWantsHuman"],
        "additionalProperties": False,
    }
    return LlmRequest(system, _messages(turn), schema=schema, max_tokens=ROUTER_MAX_TOKENS, effort=Effort.LOW)


def parse_route(team: Team, data: dict[str, Any]) -> Route:
    scores: dict[str, float] = {}
    for item in data.get("intents") or []:
        agent_id = item.get("agentId") if isinstance(item, dict) else None
        confidence = item.get("confidence") if isinstance(item, dict) else None
        if team.member(str(agent_id)) is not None and isinstance(confidence, int | float):
            scores[str(agent_id)] = max(scores.get(str(agent_id), 0.0), min(max(float(confidence), 0.0), 1.0))
    ranked = sorted(team.members, key=lambda m: scores.get(m.id, 0.0), reverse=True)
    passing = [m.id for m in ranked if scores.get(m.id, 0.0) >= team.router.confidence_threshold]
    chosen = set(passing[: team.router.max_intents_per_message])
    intents = tuple(IntentScore(m.id, m.draft.name, round(scores.get(m.id, 0.0), 2), m.id in chosen) for m in ranked)
    return Route(intents, bool(data.get("customerWantsHuman")))


def specialist_request(
    team: Team, member: TeamMember, turn: Turn, others: Sequence[str], references: Sequence[Reference] = ()
) -> LlmRequest:
    draft = member.draft
    shared = (
        f"Outros assistentes cuidam de: {'; '.join(others)}. Responda só a parte sobre o seu assunto.\n"
        if others
        else ""
    )
    if references:
        found = "\n\n".join(f"[{n}] {r.title} ({r.base_name})\n{r.text}" for n, r in enumerate(references, 1))
        knowledge = f"Trechos dos documentos da empresa (numerados):\n{found}\n\n"
    else:
        knowledge = "Nenhum trecho dos documentos da empresa foi encontrado para esta pergunta.\n\n"
    system = (
        f"{team.router.guidelines}\n\n"
        f"Você é o assistente {draft.name}. Você atende: {draft.intent}\n\n"
        f"Instruções da empresa:\n{draft.instructions}\n\n"
        f"{knowledge}"
        f"{shared}"
        "Use só o que está nas diretrizes, nas instruções e nos trechos acima. Se a resposta não estiver ali, não "
        "invente: marque answered como false e diga ao cliente, em uma frase, que vai confirmar com a equipe.\n"
        "Em sources, liste os números dos trechos que você usou (vazio se não usou nenhum).\n"
        "Marque needsHuman como true só quando as instruções mandarem passar este caso para a equipe.\n"
        "Escreva a resposta para o cliente em answer, em português, curta e sem markdown.\n"
        f"{_PRIVACY}"
    )
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "answer": {"type": "string"},
            "answered": {"type": "boolean"},
            "needsHuman": {"type": "boolean"},
            "sources": {"type": "array", "items": {"type": "integer"}},
        },
        "required": ["answer", "answered", "needsHuman", "sources"],
        "additionalProperties": False,
    }
    return LlmRequest(system, _messages(turn), schema=schema, max_tokens=SPECIALIST_MAX_TOKENS, effort=Effort.MEDIUM)


class Playbook:
    def __init__(self, model: LanguageModel, knowledge: KnowledgeSearch | None = None) -> None:
        self._model = model
        self._knowledge = knowledge

    async def route(self, team: Team, turn: Turn, ctx: RunContext) -> Route:
        if not team.members:
            return Route((), customer_wants_human=False)
        call = CallContext(ctx.company_id, Stage.ROUTER, ctx.conversation_id, ctx.run_id)
        try:
            result = await self._model.generate(call, router_request(team, turn))
        except ModelUnavailable:
            return Route((), customer_wants_human=False, failed=True)
        return parse_route(team, result.data or {})

    async def answer(self, team: Team, member: TeamMember, turn: Turn, ctx: RunContext, route: Route) -> Answer:
        others = [i.agent_name for i in route.chosen if i.agent_id != member.id]
        references: list[Reference] = []
        if self._knowledge is not None and member.draft.base_ids:
            references = await self._knowledge.search(
                ctx.company_id,
                member.draft.base_ids,
                turn.text,
                run_id=ctx.run_id,
                conversation_id=ctx.conversation_id,
                agent_id=member.id,
            )
        call = CallContext(ctx.company_id, Stage.SPECIALISTS, ctx.conversation_id, ctx.run_id, member.id)
        try:
            result = await self._model.generate(call, specialist_request(team, member, turn, others, references))
        except ModelUnavailable:
            return Answer(member, "", answered=False, needs_human=False, failed=True)
        data = result.data or {}
        text = str(data.get("answer") or "").strip()
        used = [n for n in data.get("sources") or [] if isinstance(n, int) and 1 <= n <= len(references)]
        sources = tuple(
            Source(references[n - 1].title, references[n - 1].base_name, references[n - 1].document_id)
            for n in dict.fromkeys(used)
        )
        answered = bool(data.get("answered")) and bool(text)
        return Answer(member, text, answered, bool(data.get("needsHuman")), sources=sources)


def misses_in_a_row(turn: Turn) -> int:
    """Quantas perguntas de esclarecimento seguidas a Recepção já fez, da mais recente para trás."""
    misses = 0
    for line in reversed(turn.history):
        if line.role == "customer":
            continue
        if not line.text.startswith(ASK_PREFIX):
            break
        misses += 1
    return misses


def _reception(text: str) -> tuple[Part, ...]:
    return (Part(None, RECEPTION, text),)


def decide(team: Team, turn: Turn, route: Route, answers: Sequence[Answer]) -> RunResult:
    """Junta as partes e aplica as regras de transbordo (o nó `guard` do grafo)."""
    rules = team.router.handoff_rules
    steps = 1 + len(answers) + 1
    if route.failed or any(a.failed for a in answers):
        if rules.tool_failure:
            return RunResult(
                _reception(FAILURE_HANDOFF_TEXT),
                route.intents,
                Outcome.HANDOFF,
                HandoffKind.TOOL_FAILURE,
                "Falha ao consultar o modelo",
                steps,
                error="model_unavailable",
            )
        return RunResult(
            _reception(FAILURE_RETRY_TEXT), route.intents, Outcome.ASKED, None, None, steps, error="model_unavailable"
        )

    if route.customer_wants_human and rules.customer_asks:
        return RunResult(
            _reception(CUSTOMER_ASKED_TEXT),
            route.intents,
            Outcome.HANDOFF,
            HandoffKind.CUSTOMER_ASKED,
            "Cliente pediu uma pessoa",
            steps,
        )

    if not route.chosen:
        if team.router.fallback is Fallback.HANDOFF:
            return RunResult(
                _reception(UNCLEAR_TEXT),
                route.intents,
                Outcome.HANDOFF,
                HandoffKind.UNCLEAR,
                "Assunto não identificado",
                steps,
            )
        limit = rules.misunderstandings
        if limit > 0 and misses_in_a_row(turn) + 1 >= limit:
            return RunResult(
                _reception(UNCLEAR_TEXT),
                route.intents,
                Outcome.HANDOFF,
                HandoffKind.MISUNDERSTOOD,
                f"Não entendeu {limit} vezes seguidas",
                steps,
            )
        topics = ", ".join(m.draft.name.lower() for m in team.members)
        ask = f"{ASK_PREFIX} Posso ajudar com {topics}. Sobre qual assunto é?" if topics else ASK_PREFIX
        return RunResult(_reception(ask), route.intents, Outcome.ASKED, None, None, steps)

    parts: list[Part] = []
    handoff: tuple[HandoffKind, str] | None = None
    for answer in answers:
        draft = answer.member.draft
        parts.append(Part(answer.member.id, draft.name, answer.text or NO_ANSWER_TEXT, answer.sources))
        if handoff is not None or not draft.can_handoff:
            continue
        # As instruções mandarem transferir é mais específico do que não saber responder.
        if answer.needs_human:
            handoff = (HandoffKind.SPECIALIST_ASKED, f"{draft.name} pediu ajuda da equipe")
        elif not answer.answered and rules.no_answer:
            handoff = (HandoffKind.NO_ANSWER, f"{draft.name} não achou base para responder")
    if handoff is not None:
        return RunResult(tuple(parts), route.intents, Outcome.HANDOFF, handoff[0], handoff[1], steps)
    return RunResult(tuple(parts), route.intents, Outcome.ANSWERED, None, None, steps)
