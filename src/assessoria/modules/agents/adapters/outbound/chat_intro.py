"""A apresentação do assessor vem das Configurações do chat (módulo de conversas)."""

from __future__ import annotations

from assessoria.modules.conversations.application.ports import ConversationUnitOfWorkFactory


class ChatIntro:
    def __init__(self, uow: ConversationUnitOfWorkFactory) -> None:
        self._uow = uow

    async def introduction(self, company_id: str) -> str:
        async with self._uow() as uow:
            settings = await uow.chat_settings.get(company_id)
        return settings.privacy_notice() if settings is not None else ""
