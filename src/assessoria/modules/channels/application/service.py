"""Casos de uso da tela de Canais. Só o administrador (`channels:manage`).

Telegram: validar o token (`getMe`), conectar (guarda cifrado e começa a ler as mensagens),
enviar um teste para quem falou com o bot por último e desconectar.

WhatsApp (Sandbox do Twilio): salvar as credenciais (conferidas no Twilio antes, guardadas
cifradas), verificar que a primeira mensagem chegou pelo webhook, enviar um teste para o último
número que falou com o Sandbox e desconectar. O chat do site (widget) está sempre ativo.
"""

from __future__ import annotations

import secrets
from collections.abc import Sequence
from dataclasses import dataclass, replace

from assessoria.modules.identity.domain.models import Actor
from assessoria.shared.domain.errors import Conflict, Forbidden, InvalidInput
from assessoria.shared.domain.ids import new_id
from assessoria.shared.domain.permissions import Permission
from assessoria.shared.domain.ports import Clock

from ..domain.models import (
    TELEGRAM_TOKEN,
    TWILIO_ACCOUNT_SID,
    TWILIO_JOIN_CODE,
    ChannelEvent,
    ChannelStatus,
    EventKind,
    TelegramConnection,
    WhatsappConnection,
    mask_phone,
)
from .ports import (
    ChannelsUnitOfWorkFactory,
    TelegramApi,
    TelegramBot,
    TelegramRejected,
    TelegramUnavailable,
    TwilioApi,
    TwilioRefused,
    TwilioRejected,
    TwilioUnavailable,
)
from .telegram import TELEGRAM, send_text
from .whatsapp import WHATSAPP, WhatsappSender, refused_reason

#: Número fixo do Sandbox do WhatsApp no Twilio.
TWILIO_SANDBOX_NUMBER = "+1 415 523 8886"
TEST_TEXT = "Teste do AssessorIA: o Telegram está conectado e as respostas chegam por aqui."
WHATSAPP_TEST_TEXT = "Teste do AssessorIA: o WhatsApp está conectado e as respostas chegam por aqui."
NOT_JOINED_MESSAGE = (
    "Ainda não chegou nenhuma mensagem do Sandbox. Confira se o endereço está colado no Twilio, mande o join e "
    "depois um oi do celular. Então verifique de novo."
)
MAX_EVENTS = 100


@dataclass(frozen=True, slots=True)
class ChannelsView:
    telegram: TelegramConnection | None
    whatsapp: WhatsappConnection | None
    #: Endereço que a pessoa cola no Sandbox do Twilio (vazio antes de salvar as credenciais).
    whatsapp_webhook_url: str


