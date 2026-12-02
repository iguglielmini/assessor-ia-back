"""Casos de uso da tela de Canais. Só o administrador (`channels:manage`).

Telegram: validar o token (`getMe`), conectar (guarda cifrado e começa a ler as mensagens),
enviar um teste para quem falou com o bot por último e desconectar. O WhatsApp pelo Twilio vem
depois; até lá, aparece desconectado. O chat do site (widget) está sempre ativo.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from assessoria.modules.identity.domain.models import Actor
from assessoria.shared.domain.errors import Conflict, Forbidden, InvalidInput
from assessoria.shared.domain.ids import new_id
from assessoria.shared.domain.permissions import Permission
from assessoria.shared.domain.ports import Clock

from ..domain.models import TELEGRAM_TOKEN, ChannelEvent, ChannelStatus, EventKind, TelegramConnection
from .ports import ChannelsUnitOfWorkFactory, TelegramApi, TelegramBot, TelegramRejected, TelegramUnavailable
from .telegram import TELEGRAM, send_text

#: Número fixo do Sandbox do WhatsApp no Twilio.
TWILIO_SANDBOX_NUMBER = "+1 415 523 8886"
TEST_TEXT = "Teste do AssessorIA: o Telegram está conectado e as respostas chegam por aqui."
MAX_EVENTS = 100


@dataclass(frozen=True, slots=True)
class ChannelsView:
    telegram: TelegramConnection | None
    whatsapp_webhook_url: str


class ChannelsService:
    def __init__(
        self, uow: ChannelsUnitOfWorkFactory, telegram: TelegramApi, clock: Clock, public_api_url: str
    ) -> None:
        self._uow = uow
        self._telegram = telegram
        self._clock = clock
        self._public_api_url = public_api_url.rstrip("/")

    async def status(self, actor: Actor) -> ChannelsView:
        _require(actor)
        async with self._uow() as uow:
            telegram = await uow.telegram.get(actor.company.id)
        return ChannelsView(telegram, f"{self._public_api_url}/webhooks/twilio/whatsapp")

    async def events(self, actor: Actor, limit: int = 20) -> Sequence[ChannelEvent]:
        _require(actor)
        async with self._uow() as uow:
            return await uow.events.recent(actor.company.id, min(max(limit, 1), MAX_EVENTS))

    async def validate_telegram(self, actor: Actor, token: str) -> TelegramBot:
        _require(actor)
        return await self._bot(token.strip())

    async def connect_telegram(self, actor: Actor, token: str) -> ChannelsView:
        _require(actor)
        token = token.strip()
        bot = await self._bot(token)
        try:
            await self._telegram.delete_webhook(token)
        except TelegramRejected as error:  # pragma: no cover - o getMe acabou de aceitar o token
            raise _rejected() from error
        except TelegramUnavailable as error:
            raise _unavailable() from error
        now = self._clock.now()
        company_id = actor.company.id
        async with self._uow() as uow:
            previous = await uow.telegram.get(company_id)
            same_bot = previous is not None and previous.bot_username == bot.username
            connection = TelegramConnection(
                company_id=company_id,
                token=token,
                bot_username=bot.username,
                bot_name=bot.name,
                status=ChannelStatus.CONNECTED,
                connected_at=now,
                # Mesmo bot (token novo do BotFather): continua de onde parou e lembra quem falou por último.
                update_offset=previous.update_offset if same_bot and previous else 0,
                last_chat=previous.last_chat if same_bot and previous else None,
                last_message_at=previous.last_message_at if same_bot and previous else None,
            )
            await uow.telegram.save(connection)
            await uow.events.add(self._event(company_id, EventKind.CONNECTED, f"Bot @{bot.username} conectado", None))
            await uow.commit()
        return ChannelsView(connection, f"{self._public_api_url}/webhooks/twilio/whatsapp")

    async def send_test(self, actor: Actor, channel: str) -> str:
        """Manda uma mensagem de teste. Devolve para quem foi (o nome que a pessoa usa no Telegram)."""
        _require(actor)
        if channel != TELEGRAM:
            raise Conflict("Conecte o canal antes de testar.", code="not_connected")
        async with self._uow() as uow:
            connection = await uow.telegram.get(actor.company.id)
        if connection is None or not connection.receiving:
            raise Conflict("Conecte o canal antes de testar.", code="not_connected")
        if connection.last_chat is None:
            raise Conflict(
                f"Ninguém falou com o bot ainda. Mande /start para @{connection.bot_username} no Telegram e teste de "
                "novo.",
                code="no_chat",
            )
        try:
            await send_text(self._telegram, connection.token, connection.last_chat.chat_id, TEST_TEXT)
        except TelegramRejected as error:
            raise _rejected() from error
        except TelegramUnavailable as error:
            raise _unavailable() from error
        async with self._uow() as uow:
            await uow.events.add(self._event(actor.company.id, EventKind.TEST_SENT, "Mensagem de teste", "Entregue"))
            await uow.commit()
        return connection.last_chat.name or "a última pessoa que falou com o bot"

    async def disconnect(self, actor: Actor, channel: str) -> ChannelsView:
        """Para de ler e apaga o token. Desconectar o que já está desconectado não é erro."""
        _require(actor)
        async with self._uow() as uow:
            if channel == TELEGRAM and await uow.telegram.get(actor.company.id) is not None:
                await uow.telegram.delete(actor.company.id)
                await uow.commit()
            telegram = await uow.telegram.get(actor.company.id)
        return ChannelsView(telegram, f"{self._public_api_url}/webhooks/twilio/whatsapp")

    async def _bot(self, token: str) -> TelegramBot:
        if not TELEGRAM_TOKEN.match(token):
            raise InvalidInput("Esse texto não parece um token do BotFather.", code="invalid_token")
        try:
            return await self._telegram.get_me(token)
        except TelegramRejected as error:
            raise _rejected() from error
        except TelegramUnavailable as error:
            raise _unavailable() from error

    def _event(self, company_id: str, kind: EventKind, summary: str, result: str | None) -> ChannelEvent:
        return ChannelEvent(new_id("ev"), company_id, TELEGRAM, kind, summary, result, self._clock.now())


def _rejected() -> InvalidInput:
    return InvalidInput(
        "O Telegram recusou esse token. Ele pode ter sido trocado no BotFather. Gere um novo com /token.",
        code="token_rejected",
    )


def _unavailable() -> InvalidInput:
    return InvalidInput(
        "Não conseguimos falar com o Telegram agora. Tente de novo em instantes.", code="telegram_unavailable"
    )


def _require(actor: Actor) -> None:
    if Permission.CHANNELS_MANAGE not in actor.permissions:
        raise Forbidden()
