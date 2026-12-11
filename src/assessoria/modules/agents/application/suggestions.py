"""Sugestão com IA de "sobre o que ele atende" e das perguntas de exemplo de um assistente.

Lê o começo dos documentos das bases escolhidas (já sem CPF e cartão) e pede ao modelo, na etapa
dos assistentes, os assuntos e as perguntas do jeito que um cliente escreveria. A pessoa revisa
antes de salvar: nada é gravado aqui.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from assessoria.modules.identity.domain.models import Actor
from assessoria.shared.domain.errors import Forbidden, InvalidInput
from assessoria.shared.domain.llm import (
    CallContext,
    Effort,
    LanguageModel,
    LlmMessage,
    LlmRequest,
    ModelUnavailable,
    Stage,
)
from assessoria.shared.domain.permissions import Permission
from assessoria.shared.domain.prompts import PROMPTS

from ..domain.models import MAX_EXAMPLE_LENGTH
from .ports import KnowledgeDirectory, KnowledgeSearch

SAMPLE_PASSAGES = 8
PASSAGE_LENGTH = 1200
EXAMPLES = 6


def suggestion_request(name: str, excerpts: str) -> LlmRequest:
    """O pedido da sugestão: assuntos e perguntas de exemplo, a partir dos trechos dos documentos."""
    system = (
        "Você ajuda uma empresa a configurar um assistente de atendimento. Pelos trechos dos documentos "
        "abaixo, escreva:\n"
        "- intent: em uma ou duas frases (até 280 caracteres), sobre o que esse assistente atende, citando "
        "os assuntos concretos que os documentos cobrem;\n"
        f"- examples: {EXAMPLES} perguntas variadas, curtas, do jeito que um cliente escreveria (sem "
        "repetir o nome do assistente), que esses documentos respondem.\n"
        "Escreva em português do Brasil, sem markdown.\n\n"
        f"Nome do assistente: {name.strip() or '(sem nome ainda)'}\n\n"
        f"Trechos dos documentos:\n{excerpts}"
    )
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {"intent": {"type": "string"}, "examples": {"type": "array", "items": {"type": "string"}}},
        "required": ["intent", "examples"],
        "additionalProperties": False,
    }
    return PROMPTS.stamp(
        "sugestao",
        LlmRequest(
            system,
            (LlmMessage("user", "Sugira os assuntos e as perguntas."),),
            schema=schema,
            max_tokens=2048,
            effort=Effort.LOW,
        ),
    )


PROMPTS.register("sugestao", lambda: suggestion_request("Assistente", "[Documento (Base)]\nTrecho."))


@dataclass(frozen=True, slots=True)
class Suggestion:
    intent: str
    examples: tuple[str, ...]


class SuggestionService:
    def __init__(self, model: LanguageModel, knowledge: KnowledgeSearch, directory: KnowledgeDirectory) -> None:
        self._model = model
        self._knowledge = knowledge
        self._directory = directory

    async def suggest(self, actor: Actor, name: str, base_ids: Sequence[str]) -> Suggestion:
        if Permission.AGENTS_MANAGE not in actor.permissions:
            raise Forbidden()
        company_id = actor.company.id
        if not base_ids:
            raise InvalidInput("Escolha pelo menos uma base para a IA sugerir.", code="no_bases")
        known = await self._directory.bases(company_id)
        usable = [b for b in dict.fromkeys(base_ids) if b in known and not known[b].internal]
        if not usable:
            raise InvalidInput("Escolha bases que existem e não são internas.", code="no_bases")
        passages = await self._knowledge.sample(company_id, usable, SAMPLE_PASSAGES)
        if not passages:
            raise InvalidInput(
                "Essas bases ainda não têm documentos prontos. Envie os documentos e espere a leitura terminar.",
                code="no_documents",
            )
        excerpts = "\n\n".join(
            f"[{p.title} ({p.base_name})]\n{' '.join(p.text.split())[:PASSAGE_LENGTH]}" for p in passages
        )
        request = suggestion_request(name, excerpts)
        try:
            result = await self._model.generate(CallContext(company_id, Stage.SPECIALISTS), request)
        except ModelUnavailable:
            raise InvalidInput(
                "Não conseguimos sugerir agora. Confira os modelos na tela de IA e tente de novo.",
                code="suggestion_unavailable",
            ) from None
        data = result.data or {}
        intent = " ".join(str(data.get("intent") or "").split())[:300]
        examples = tuple(
            dict.fromkeys(
                " ".join(str(e).split())[:MAX_EXAMPLE_LENGTH] for e in data.get("examples") or [] if str(e).strip()
            )
        )[:EXAMPLES]
        if len(intent) < 15 or not examples:
            raise InvalidInput("A sugestão veio incompleta. Tente de novo.", code="suggestion_unavailable")
        return Suggestion(intent, examples)
