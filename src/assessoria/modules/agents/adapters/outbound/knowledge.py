"""Os agentes consultando o módulo de conhecimento: a busca nos documentos e a lista de bases."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence

from assessoria.modules.agents.application.ports import BaseInfo, Reference
from assessoria.modules.knowledge.application.ports import KnowledgeUnitOfWorkFactory
from assessoria.modules.knowledge.application.retrieval import Retriever
from assessoria.modules.knowledge.domain.models import Passage
from assessoria.shared.domain.injection import detect_in_document

log = logging.getLogger(__name__)


def _safe(passages: Sequence[Passage]) -> list[Passage]:
    """Tira o trecho que manda no bot ou fala com a IA (decisão 0025). O processamento já deixa esses
    trechos de fora; aqui é a segunda linha, para documentos lidos antes da proteção."""
    kept = [p for p in passages if detect_in_document(p.text) is None]
    if len(kept) < len(passages):
        log.warning("trechos com instrução para o assistente fora da resposta: %d", len(passages) - len(kept))
    return kept


class DocumentSearch:
    def __init__(self, retriever: Retriever) -> None:
        self._retriever = retriever

    async def search(
        self,
        company_id: str,
        base_ids: Sequence[str],
        question: str,
        *,
        run_id: str,
        conversation_id: str | None,
        agent_id: str,
    ) -> list[Reference]:
        passages = await self._retriever.search(
            company_id, base_ids, question, conversation_id=conversation_id, run_id=run_id, agent_id=agent_id
        )
        return [Reference(p.document_id, p.title, p.base_name, p.text) for p in _safe(passages)]

    async def peek(
        self,
        company_id: str,
        groups: Mapping[str, Sequence[str]],
        question: str,
        *,
        run_id: str,
        conversation_id: str | None,
    ) -> dict[str, Reference]:
        found = await self._retriever.search_groups(
            company_id, groups, question, limit=1, conversation_id=conversation_id, run_id=run_id
        )
        safe = {agent: _safe(p) for agent, p in found.items()}
        return {
            agent: Reference(p[0].document_id, p[0].title, p[0].base_name, p[0].text) for agent, p in safe.items() if p
        }

    async def sample(self, company_id: str, base_ids: Sequence[str], limit: int) -> list[Reference]:
        passages = await self._retriever.sample(company_id, base_ids, limit)
        return [Reference(p.document_id, p.title, p.base_name, p.text) for p in _safe(passages)]


class BaseDirectory:
    def __init__(self, uow: KnowledgeUnitOfWorkFactory) -> None:
        self._uow = uow

    async def bases(self, company_id: str) -> dict[str, BaseInfo]:
        async with self._uow() as uow:
            return {b.id: BaseInfo(b.name, b.internal) for b in await uow.bases.list(company_id)}
