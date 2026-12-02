"""Canais por onde o cliente final fala com a empresa. Por enquanto, o Telegram.

O token do bot é segredo da empresa: fica cifrado no banco e nunca volta inteiro para a tela.
O último chat que falou com o bot (para o "Enviar teste") também é dado pessoal e fica cifrado.
Os eventos dos canais nunca guardam o conteúdo das mensagens nem o nome de quem escreveu.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

#: Formato do token do BotFather: número do bot, dois-pontos e o segredo.
TELEGRAM_TOKEN = re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{30,40}$")


class ChannelStatus(StrEnum):
    CONNECTED = "connected"
    #: O Telegram recusou o token (trocado no BotFather, por exemplo): precisa conectar de novo.
    ERROR = "error"


class EventKind(StrEnum):
    RECEIVED = "received"
    REPLIED = "replied"
    SEND_FAILED = "send_failed"
    CONNECTED = "connected"
    TEST_SENT = "test_sent"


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
