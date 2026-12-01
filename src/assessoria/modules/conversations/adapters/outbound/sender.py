"""Entrega de mensagens ao cliente.

Chat do site: a mensagem já está gravada e o widget busca as novas, então não há o que enviar.
Telegram e WhatsApp entram na fatia de canais; até lá, a mensagem fica gravada e o envio é
registrado como pendente (sem o conteúdo no log).
"""

from __future__ import annotations

import logging

from assessoria.modules.conversations.domain.models import Channel, Contact, Conversation, Message

logger = logging.getLogger(__name__)


class StoredOnlySender:
    async def send(self, conversation: Conversation, contact: Contact, message: Message) -> None:
        if conversation.channel is Channel.INTERNAL:
            return
        logger.warning(
            "envio pelo canal %s ainda não implementado (conversa %s, mensagem %s)",
            conversation.channel.value,
            conversation.id,
            message.id,
        )
