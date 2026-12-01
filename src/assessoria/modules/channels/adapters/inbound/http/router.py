"""Rotas de leitura dos canais (`src/features/channels/types.ts`). Conectar vem na fatia de integrações."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query
from pydantic import Field

from assessoria.modules.channels.application.service import TWILIO_SANDBOX_NUMBER
from assessoria.modules.identity.adapters.inbound.http.dependencies import ActorDep, ContainerDep
from assessoria.shared.infrastructure.http.schemas import CamelModel, UtcDatetime

router = APIRouter(prefix="/channels", tags=["channels"])


class TelegramOut(CamelModel):
    status: Literal["disconnected", "connected", "error"] = "disconnected"
    bot_username: str | None = None
    bot_name: str | None = None
    token_masked: str | None = None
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


class ChannelEventOut(CamelModel):
    id: str
    at: UtcDatetime
    channel: str
    kind: str
    summary: str
    result: str


@router.get("")
async def get_channels(actor: ActorDep, container: ContainerDep) -> ChannelsOut:
    view = container.channels.status(actor)
    return ChannelsOut(
        telegram=TelegramOut(), whatsapp=WhatsappOut(webhook_url=view.whatsapp_webhook_url), internal=InternalOut()
    )


@router.get("/events")
async def get_events(
    actor: ActorDep, container: ContainerDep, limit: int = Query(20, ge=1, le=100)
) -> list[ChannelEventOut]:
    container.channels.events(actor)
    return []