class ChannelsService:
    def __init__(
        self,
        uow: ChannelsUnitOfWorkFactory,
        telegram: TelegramApi,
        twilio: TwilioApi,
        clock: Clock,
        public_api_url: str,
    ) -> None:
        self._uow = uow
        self._telegram = telegram
        self._twilio = twilio
        self._whatsapp = WhatsappSender(twilio, public_api_url)
        self._clock = clock
        self._public_api_url = public_api_url.rstrip("/")

    def webhook_url(self, key: str) -> str:
        return f"{self._public_api_url}/webhooks/twilio/whatsapp/{key}"

    async def status(self, actor: Actor) -> ChannelsView:
        _require(actor)
        return await self._view(actor.company.id)

    async def _view(self, company_id: str) -> ChannelsView:
        async with self._uow() as uow:
            telegram = await uow.telegram.get(company_id)
            whatsapp = await uow.whatsapp.get(company_id)
        return ChannelsView(telegram, whatsapp, self.webhook_url(whatsapp.webhook_key) if whatsapp else "")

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
        return await self._view(company_id)

    # ---------- WhatsApp ----------

    async def save_twilio(self, actor: Actor, account_sid: str, auth_token: str, join_code: str) -> ChannelsView:
        """Confere as credenciais no Twilio e guarda cifradas. O canal fica esperando a primeira mensagem."""
        _require(actor)
        account_sid, auth_token = account_sid.strip(), auth_token.strip()
        join_code = join_code.strip().lower().removeprefix("join").strip()
        if not TWILIO_ACCOUNT_SID.match(account_sid):
            raise InvalidInput("O Account SID começa com AC. Copie do painel do Twilio.", code="invalid_account_sid")
        if len(auth_token) < 16:
            raise InvalidInput("Cole o Auth Token completo do painel do Twilio.", code="invalid_auth_token")
        if not TWILIO_JOIN_CODE.match(join_code):
            raise InvalidInput("Use as palavras depois de join, como mesa-azul.", code="invalid_join_code")
        try:
            await self._twilio.check_account(account_sid, auth_token)
        except TwilioRejected as error:
            raise InvalidInput(
                "O Twilio não aceitou essas credenciais. Confira o Account SID e o Auth Token no painel.",
                code="twilio_auth_failed",
            ) from error
        except TwilioUnavailable as error:
            raise _twilio_unavailable() from error
        company_id = actor.company.id
        async with self._uow() as uow:
            previous = await uow.whatsapp.get(company_id)
            same_account = previous is not None and previous.account_sid == account_sid
            connection = WhatsappConnection(
                company_id=company_id,
                account_sid=account_sid,
                auth_token=auth_token,
                join_code=join_code,
                # Mesma conta: a URL colada no Twilio continua valendo e quem já falou continua conhecido.
                webhook_key=previous.webhook_key if same_account and previous else secrets.token_urlsafe(18),
                status=ChannelStatus.SETUP,
                saved_at=self._clock.now(),
                joined=previous.joined if same_account and previous else (),
                last_message_at=previous.last_message_at if same_account and previous else None,
            )
            await uow.whatsapp.save(connection)
            await uow.commit()
        return await self._view(company_id)

    async def verify_whatsapp(self, actor: Actor) -> ChannelsView:
        """Conectado quando a primeira mensagem do Sandbox chegou pelo webhook, com assinatura válida."""
        _require(actor)
        company_id = actor.company.id
        async with self._uow() as uow:
            connection = await uow.whatsapp.get(company_id)
            if connection is None:
                raise Conflict("Salve os dados do Twilio antes de verificar.", code="missing_credentials")
            if connection.status is ChannelStatus.SETUP:
                if not connection.joined:
                    raise Conflict(NOT_JOINED_MESSAGE, code="not_joined")
                await uow.whatsapp.save(replace(connection, status=ChannelStatus.CONNECTED, error_message=None))
                summary = f"Sandbox recebendo mensagens de {mask_phone(connection.joined[0])}"
                await uow.events.add(self._event(company_id, EventKind.CONNECTED, summary, None, WHATSAPP))
                await uow.commit()
        return await self._view(company_id)

    async def send_test(self, actor: Actor, channel: str) -> str:
        """Manda uma mensagem de teste. Devolve para quem foi (nome no Telegram, número mascarado no WhatsApp)."""
        _require(actor)
        if channel == WHATSAPP:
            return await self._whatsapp_test(actor.company.id)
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

    async def _whatsapp_test(self, company_id: str) -> str:
        async with self._uow() as uow:
            connection = await uow.whatsapp.get(company_id)
        if connection is None or connection.status is not ChannelStatus.CONNECTED:
            raise Conflict("Conecte o canal antes de testar.", code="not_connected")
        number = connection.joined[0]  # conectado só depois que alguém mandou mensagem
        try:
            await self._whatsapp.send(connection, number, WHATSAPP_TEST_TEXT)
        except TwilioRejected as error:
            raise InvalidInput(
                "O Twilio recusou as credenciais. O Auth Token pode ter sido trocado. Salve os dados de novo.",
                code="twilio_auth_failed",
            ) from error
        except TwilioRefused as error:
            hint = (
                " Mande uma mensagem do celular para o Sandbox e teste de novo." if error.code in (63016, 63015) else ""
            )
            raise Conflict(
                f"O Twilio não entregou o teste: {refused_reason(error.code)}.{hint}", code="whatsapp_refused"
            ) from error
        except TwilioUnavailable as error:
            raise _twilio_unavailable() from error
        async with self._uow() as uow:
            await uow.events.add(self._event(company_id, EventKind.TEST_SENT, "Mensagem de teste", "Enviada", WHATSAPP))
            await uow.commit()
        return mask_phone(number)

    async def disconnect(self, actor: Actor, channel: str) -> ChannelsView:
        """Para de receber e apaga as credenciais. Desconectar o que já está desconectado não é erro."""
        _require(actor)
        company_id = actor.company.id
        async with self._uow() as uow:
            if channel == TELEGRAM and await uow.telegram.get(company_id) is not None:
                await uow.telegram.delete(company_id)
                await uow.commit()
            if channel == WHATSAPP and await uow.whatsapp.get(company_id) is not None:
                await uow.whatsapp.delete(company_id)
                await uow.commit()
        return await self._view(company_id)

    async def _bot(self, token: str) -> TelegramBot:
        if not TELEGRAM_TOKEN.match(token):
            raise InvalidInput("Esse texto não parece um token do BotFather.", code="invalid_token")
        try:
            return await self._telegram.get_me(token)
        except TelegramRejected as error:
            raise _rejected() from error
        except TelegramUnavailable as error:
            raise _unavailable() from error

    def _event(
        self, company_id: str, kind: EventKind, summary: str, result: str | None, channel: str = TELEGRAM
    ) -> ChannelEvent:
        return ChannelEvent(new_id("ev"), company_id, channel, kind, summary, result, self._clock.now())


def _rejected() -> InvalidInput:
    return InvalidInput(
        "O Telegram recusou esse token. Ele pode ter sido trocado no BotFather. Gere um novo com /token.",
        code="token_rejected",
    )


def _unavailable() -> InvalidInput:
    return InvalidInput(
        "Não conseguimos falar com o Telegram agora. Tente de novo em instantes.", code="telegram_unavailable"
    )


def _twilio_unavailable() -> InvalidInput:
    return InvalidInput(
        "Não conseguimos falar com o Twilio agora. Tente de novo em instantes.", code="twilio_unavailable"
    )


def _require(actor: Actor) -> None:
    if Permission.CHANNELS_MANAGE not in actor.permissions:
        raise Forbidden()
