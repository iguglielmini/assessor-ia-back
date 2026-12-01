"""Conta as conversas do período pelo módulo de conversas, sem que `ai` conheça as tabelas dele."""

from __future__ import annotations

from datetime import datetime

from assessoria.modules.ai.application.ports import ConversationCounts
from assessoria.modules.conversations.application.ports import ConversationUnitOfWorkFactory


class InboxConversationStats:
    def __init__(self, uow: ConversationUnitOfWorkFactory) -> None:
        self._uow = uow

    async def counts(self, company_id: str, start: datetime, end: datetime) -> ConversationCounts:
        async with self._uow() as uow:
            total, resolved = await uow.conversations.counts(company_id, start, end)
        return ConversationCounts(total, resolved)
