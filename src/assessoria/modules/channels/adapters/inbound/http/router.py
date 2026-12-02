"""Rotas dos canais (`src/features/channels/types.ts` e `src/lib/api/mock/channels.ts` do front).

Telegram: token cifrado e leitura contínua. WhatsApp: Sandbox do Twilio, com credenciais cifradas
e mensagens chegando pelo webhook (`webhooks.py`).
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query
from pydantic import Field

from assessoria.modules.channels.application.service import TWILIO_SANDBOX_NUMBER, ChannelsView
from assessoria.modules.channels.domain.models import ChannelEvent, mask_phone
from assessoria.modules.identity.adapters.inbound.http.dependencies import ActorDep, ContainerDep
from assessoria.shared.infrastructure.http.schemas import CamelModel, UtcDatetime

router = APIRouter(prefix="/channels", tags=["channels"])

ChannelName = Literal["telegram", "whatsapp"]


class TelegramOut(CamelModel):
    status: Literal["disconnected", "connected", "error"] = "disconnected"
    bot_username: str | None = None
    bot_name: str | None = None
    token_masked: str | None = None
    #: Recebendo mensagens. O nome vem do contrato; a leitura hoje é por `getUpdates`, não webhook.
    webhook_registered: bool = False
    last_event_at: UtcDatetime | None = None
    error_message: str | None = None


class WhatsappOut(CamelModel):
    status: Literal["disconnected", "setup", "connected", "error"] = "disconnected"
    account_sid_masked: str | None = None
    sandbox_number: str = TWILIO_SANDBOX_NUMBER
    join_code: str | None = None
    webhook_url: str
    joined_numbers: list[str] = Field(default_factory=list)
    last_event_at: UtcDatetime | None = None
    error_message: str | None = None


class InternalOut(CamelModel):
    status: Literal["active"] = "active"
    last_event_at: UtcDatetime | None = None


class ChannelsOut(CamelModel):
    telegram: TelegramOut
    whatsapp: WhatsappOut
    internal: InternalOut

    @classmethod
    def of(cls, view: ChannelsView) -> ChannelsOut:
        t = view.telegram
        telegram = (
            TelegramOut(
                status=t.status.value,
                bot_username=t.bot_username,
                bot_name=t.bot_name,
                token_masked=t.token_masked,
                webhook_registered=t.receiving,
                last_event_at=t.last_message_at,
                error_message=t.error_message,
            )
            if t
            else TelegramOut()
        )
        w = view.whatsapp
        whatsapp = (
            WhatsappOut(
                status=w.status.value,
                account_sid_masked=w.sid_masked,
                join_code=w.join_code,
                webhook_url=view.whatsapp_webhook_url,
                joined_numbers=[mask_phone(n) for n in w.joined],
                last_event_at=w.last_message_at,
                error_message=w.error_message,
            )
            if w
            else WhatsappOut(webhook_url=view.whatsapp_webhook_url)
        )
        return cls(telegram=telegram, whatsapp=whatsapp, internal=InternalOut())


class ChannelEventOut(CamelModel):
    id: str
    at: UtcDatetime
    channel: str
    kind: str
    summary: str
    result: str | None

    @classmethod
    def of(cls, event: ChannelEvent) -> ChannelEventOut:
        return cls(
            id=event.id,
            at=event.at,
            channel=event.channel,
            kind=event.kind.value,
            summary=event.summary,
            result=event.result,
        )


class TelegramTokenIn(CamelModel):
    token: str = Field(max_length=100)


class TwilioCredentialsIn(CamelModel):
    account_sid: str = Field(max_length=64)
    auth_token: str = Field(max_length=128)
    join_code: str = Field(max_length=64)


class TelegramBotOut(CamelModel):
    bot_username: str
    bot_name: str


class TestResultOut(CamelModel):
    sent_to: str


@router.get("")
async def get_channels(actor: ActorDep, container: ContainerDep) -> ChannelsOut:
    return ChannelsOut.of(await container.channels.status(actor))


@router.get("/events")
async def get_events(
    actor: ActorDep, container: ContainerDep, limit: int = Query(20, ge=1, le=100)
) -> list[ChannelEventOut]:
    return [ChannelEventOut.of(e) for e in await container.channels.events(actor, limit)]


@router.post("/telegram/validate")
async def validate_telegram(body: TelegramTokenIn, actor: ActorDep, container: ContainerDep) -> TelegramBotOut:
    bot = await container.channels.validate_telegram(actor, body.token)
    return TelegramBotOut(bot_username=bot.username, bot_name=bot.name)


@router.post("/telegram")
async def connect_telegram(body: TelegramTokenIn, actor: ActorDep, container: ContainerDep) -> ChannelsOut:
    return ChannelsOut.of(await container.channels.connect_telegram(actor, body.token))


@router.post("/whatsapp")
async def save_twilio(body: TwilioCredentialsIn, actor: ActorDep, container: ContainerDep) -> ChannelsOut:
    view = await container.channels.save_twilio(actor, body.account_sid, body.auth_token, body.join_code)
    return ChannelsOut.of(view)


@router.post("/whatsapp/verify")
async def verify_whatsapp(actor: ActorDep, container: ContainerDep) -> ChannelsOut:
    return ChannelsOut.of(await container.channels.verify_whatsapp(actor))


@router.post("/{channel}/test")
async def send_test(channel: ChannelName, actor: ActorDep, container: ContainerDep) -> TestResultOut:
    return TestResultOut(sent_to=await container.channels.send_test(actor, channel))


@router.delete("/{channel}")
async def disconnect(channel: ChannelName, actor: ActorDep, container: ContainerDep) -> ChannelsOut:
    return ChannelsOut.of(await container.channels.disconnect(actor, channel))
