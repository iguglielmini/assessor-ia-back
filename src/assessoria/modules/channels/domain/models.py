"""Canais por onde o cliente final fala com a empresa: Telegram e WhatsApp (Sandbox do Twilio).

O token do bot e as credenciais do Twilio são segredo da empresa: ficam cifrados no banco e nunca
voltam inteiros para a tela. Quem falou com o bot por último e os números que entraram no Sandbox
(para o "Enviar teste") são dados pessoais e também ficam cifrados. Os eventos dos canais nunca
guardam o conteúdo das mensagens, o nome nem o número de quem escreveu.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

#: Formato do token do BotFather: número do bot, dois-pontos e o segredo.
TELEGRAM_TOKEN = re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{30,40}$")
#: Account SID do Twilio: começa com AC (igual à validação do front).
TWILIO_ACCOUNT_SID = re.compile(r"^AC[a-zA-Z0-9]{8,32}$")
#: As palavras depois de "join" no Sandbox, como "tight-deeply".
TWILIO_JOIN_CODE = re.compile(r"^[a-z]+(-[a-z]+)+$")
#: Quantos números que falaram com o Sandbox a conexão lembra (o teste vai para o mais recente).
MAX_JOINED = 5


class ChannelStatus(StrEnum):
    #: WhatsApp: credenciais salvas, falta confirmar que o Sandbox está entregando mensagens.
    SETUP = "setup"
    CONNECTED = "connected"
    #: O Telegram recusou o token (trocado no BotFather, por exemplo): precisa conectar de novo.
    ERROR = "error"


class EventKind(StrEnum):
    RECEIVED = "received"
    REPLIED = "replied"
    #: O Twilio reenviou uma mensagem já recebida (ele reenvia quando não tem resposta a tempo).
    DUPLICATE = "duplicate"
    #: Pedido no webhook sem a assinatura do Twilio: não é processado.
    INVALID_SIGNATURE = "invalid_signature"
    UNCERTAIN_DELIVERY = "uncertain_delivery"
    SEND_FAILED = "send_failed"
    CONNECTED = "connected"
    TEST_SENT = "test_sent"
    #: A mídia que o cliente mandou não foi apagada da conta do Twilio (decisão 0017).
    MEDIA_NOT_DELETED = "media_not_deleted"


@dataclass(frozen=True, slots=True)
class TelegramChat:
    """Quem falou com o bot por último: o teste vai para essa pessoa."""

    chat_id: str
    name: str


@dataclass(frozen=True, slots=True)
class TelegramConnection:
    company_id: str
    token: str
    bot_username: str
    bot_name: str
    status: ChannelStatus
    connected_at: datetime
    #: Próxima atualização a pedir ao Telegram (`getUpdates`). Garante que nada é lido duas vezes.
    update_offset: int = 0
    error_message: str | None = None
    last_chat: TelegramChat | None = None
    last_message_at: datetime | None = None

    @property
    def token_masked(self) -> str:
        """Só os 4 últimos caracteres do token (CLAUDE.md, regra 11)."""
        return f"••••••{self.token[-4:]}"

    @property
    def receiving(self) -> bool:
        return self.status is ChannelStatus.CONNECTED


@dataclass(frozen=True, slots=True)
class ChannelEvent:
    """O que aconteceu num canal, para a tela de Canais. Sem conteúdo e sem nome de cliente."""

    id: str
    company_id: str
    channel: str
    kind: EventKind
    summary: str
    result: str | None
    at: datetime


@dataclass(frozen=True, slots=True)
class WhatsappConnection:
    """O Sandbox do WhatsApp no Twilio de uma empresa."""

    company_id: str
    account_sid: str
    auth_token: str
    join_code: str
    #: Parte aleatória da URL do webhook: identifica a empresa sem revelar o id dela.
    webhook_key: str
    status: ChannelStatus
    saved_at: datetime
    #: Números (E.164, "+5583...") que mandaram mensagem pelo Sandbox, do mais recente ao mais antigo.
    joined: tuple[str, ...] = ()
    last_message_at: datetime | None = None
    error_message: str | None = None

    @property
    def sid_masked(self) -> str:
        """Só os 4 últimos caracteres do Account SID (CLAUDE.md, regra 11)."""
        return f"AC••••{self.account_sid[-4:]}"

    @property
    def receiving(self) -> bool:
        """Responde as mensagens já na configuração: é a primeira mensagem que confirma a conexão."""
        return self.status in (ChannelStatus.SETUP, ChannelStatus.CONNECTED)


def mask_phone(number: str) -> str:
    """Telefone mascarado para a tela de Canais: "+55 83 ••••-7678"."""
    digits = re.sub(r"\D", "", number)
    if len(digits) >= 12:
        return f"+{digits[:2]} {digits[2:4]} ••••-{digits[-4:]}"
    return f"••••-{digits[-4:]}" if len(digits) >= 4 else "••••"
