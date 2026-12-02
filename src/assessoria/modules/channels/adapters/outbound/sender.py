"""Entrega das mensagens da equipe (caixa de Conversas) pelo canal da conversa.

Implementa o `MessageSender` do módulo de conversas. Chat do site: a mensagem já está gravada e o
widget busca as novas. Telegram: sai pelo bot conectado da empresa. WhatsApp: chega com o Twilio;
até lá, fica gravada e o envio é registrado como pendente.
"""

from __future__ import annotations

import logging

from assessoria.modules.channels.application.ports import (
    ChannelsUnitOfWorkFactory,
    TelegramApi,
    TelegramRejected,
    TelegramUnavailable,
)
from assessoria.modules.channels.application.telegram import TELEGRAM, send_text
from assessoria.modules.channels.domain.models import ChannelEvent, EventKind
from assessoria.modules.conversations.domain.models import Channel, Contact, Conversation, Message
from assessoria.shared.domain.ids import new_id
from assessoria.shared.domain.ports import Clock

logger = logging.getLogger(__name__)


class ChannelSender:
    def __init__(self, uow: ChannelsUnitOfWorkFactory, telegram: TelegramApi, clock: Clock) -> None:
        self._uow = uow
        self._telegram = telegram
        self._clock = clock

    async def send(self, conversation: Conversation, contact: Contact, message: Message) -> None:
        if conversation.channel is Channel.INTERNAL:
            return
        if conversation.channel is not Channel.TELEGRAM:
            logger.warning(
                "envio pelo canal %s ainda não implementado (conversa %s, mensagem %s)",
                conversation.channel.value,
                conversation.id,
                message.id,
            )
            return
        async with self._uow() as uow:
            connection = await uow.telegram.get(conversation.company_id)
        if connection is None or not connection.receiving:
            await self._event(conversation.company_id, EventKind.SEND_FAILED, "O Telegram não está conectado")
            return
        try:
            await send_text(self._telegram, connection.token, contact.handle, message.text)
        except (TelegramUnavailable, TelegramRejected):
            logger.warning("falha ao enviar pelo Telegram (conversa %s, mensagem %s)", conversation.id, message.id)
            await self._event(conversation.company_id, EventKind.SEND_FAILED, "Não foi entregue")
            return
        await self._event(conversation.company_id, EventKind.REPLIED, "Entregue")

    async def _event(self, company_id: str, kind: EventKind, result: str) -> None:
        event = ChannelEvent(new_id("ev"), company_id, TELEGRAM, kind, "Resposta da equipe", result, self._clock.now())
        async with self._uow() as uow:
            await uow.events.add(event)
            await uow.commit()
