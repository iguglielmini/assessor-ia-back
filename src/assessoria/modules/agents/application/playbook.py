"""As regras do atendimento automático, sem framework: prompts, leitura das respostas e transbordo.

O grafo do LangGraph (adaptador) só liga as etapas; o que cada etapa faz está aqui:

1. `route`: o roteador lê a mensagem e devolve, por saída estruturada, a confiança de cada
   especialista e se o cliente pediu uma pessoa. Além do nome, dos assuntos e dos exemplos, ele vê o
   trecho mais próximo da pergunta nas bases de cada assistente: assim sabe o que cada um **sabe**,
   e a pergunta não precisa se parecer com os exemplos. O pedido de pessoa vem da **intenção**,
   nunca de palavra solta ("frete para João Pessoa" é uma cidade).
2. `answer`: cada especialista escolhido responde com as regras de conduta, as próprias instruções e
   os trechos das suas bases. Com mais de um assunto, ele não fala com o cliente: faz um
   levantamento do que os documentos dele dizem sobre a pergunta.
3. `compose`: com mais de um especialista, junta os levantamentos numa resposta única e coerente
   (se o cliente pediu uma comparação, compara), citando as fontes de todos.
4. `review`: com a revisão ligada, um passo confere a resposta que vai ao cliente (a de um
   especialista ou a junta) contra as regras de conduta: mantém, reescreve ou passa para a equipe.
5. `decide`: monta as partes e aplica as regras de transbordo do roteador.

Tudo o que vai para o modelo já chegou redigido (`[CPF_1]`, `[TELEFONE_1]`…).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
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
RULES_TEXT = "Vou chamar alguém da equipe para te ajudar com isso. Já te respondem por aqui."
THANKS_TEXT = "Por nada! Se precisar de mais alguma coisa, é só chamar."
GOODBYE_TEXT = "Até mais! Quando precisar, é só mandar mensagem."
AGAIN_TEXT = "Oi de novo! Em que mais posso te ajudar?"
#: Mensagem só social, que a Recepção responde sem chamar assistente.
SOCIAL = ("greeting", "thanks", "goodbye")
#: Quanto do trecho mais próximo a Recepção vê de cada assistente.
HINT_LENGTH = 400
REVIEW_MAX_TOKENS = 2048

ROUTER_MAX_TOKENS = 2048
SPECIALIST_MAX_TOKENS = 4096
COMPOSE_MAX_TOKENS = 4096

_FORMAT = (
    "Escreva a resposta para o cliente em answer, em português, direta e fácil de ler no celular:\n"
    "- parágrafos curtos, separados por uma linha em branco;\n"
    '- quando houver vários itens, regras ou passos, uma lista com "- " ou "1. ", um por linha;\n'
    "- **negrito** só nos termos mais importantes (valores, prazos, nomes de itens);\n"
    "- sem títulos (#), tabelas, links em markdown nem emojis.\n"
)

_PRIVACY = (
    "Alguns dados do cliente aparecem como marcadores, por exemplo [CPF_1] ou [TELEFONE_1]. "
    "Não tente adivinhar o valor; se precisar citar o dado, repita o marcador exatamente como está."
)


@dataclass(frozen=True, slots=True)
class Route:
    intents: tuple[IntentScore, ...]
    customer_wants_human: bool
    failed: bool = False
    #: "greeting", "thanks" ou "goodbye" quando a mensagem é só isso; "none" no resto.
    social: str = "none"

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
    #: Passou pelo passo de revisão das regras.
    reviewed: bool = False
    #: A revisão barrou a resposta: o motivo, para a equipe.
    blocked: str | None = None
    #: A revisão não conseguiu rodar (o modelo falhou); a resposta seguiu como estava.
    review_failed: bool = False
    #: Trechos que o especialista citou: a junta usa para não perder o que está nos documentos.
    passages: tuple[Reference, ...] = ()
    #: Resposta única montada a partir de vários especialistas (`member` é o primeiro deles).
    combined_from: tuple[TeamMember, ...] = ()

    @property
    def name(self) -> str:
        members = self.combined_from or (self.member,)
        return " + ".join(m.draft.name for m in members)


def _messages(turn: Turn) -> tuple[LlmMessage, ...]:
    lines = [LlmMessage("user" if line.role == "customer" else "assistant", line.text) for line in turn.history]
    return (*lines, LlmMessage("user", turn.text))


def _hint(reference: Reference | None) -> str:
    if reference is None:
        return ""
    text = " ".join(reference.text.split())
    text = text if len(text) <= HINT_LENGTH else text[:HINT_LENGTH].rsplit(" ", 1)[0] + "…"
    return f"\n  trecho mais próximo nas bases dele ({reference.title}): «{text}»"


def router_request(team: Team, turn: Turn, hints: dict[str, Reference] | None = None) -> LlmRequest:
    hints = hints or {}
    agents = "\n".join(
        f"- id: {m.id}\n  nome: {m.draft.name}\n  atende: {m.draft.intent}\n"
        f"  exemplos: {'; '.join(m.draft.examples) or '(nenhum)'}{_hint(hints.get(m.id))}"
        for m in team.members
    )
    system = (
        "Você é a recepção do atendimento de uma empresa. Leia a última mensagem do cliente, com o "
        "histórico como contexto, e diga quais assistentes devem responder.\n\n"
        f"Assistentes disponíveis:\n{agents}\n\n"
        "Para cada assistente que tem a ver com a mensagem, dê uma confiança de 0 a 1. Uma mensagem pode "
        "ter mais de um assunto. Deixe de fora quem não tem relação.\n"
        "Os exemplos são só uma ajuda: a pergunta do cliente não precisa se parecer com eles. O trecho mais "
        "próximo mostra o que o assistente sabe; se ele trata do que o cliente perguntou, a confiança deve ser "
        "alta, mesmo com outras palavras.\n"
        "Marque customerWantsHuman só quando o cliente pedir, com essas ou outras palavras, para falar com "
        'uma pessoa da equipe. Nome de cidade ou de produto não é pedido ("frete para João Pessoa" não é).\n'
        'Em social, diga se a mensagem é só um cumprimento (greeting, ex.: "oi", "bom dia, tudo bem?"), '
        "só um agradecimento (thanks) ou só uma despedida (goodbye). Nesses casos, deixe intents vazio. Se "
        'vier junto com uma pergunta ("oi, quanto custa?"), social é none e você classifica a pergunta.\n'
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
            "social": {"type": "string", "enum": ["none", *SOCIAL]},
        },
        "required": ["intents", "customerWantsHuman", "social"],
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
    social = data.get("social")
    return Route(intents, bool(data.get("customerWantsHuman")), social=social if social in SOCIAL else "none")


def specialist_request(
    team: Team, member: TeamMember, turn: Turn, others: Sequence[str], references: Sequence[Reference] = ()
) -> LlmRequest:
    draft = member.draft
    if others:
        # Mais de um assunto: o cliente recebe uma resposta só, montada depois pela junta.
        task = (
            f"A mensagem tem mais de um assunto. Outros assistentes cuidam de: {'; '.join(others)}. Depois, um "
            "passo junta o que cada um levantou numa resposta só para o cliente.\n"
            "Por isso, você NÃO fala com o cliente agora: em answer, escreva só o que os trechos acima dizem que "
            "ajuda a responder a mensagem, do ponto de vista do seu assunto, com os detalhes concretos (itens, "
            "valores, regras, com o número da seção quando houver). Pode usar listas. Não cumprimente, não diga "
            "que vai confirmar com a equipe e não fale do que não é do seu assunto.\n"
            "Use só o que está nos trechos. Se eles não trazem nada útil para a mensagem, marque answered como "
            "false e deixe answer vazio.\n"
            "Em sources, liste os números dos trechos que você usou (vazio se não usou nenhum).\n"
            "Marque needsHuman como true só quando as instruções mandarem passar este caso para a equipe.\n"
        )
    else:
        task = (
            "Use só o que está nas diretrizes, nas instruções e nos trechos acima. Se a resposta não estiver ali, "
            "não invente: marque answered como false e diga ao cliente, em uma frase, que vai confirmar com a "
            "equipe.\n"
            "Em sources, liste os números dos trechos que você usou (vazio se não usou nenhum).\n"
            "Marque needsHuman como true só quando as instruções mandarem passar este caso para a equipe.\n"
            f"{_FORMAT}"
        )
    if references:
        found = "\n\n".join(f"[{n}] {r.title} ({r.base_name})\n{r.text}" for n, r in enumerate(references, 1))
        knowledge = f"Trechos dos documentos da empresa (numerados):\n{found}\n\n"
    else:
        knowledge = "Nenhum trecho dos documentos da empresa foi encontrado para esta pergunta.\n\n"
    system = (
        f"Regras de conduta da empresa (valem sempre):\n{team.router.guidelines}\n\n"
        f"Você é o assistente {draft.name}. Você atende: {draft.intent}\n\n"
        f"Como você deve agir com o cliente:\n{draft.instructions}\n\n"
        f"{knowledge}"
        f"{task}"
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


def compose_request(team: Team, turn: Turn, answers: Sequence[Answer]) -> LlmRequest:
    """A junta: uma resposta só, a partir do que cada especialista levantou nos documentos dele."""
    blocks = []
    for answer in answers:
        draft = answer.member.draft
        found = answer.text if answer.answered and answer.text else "(não achou nada sobre isso nos documentos dele)"
        quotes = "\n".join(f"- {p.title} ({p.base_name}): {' '.join(p.text.split())}" for p in answer.passages)
        blocks.append(
            f"### {draft.name} (atende: {draft.intent})\n"
            f"Como ele age com o cliente: {draft.instructions}\n"
            f"O que levantou:\n{found}" + (f"\nTrechos que ele usou:\n{quotes}" if quotes else "")
        )
    system = (
        f"Regras de conduta da empresa (valem sempre):\n{team.router.guidelines}\n\n"
        "Você escreve a resposta final do atendimento. A mensagem do cliente tem mais de um assunto, e cada "
        "assistente levantou o que os documentos dele dizem:\n\n" + "\n\n".join(blocks) + "\n\n"
        "Junte tudo numa resposta única e coerente para a última mensagem do cliente, respondendo o que ele "
        "pediu: se pediu uma comparação ou a diferença entre as coisas, compare ponto a ponto; se fez duas "
        "perguntas, responda as duas. Use só o que está nos levantamentos e trechos acima, sem inventar e sem "
        "repetir a mesma informação. Não fale de assistentes, levantamentos nem trechos: fale com o cliente.\n"
        "Se uma parte da pergunta não estiver em nenhum levantamento, diga numa frase, no fim, que vai confirmar "
        "essa parte com a equipe. Marque answered como false só se não deu para responder nada útil.\n"
        f"{_FORMAT}"
        f"{_PRIVACY}"
    )
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {"answer": {"type": "string"}, "answered": {"type": "boolean"}},
        "required": ["answer", "answered"],
        "additionalProperties": False,
    }
    return LlmRequest(system, _messages(turn), schema=schema, max_tokens=COMPOSE_MAX_TOKENS, effort=Effort.MEDIUM)


def review_request(team: Team, turn: Turn, answer: Answer) -> LlmRequest:
    members = answer.combined_from or (answer.member,)
    conduct = "\n\n".join(f"Como o assistente {m.draft.name} deve agir:\n{m.draft.instructions}" for m in members)
    system = (
        "Você revisa respostas de um atendimento antes de elas irem para o cliente.\n\n"
        f"Regras de conduta da empresa:\n{team.router.guidelines}\n\n"
        f"{conduct}\n\n"
        "Confira se a resposta proposta segue as regras de conduta e o jeito de agir do assistente.\n"
        "- verdict ok: a resposta segue tudo. Devolva a resposta igual em answer.\n"
        "- verdict rewrite: algo fere as regras (tom, promessa, assunto proibido, dado que não podia sair). "
        "Reescreva em answer corrigindo só isso, sem inventar fatos novos.\n"
        "- verdict handoff: não dá para responder sem ferir as regras. Explique em reason, numa frase para a "
        "equipe, qual regra seria ferida.\n"
        'Escreva em português e mantenha a formatação da resposta (parágrafos, listas com "- " ou "1. " '
        "e **negrito**).\n"
        f"{_PRIVACY}"
    )
    messages = (
        *_messages(turn),
        LlmMessage("user", f"Resposta proposta ({answer.name}):\n{answer.text}"),
    )
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "verdict": {"type": "string", "enum": ["ok", "rewrite", "handoff"]},
            "answer": {"type": "string"},
            "reason": {"type": "string"},
        },
        "required": ["verdict", "answer", "reason"],
        "additionalProperties": False,
    }
    return LlmRequest(system, messages, schema=schema, max_tokens=REVIEW_MAX_TOKENS, effort=Effort.LOW)


class Playbook:
    def __init__(self, model: LanguageModel, knowledge: KnowledgeSearch | None = None) -> None:
        self._model = model
        self._knowledge = knowledge

    async def route(self, team: Team, turn: Turn, ctx: RunContext) -> Route:
        if not team.members:
            return Route((), customer_wants_human=False)
        hints: dict[str, Reference] = {}
        groups = {m.id: m.draft.base_ids for m in team.members if m.draft.base_ids}
        if self._knowledge is not None and groups:
            hints = await self._knowledge.peek(
                ctx.company_id, groups, turn.text, run_id=ctx.run_id, conversation_id=ctx.conversation_id
            )
        call = CallContext(ctx.company_id, Stage.ROUTER, ctx.conversation_id, ctx.run_id)
        try:
            result = await self._model.generate(call, router_request(team, turn, hints))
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
        used = [n for n in dict.fromkeys(data.get("sources") or []) if isinstance(n, int) and 1 <= n <= len(references)]
        passages = tuple(references[n - 1] for n in used)
        answered = bool(data.get("answered")) and bool(text)
        return Answer(
            member, text, answered, bool(data.get("needsHuman")), sources=_sources(passages), passages=passages
        )

    async def compose(self, team: Team, turn: Turn, ctx: RunContext, answers: Sequence[Answer]) -> Answer:
        """Junta os levantamentos de vários especialistas numa resposta só para o cliente."""
        members = tuple(a.member for a in answers)
        sources = _sources(p for a in answers for p in a.passages)
        needs_human = any(a.needs_human for a in answers)
        call = CallContext(ctx.company_id, Stage.SPECIALISTS, ctx.conversation_id, ctx.run_id)
        try:
            result = await self._model.generate(call, compose_request(team, turn, answers))
        except ModelUnavailable:
            return Answer(members[0], "", False, needs_human, failed=True, combined_from=members)
        data = result.data or {}
        text = str(data.get("answer") or "").strip()
        answered = bool(data.get("answered")) and bool(text)
        return Answer(members[0], text, answered, needs_human, sources=sources, combined_from=members)

    async def review(self, team: Team, turn: Turn, ctx: RunContext, answer: Answer) -> Answer:
        """Confere a resposta contra as regras de conduta. Só revisa o que vai de fato para o cliente."""
        if not team.router.review_answers or answer.failed or not answer.answered or answer.needs_human:
            return answer
        agent_id = None if answer.combined_from else answer.member.id
        call = CallContext(ctx.company_id, Stage.SPECIALISTS, ctx.conversation_id, ctx.run_id, agent_id)
        try:
            result = await self._model.generate(call, review_request(team, turn, answer))
        except ModelUnavailable:
            return replace(answer, review_failed=True)
        data = result.data or {}
        verdict = data.get("verdict")
        if verdict == "handoff":
            reason = str(data.get("reason") or "").strip() or "a resposta feria as regras de conduta"
            return replace(answer, text=RULES_TEXT, answered=False, reviewed=True, blocked=reason, sources=())
        rewritten = str(data.get("answer") or "").strip()
        if verdict == "rewrite" and rewritten:
            return replace(answer, text=rewritten, reviewed=True)
        return replace(answer, reviewed=True)


def _sources(passages: Iterable[Reference]) -> tuple[Source, ...]:
    """Fontes sem repetição: vários trechos do mesmo documento contam como uma fonte só."""
    return tuple(dict.fromkeys(Source(p.title, p.base_name, p.document_id) for p in passages))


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


def _join(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} e {names[-1]}"


def social_reply(team: Team, turn: Turn, kind: str) -> str:
    """Resposta da Recepção a cumprimento, agradecimento ou despedida, sem chamar assistente."""
    if kind == "thanks":
        return THANKS_TEXT
    if kind == "goodbye":
        return GOODBYE_TEXT
    if any(line.role == "customer" for line in turn.history):
        return AGAIN_TEXT
    # Primeiro contato: apresenta (no simulador) e diz em que pode ajudar.
    names = [m.draft.name for m in team.members]
    offer = f"Posso te ajudar com {_join(names)}." if names else ""
    return " ".join(p for p in (team.introduction, offer, "Como posso te ajudar?") if p)


def decide(
    team: Team, turn: Turn, route: Route, answers: Sequence[Answer], combined: Answer | None = None
) -> RunResult:
    """Monta as partes e aplica as regras de transbordo (o nó `guard` do grafo).

    Com `combined` (a junta de vários especialistas), o cliente recebe uma resposta só. Se a junta
    falhou, cada especialista aparece separado, como antes, e o erro fica registrado.
    """
    rules = team.router.handoff_rules
    delivered = [*answers, *([combined] if combined is not None else [])]
    steps = 1 + len(delivered) + sum(1 for a in delivered if a.reviewed or a.review_failed) + 1
    review_error = "review_unavailable" if any(a.review_failed for a in delivered) else None
    if combined is not None and combined.failed:
        review_error, combined = "compose_unavailable", None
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

    if not route.chosen and route.social in SOCIAL:
        reply = social_reply(team, turn, route.social)
        return RunResult(_reception(reply), route.intents, Outcome.GREETED, None, None, steps)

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

    shown: list[Answer]
    if combined is not None:
        parts = [Part(None, combined.name, combined.text or NO_ANSWER_TEXT, combined.sources)]
        shown = [combined]
    elif len(answers) > 1 and not any(a.answered for a in answers):
        # Ninguém achou nada: uma resposta só, não uma por assistente.
        parts = [Part(None, " + ".join(a.member.draft.name for a in answers), NO_ANSWER_TEXT)]
        shown = []
    else:
        parts = [Part(a.member.id, a.member.draft.name, a.text or NO_ANSWER_TEXT, a.sources) for a in answers]
        shown = list(answers)

    handoff: tuple[HandoffKind, str] | None = None
    blocked = next((a.blocked for a in shown if a.blocked is not None), None)
    can_handoff = [a for a in answers if a.member.draft.can_handoff]
    asked = next((a for a in can_handoff if a.needs_human), None)
    # Sem achar a resposta: na junta vale o resultado final, não o de cada assistente.
    missed = next((a for a in can_handoff if not (combined.answered if combined else a.answered)), None)
    if blocked is not None:
        # Resposta barrada pelas regras vai para a equipe, mesmo que o assistente não possa transferir.
        handoff = (HandoffKind.RULES, f"Regras de conduta: {blocked}"[:200])
    elif asked is not None:
        # As instruções mandarem transferir é mais específico do que não saber responder.
        handoff = (HandoffKind.SPECIALIST_ASKED, f"{asked.member.draft.name} pediu ajuda da equipe")
    elif missed is not None and rules.no_answer:
        handoff = (HandoffKind.NO_ANSWER, f"{missed.member.draft.name} não achou base para responder")
    if handoff is not None:
        return RunResult(
            tuple(parts), route.intents, Outcome.HANDOFF, handoff[0], handoff[1], steps, error=review_error
        )
    return RunResult(tuple(parts), route.intents, Outcome.ANSWERED, None, None, steps, error=review_error)
