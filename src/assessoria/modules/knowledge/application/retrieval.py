"""Busca nos documentos para os assistentes (RAG).

A pergunta chega já redigida. Ela vira vetor pela etapa `embeddings` do `ModelGateway` (com
registro em `llm_usage`), e a busca só considera documentos que valem agora, das bases pedidas e
nunca de base interna (as regras estão no repositório de trechos).

- `search`: os trechos para um especialista responder.
- `search_groups`: o trecho mais próximo nas bases de **cada** assistente, com um vetor só. A Recepção
  usa para saber o que cada assistente sabe, e não depender só dos exemplos de perguntas.
- `sample`: o começo dos documentos de algumas bases, para a IA sugerir assuntos e perguntas.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence

from assessoria.shared.domain.llm import CallContext, LanguageModel, ModelUnavailable, Stage
from assessoria.shared.domain.ports import Clock

from ..domain.models import Passage
from .ports import KnowledgeUnitOfWorkFactory, SearchQuery

log = logging.getLogger(__name__)

TOP_K = 5


class Retriever:
    def __init__(self, uow: KnowledgeUnitOfWorkFactory, model: LanguageModel, clock: Clock) -> None:
        self._uow = uow
        self._model = model
        self._clock = clock

    async def search(
        self,
        company_id: str,
        base_ids: Sequence[str],
        question: str,
        *,
        conversation_id: str | None = None,
        run_id: str | None = None,
        agent_id: str | None = None,
    ) -> list[Passage]:
        found = await self.search_groups(
            company_id,
            {"": base_ids},
            question,
            limit=TOP_K,
            conversation_id=conversation_id,
            run_id=run_id,
            agent_id=agent_id,
        )
        return found.get("", [])

    async def search_groups(
        self,
        company_id: str,
        groups: Mapping[str, Sequence[str]],
        question: str,
        *,
        limit: int,
        conversation_id: str | None = None,
        run_id: str | None = None,
        agent_id: str | None = None,
    ) -> dict[str, list[Passage]]:
        """Os trechos mais próximos em cada grupo de bases. Sem modelo de embeddings, volta vazio."""
        groups = {key: bases for key, bases in groups.items() if bases}
        if not groups or not question.strip():
            return {}
        ctx = CallContext(company_id, Stage.EMBEDDINGS, conversation_id, run_id, agent_id)
        try:
            embeddings = await self._model.embed(ctx, [question])
        except ModelUnavailable:
            log.warning("busca nos documentos indisponível: nenhum modelo de embeddings respondeu")
            return {}
        now = self._clock.now()
        found: dict[str, list[Passage]] = {}
        async with self._uow() as uow:
            for key, bases in groups.items():
                query = SearchQuery(company_id, bases, embeddings.vectors[0], embeddings.model_id, now, limit)
                found[key] = list(await uow.chunks.search(query))
        return found

    async def sample(self, company_id: str, base_ids: Sequence[str], limit: int) -> list[Passage]:
        if not base_ids:
            return []
        async with self._uow() as uow:
            return list(await uow.chunks.sample(company_id, base_ids, self._clock.now(), limit))
