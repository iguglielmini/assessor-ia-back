"""Entrega das mensagens da equipe (caixa de Conversas) pelo canal da conversa.

Implementa o `MessageSender` do módulo de conversas. Chat do site: a mensagem já está gravada e o
widget busca as novas. Telegram: sai pelo bot conectado da empresa. WhatsApp: sai pelo Sandbox do
Twilio. Falha ou canal desconectado vira evento `send_failed` na tela de Canais.
"""

from __future__ import annotations

import logging

from assessoria.modules.channels.application.ports import (
    ChannelsUnitOfWorkFactory,
    TelegramApi,
    TelegramRejected,
    TelegramUnavailable,
    TwilioApi,
    TwilioRefused,
    TwilioRejected,
    TwilioUnavailable,
)
from assessoria.modules.channels.application.telegram import TELEGRAM, send_text
from assessoria.modules.channels.application.whatsapp import WHATSAPP, WhatsappSender, refused_reason
from assessoria.modules.channels.domain.models import ChannelEvent, EventKind
from assessoria.modules.conversations.domain.models import Channel, Contact, Conversation, Message
from assessoria.shared.domain.ids import new_id
from assessoria.shared.domain.ports import Clock

logger = logging.getLogger(__name__)


class ChannelSender:
    def __init__(
        self,
        uow: ChannelsUnitOfWorkFactory,
        telegram: TelegramApi,
        twilio: TwilioApi,
        clock: Clock,
        public_api_url: str = "",
    ) -> None:
        self._uow = uow
        self._telegram = telegram
        self._whatsapp = WhatsappSender(twilio, public_api_url)
        self._clock = clock

    async def send(self, conversation: Conversation, contact: Contact, message: Message) -> None:
        if conversation.channel is Channel.TELEGRAM:
            await self._telegram_send(conversation, contact, message)
        elif conversation.channel is Channel.WHATSAPP:
            await self._whatsapp_send(conversation, contact, message)

    async def _telegram_send(self, conversation: Conversation, contact: Contact, message: Message) -> None:
        company_id = conversation.company_id
        async with self._uow() as uow:
            connection = await uow.telegram.get(company_id)
        if connection is None or not connection.receiving:
            await self._event(company_id, TELEGRAM, EventKind.SEND_FAILED, "O Telegram não está conectado")
            return
        try:
            await send_text(self._telegram, connection.token, contact.handle, message.text)
        except (TelegramUnavailable, TelegramRejected):
            logger.warning("falha ao enviar pelo Telegram (conversa %s, mensagem %s)", conversation.id, message.id)
            await self._event(company_id, TELEGRAM, EventKind.SEND_FAILED, "Não foi entregue")
            return
        await self._event(company_id, TELEGRAM, EventKind.REPLIED, "Entregue")

    async def _whatsapp_send(self, conversation: Conversation, contact: Contact, message: Message) -> None:
        company_id = conversation.company_id
        async with self._uow() as uow:
            connection = await uow.whatsapp.get(company_id)
        if connection is None or not connection.receiving:
            await self._event(company_id, WHATSAPP, EventKind.SEND_FAILED, "O WhatsApp não está conectado")
            return
        try:
            await self._whatsapp.send(connection, contact.handle, message.text)
        except TwilioRefused as error:
            await self._event(
                company_id, WHATSAPP, EventKind.SEND_FAILED, f"Não foi entregue: {refused_reason(error.code)}"
            )
            return
        except (TwilioUnavailable, TwilioRejected):
            logger.warning("falha ao enviar pelo WhatsApp (conversa %s, mensagem %s)", conversation.id, message.id)
            await self._event(company_id, WHATSAPP, EventKind.SEND_FAILED, "Não foi entregue")
            return
        await self._event(company_id, WHATSAPP, EventKind.REPLIED, "Enviada")

    async def _event(self, company_id: str, channel: str, kind: EventKind, result: str) -> None:
        event = ChannelEvent(new_id("ev"), company_id, channel, kind, "Resposta da equipe", result, self._clock.now())
        async with self._uow() as uow:
            await uow.events.add(event)
            await uow.commit()
