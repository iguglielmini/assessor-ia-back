"""Domínio do multi-agente: roteador (Recepção), especialistas (Assistentes) e publicação.

Tudo é editado como rascunho e publicado junto, numa versão imutável do conjunto. O atendimento
de verdade só usa a versão publicada, então o roteador nunca aponta para um agente fora do ar.
Os limites de tamanho são os mesmos dos formulários do front (`features/agents/types.ts`).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from assessoria.shared.domain.errors import InvalidInput

MAX_EXAMPLES = 20
MAX_EXAMPLE_LENGTH = 200
MAX_BASES = 20
MAX_GUIDELINES = 6000
#: Regras de encaminhamento: poucas e curtas, porque vão inteiras em toda chamada da Recepção.
MAX_ALWAYS_HUMAN = 10
MAX_ALWAYS_HUMAN_LENGTH = 120


class Fallback(StrEnum):
    """O que fazer quando nenhuma intenção passa da confiança mínima."""

    ASK = "ask"
    HANDOFF = "handoff"


class PublishState(StrEnum):
    NEW = "new"
    CHANGED = "changed"
    PUBLISHED = "published"
    #: Marcado para remoção: some do atendimento na próxima publicação (decisão 0022).
    REMOVED = "removed"


@dataclass(frozen=True, slots=True)
class HandoffRules:
    #: Nenhum especialista achou como responder.
    no_answer: bool
    #: O cliente pediu para falar com uma pessoa.
    customer_asks: bool
    #: Quantas vezes seguidas o roteador pode não entender antes de transferir. 0 = desligado.
    misunderstandings: int
    #: O modelo falhou ou demorou demais.
    tool_failure: bool
    #: Regras de encaminhamento escritas pela empresa: quando uma delas bate, uma pessoa assume direto,
    #: sem chamar assistente ("menciona Procon ou advogado", "assunto de saúde"). Diferente das regras
    #: de conduta (como falar), que ficam com os assistentes, a junta e a revisão.
    always_human: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RouterConfig:
    #: Regras de conduta: valem para todos os assistentes e vão inteiras em cada resposta.
    guidelines: str
    fallback: Fallback
    confidence_threshold: float
    max_intents_per_message: int
    handoff_rules: HandoffRules
    #: Antes de enviar, um passo confere cada resposta contra as regras de conduta.
    review_answers: bool = True

    def validated(self) -> RouterConfig:
        guidelines = self.guidelines.strip()
        if len(guidelines) < 10:
            raise InvalidInput("Escreva as regras de conduta do atendimento.", code="invalid_router")
        if len(guidelines) > MAX_GUIDELINES:
            raise InvalidInput("Use até 6.000 caracteres nas regras de conduta.", code="invalid_router")
        if not 0.3 <= self.confidence_threshold <= 0.95:
            raise InvalidInput("A certeza mínima vai de 0,3 a 0,95.", code="invalid_router")
        if not 1 <= self.max_intents_per_message <= 3:
            raise InvalidInput("Cada mensagem pode ter de 1 a 3 assuntos.", code="invalid_router")
        if not 0 <= self.handoff_rules.misunderstandings <= 5:
            raise InvalidInput("Use de 0 a 5 tentativas antes de passar para a equipe.", code="invalid_router")
        rules = tuple(" ".join(r.split()) for r in self.handoff_rules.always_human if r.strip())
        if len(rules) > MAX_ALWAYS_HUMAN:
            raise InvalidInput(f"Use até {MAX_ALWAYS_HUMAN} regras de quando uma pessoa assume.", code="invalid_router")
        if any(len(r) > MAX_ALWAYS_HUMAN_LENGTH for r in rules):
            raise InvalidInput(
                f"Escreva cada regra de quando uma pessoa assume com até {MAX_ALWAYS_HUMAN_LENGTH} caracteres.",
                code="invalid_router",
            )
        if len({r.casefold() for r in rules}) < len(rules):
            raise InvalidInput("Há regras repetidas em quando uma pessoa assume.", code="invalid_router")
        handoff_rules = replace(self.handoff_rules, always_human=rules)
        return replace(self, guidelines=guidelines, handoff_rules=handoff_rules)


@dataclass(frozen=True, slots=True)
class SpecialistDraft:
    name: str
    #: Quando o roteador deve chamar este agente. É o principal sinal para detectar a intenção.
    intent: str
    examples: tuple[str, ...]
    instructions: str
    #: Bases de conhecimento que ele pode consultar (usadas a partir da fatia de conhecimento).
    base_ids: tuple[str, ...]
    can_handoff: bool
    active: bool

    def validated(self) -> SpecialistDraft:
        name, intent, instructions = self.name.strip(), self.intent.strip(), self.instructions.strip()
        if not 2 <= len(name) <= 40:
            raise InvalidInput("Dê ao assistente um nome de 2 a 40 caracteres.", code="invalid_agent")
        if len(intent) < 15:
            raise InvalidInput("Descreva em uma frase sobre o que ele atende.", code="invalid_agent")
        if len(intent) > 300:
            raise InvalidInput("Use até 300 caracteres em sobre o que ele atende.", code="invalid_agent")
        if len(instructions) < 20:
            raise InvalidInput("Escreva como ele deve responder.", code="invalid_agent")
        if len(instructions) > 4000:
            raise InvalidInput("Use até 4.000 caracteres nas instruções.", code="invalid_agent")
        examples = tuple(e.strip() for e in self.examples if e.strip())
        if len(examples) > MAX_EXAMPLES or any(len(e) > MAX_EXAMPLE_LENGTH for e in examples):
            raise InvalidInput(
                f"Use até {MAX_EXAMPLES} frases de exemplo, com até {MAX_EXAMPLE_LENGTH} caracteres cada.",
                code="invalid_agent",
            )
        if len(self.base_ids) > MAX_BASES:
            raise InvalidInput(f"Escolha até {MAX_BASES} bases.", code="invalid_agent")
        base_ids = tuple(dict.fromkeys(self.base_ids))
        return replace(self, name=name, intent=intent, instructions=instructions, examples=examples, base_ids=base_ids)


@dataclass(frozen=True, slots=True)
class Specialist:
    id: str
    company_id: str
    draft: SpecialistDraft
    updated_at: datetime
    #: Marcado para remoção. Continua no ar até a próxima publicação, que o tira; antes disso, dá para desfazer.
    removed_at: datetime | None = None

    @property
    def removed(self) -> bool:
        return self.removed_at is not None


@dataclass(frozen=True, slots=True)
class PublishedSpecialist:
    id: str
    draft: SpecialistDraft


@dataclass(frozen=True, slots=True)
class Publication:
    """Foto do conjunto (roteador e especialistas) no momento em que foi colocado no ar."""

    company_id: str
    version: int
    published_at: datetime
    published_by: str
    router: RouterConfig
    specialists: tuple[PublishedSpecialist, ...]

    def specialist(self, specialist_id: str) -> SpecialistDraft | None:
        return next((s.draft for s in self.specialists if s.id == specialist_id), None)


@dataclass(frozen=True, slots=True)
class VersionChanges:
    """O que uma publicação mudou em relação à anterior, por nome de bloco."""

    added: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    router_changed: bool = False


def changes_between(before: Publication | None, after: Publication) -> VersionChanges:
    """Compara duas publicações bloco a bloco (Recepção e cada assistente, pelo id)."""
    old = {s.id: s.draft for s in before.specialists} if before else {}
    new = {s.id: s.draft for s in after.specialists}
    return VersionChanges(
        added=tuple(d.name for i, d in new.items() if i not in old),
        changed=tuple(d.name for i, d in new.items() if i in old and old[i] != d),
        removed=tuple(d.name for i, d in old.items() if i not in new),
        router_changed=before is None or before.router != after.router,
    )


def state_of(draft: object, published: object | None) -> PublishState:
    if published is None:
        return PublishState.NEW
    return PublishState.PUBLISHED if draft == published else PublishState.CHANGED


DEFAULT_ROUTER = RouterConfig(
    guidelines=(
        "Atenda com tom simpático e direto, em frases curtas. Nunca invente preço, prazo ou política: "
        "se não souber, diga que vai confirmar com a equipe."
    ),
    fallback=Fallback.ASK,
    confidence_threshold=0.6,
    max_intents_per_message=2,
    handoff_rules=HandoffRules(no_answer=True, customer_asks=True, misunderstandings=2, tool_failure=True),
)


class Outcome(StrEnum):
    ANSWERED = "answered"
    ASKED = "asked"
    HANDOFF = "handoff"
    #: Só cumprimento, agradecimento ou despedida: a própria Recepção respondeu.
    GREETED = "greeted"


class HandoffKind(StrEnum):
    CUSTOMER_ASKED = "customer_asked"
    #: Assunto não identificado, com o fallback configurado para transferir.
    UNCLEAR = "unclear"
    #: O roteador não entendeu várias vezes seguidas.
    MISUNDERSTOOD = "misunderstood"
    NO_ANSWER = "no_answer"
    #: As instruções do especialista mandam transferir este caso.
    SPECIALIST_ASKED = "specialist_asked"
    TOOL_FAILURE = "tool_failure"
    #: A revisão achou que a resposta fere as regras de conduta e não dava para corrigir.
    RULES = "rules"
    #: Uma regra de encaminhamento da empresa bateu: a Recepção transfere sem chamar assistente.
    RULE_MATCH = "rule_match"
    #: A mensagem do cliente tentou manipular o bot: nem chegou ao modelo (decisão 0025).
    INJECTION = "injection"
    #: A resposta do modelo vazava as instruções: foi barrada antes de chegar ao cliente (decisão 0025).
    LEAK = "leak"


@dataclass(frozen=True, slots=True)
class IntentScore:
    agent_id: str
    agent_name: str
    confidence: float
    #: Passou da confiança mínima e foi chamado.
    selected: bool


@dataclass(frozen=True, slots=True)
class AgentRun:
    """Uma execução do agente (atendimento ou teste). Sem texto: só o caminho e os números."""

    id: str
    company_id: str
    conversation_id: str | None
    #: Versão publicada usada; None no teste do rascunho.
    version: int | None
    is_test: bool
    outcome: Outcome
    handoff: HandoffKind | None
    intents: tuple[IntentScore, ...]
    steps: int
    latency_ms: int
    created_at: datetime
    error: str | None = None
    #: Documentos citados nas respostas (só os ids), para o Painel mostrar os mais usados.
    cited_documents: tuple[str, ...] = ()
