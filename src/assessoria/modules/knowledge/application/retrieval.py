"""Busca nos documentos para os assistentes (RAG).

A pergunta chega já redigida. A busca é híbrida (decisão 0021): ela vira vetor pela etapa `embeddings`
do `ModelGateway` (com registro em `llm_usage`) e, ao lado, vira termos para a busca por palavra-chave;
as duas listas se juntam por RRF. Só entram documentos que valem agora, das bases pedidas e nunca de
base interna (as regras estão no repositório de trechos).

- `search`: os trechos para um especialista responder.
- `search_groups`: o trecho mais próximo nas bases de **cada** assistente, com um vetor só. A Recepção
  usa para saber o que cada assistente sabe, e não depender só dos exemplos de perguntas.
- `sample`: o começo dos documentos de algumas bases, para a IA sugerir assuntos e perguntas.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import replace

from assessoria.shared.domain.llm import CallContext, LanguageModel, ModelUnavailable, Stage
from assessoria.shared.domain.ports import Clock

from ..domain.keywords import fuse, query_terms
from ..domain.models import Passage
from .ports import KnowledgeUnitOfWorkFactory, SearchQuery

log = logging.getLogger(__name__)

TOP_K = 5
#: Quantos trechos cada metade da busca (vetor e palavra-chave) traz para a fusão, no mínimo.
CANDIDATES = 20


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
        """Os trechos mais relevantes em cada grupo de bases, pela busca híbrida.

        Vetor (sentido) e palavra-chave (termo exato) rodam lado a lado e se juntam por RRF. Sem modelo
        de embeddings, a palavra-chave sozinha ainda responde, em vez de a busca voltar vazia.
        """
        groups = {key: bases for key, bases in groups.items() if bases}
        if not groups or not question.strip():
            return {}
        ctx = CallContext(company_id, Stage.EMBEDDINGS, conversation_id, run_id, agent_id)
        vector: tuple[float, ...] = ()
        model_id = ""
        try:
            embeddings = await self._model.embed(ctx, [question])
            vector, model_id = tuple(embeddings.vectors[0]), embeddings.model_id
        except ModelUnavailable:
            log.warning("busca por vetor indisponível: nenhum modelo de embeddings respondeu; só palavra-chave")
        words = query_terms(question)
        if not vector and not words:
            return {}
        now = self._clock.now()
        candidates = max(limit, CANDIDATES)
        found: dict[str, list[Passage]] = {}
        async with self._uow() as uow:
            for key, bases in groups.items():
                query = SearchQuery(company_id, bases, vector, model_id, now, candidates, words)
                by_meaning = list(await uow.chunks.search(query)) if vector else []
                by_words = list(await uow.chunks.keyword_search(query)) if words else []
                fused = fuse([by_meaning, by_words], key=lambda p: (p.document_id, p.text), limit=limit)
                found[key] = [replace(p, score=round(score, 4)) for p, score in fused]
        return found

    async def sample(self, company_id: str, base_ids: Sequence[str], limit: int) -> list[Passage]:
        if not base_ids:
            return []
        async with self._uow() as uow:
            return list(await uow.chunks.sample(company_id, base_ids, self._clock.now(), limit))
