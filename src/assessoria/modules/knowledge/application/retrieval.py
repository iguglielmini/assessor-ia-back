"""Busca nos documentos para os assistentes (RAG).

A pergunta chega já redigida. Ela vira vetor pela etapa `embeddings` do `ModelGateway` (com
registro em `llm_usage`), e a busca só considera documentos que valem agora, das bases do
assistente e nunca de base interna (as regras estão no repositório de trechos).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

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
        if not base_ids or not question.strip():
            return []
        ctx = CallContext(company_id, Stage.EMBEDDINGS, conversation_id, run_id, agent_id)
        try:
            embeddings = await self._model.embed(ctx, [question])
        except ModelUnavailable:
            log.warning("busca nos documentos indisponível: nenhum modelo de embeddings respondeu")
            return []
        query = SearchQuery(
            company_id=company_id,
            base_ids=base_ids,
            vector=embeddings.vectors[0],
            embedding_model=embeddings.model_id,
            now=self._clock.now(),
            limit=TOP_K,
        )
        async with self._uow() as uow:
            return list(await uow.chunks.search(query))
