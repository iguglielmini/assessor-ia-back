"""Portas do módulo de canais."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from types import TracebackType
from typing import Protocol, Self

from ..domain.models import ChannelEvent, TelegramConnection, WhatsappConnection

# ---------- Telegram ----------


@dataclass(frozen=True, slots=True)
class TelegramBot:
    username: str
    name: str


@dataclass(frozen=True, slots=True)
class TelegramUpdate:
    """Uma atualização do `getUpdates`. Sem `chat_id`, não é mensagem de cliente (ex.: bot adicionado)."""

    update_id: int
    chat_id: str | None = None
    name: str = ""
    #: None quando a mensagem não é texto (foto, áudio, figurinha).
    text: str | None = None


class TelegramRejected(Exception):
    """O Telegram recusou o token: inválido, revogado ou trocado no BotFather."""


class TelegramUnavailable(Exception):
    """Não deu para falar com o Telegram agora (rede, limite, instabilidade)."""


class TelegramApi(Protocol):
    """A API de bots do Telegram. As mensagens de erro nunca carregam o token."""

    async def get_me(self, token: str) -> TelegramBot: ...
    async def delete_webhook(self, token: str) -> None:
        """A leitura é por `getUpdates`, que não funciona com webhook registrado."""
        ...

    async def get_updates(self, token: str, offset: int, wait_seconds: int) -> list[TelegramUpdate]: ...
    async def send_message(self, token: str, chat_id: str, html: str) -> None: ...


# ---------- Twilio (WhatsApp) ----------


class TwilioRejected(Exception):
    """O Twilio recusou as credenciais (Account SID ou Auth Token errados ou trocados)."""


class TwilioUnavailable(Exception):
    """Não deu para falar com o Twilio agora (rede, limite, instabilidade)."""


class TwilioRefused(Exception):
    """O Twilio recusou esta mensagem. `code` é o código de erro dele (ex.: 63016, fora das 24 horas)."""

    def __init__(self, code: int | None) -> None:
        super().__init__(f"twilio {code}")
        self.code = code


class TwilioApi(Protocol):
    """A API REST do Twilio. As mensagens de erro nunca carregam credenciais, número nem texto."""

    async def check_account(self, account_sid: str, auth_token: str) -> None: ...
    async def send_whatsapp(
        self, account_sid: str, auth_token: str, to: str, body: str, status_callback: str | None
    ) -> None:
        """`to` em E.164 ("+5583..."); o envio sai do número do Sandbox."""
        ...


# ---------- conversas ----------


@dataclass(frozen=True, slots=True)
class Inbound:
    """O resultado de uma mensagem do cliente no atendimento."""

    #: O que mandar de volta ao cliente, na ordem (aviso de privacidade, resposta do agente).
    replies: list[str] = field(default_factory=list)
    #: A conversa foi para a fila da equipe nesta mensagem.
    handed_off: bool = False


class CustomerInbox(Protocol):
    """A conversa com o cliente, no módulo de conversas: a mesma regra do chat do site."""

    async def receive(self, company_id: str, channel: str, handle: str, name: str, text: str) -> Inbound: ...


# ---------- persistência ----------


class TelegramRepository(Protocol):
    async def get(self, company_id: str) -> TelegramConnection | None: ...
    async def connected(self) -> Sequence[str]:
        """As empresas com o Telegram recebendo mensagens."""
        ...

    async def save(self, connection: TelegramConnection) -> None: ...
    async def delete(self, company_id: str) -> None: ...


class WhatsappRepository(Protocol):
    async def get(self, company_id: str) -> WhatsappConnection | None: ...
    async def by_webhook_key(self, key: str) -> WhatsappConnection | None: ...
    async def save(self, connection: WhatsappConnection) -> None: ...
    async def delete(self, company_id: str) -> None: ...


class InboundIdRepository(Protocol):
    """Ids das mensagens já recebidas pelo webhook, para ignorar os reenvios do provedor."""

    async def remember(self, key: str, company_id: str, at: datetime) -> bool:
        """Guarda o id. Devolve False se ele já tinha chegado antes."""
        ...

    async def forget_before(self, at: datetime) -> None: ...


class EventRepository(Protocol):
    async def add(self, event: ChannelEvent) -> None: ...
    async def recent(self, company_id: str, limit: int) -> Sequence[ChannelEvent]:
        """Do mais recente para o mais antigo."""
        ...


class ChannelsUnitOfWork(Protocol):
    @property
    def telegram(self) -> TelegramRepository: ...
    @property
    def whatsapp(self) -> WhatsappRepository: ...
    @property
    def inbound_ids(self) -> InboundIdRepository: ...
    @property
    def events(self) -> EventRepository: ...

    async def __aenter__(self) -> Self: ...
    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None: ...
    async def commit(self) -> None: ...


class ChannelsUnitOfWorkFactory(Protocol):
    def __call__(self) -> ChannelsUnitOfWork: ...
