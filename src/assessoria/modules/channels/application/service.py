"""Canais, por enquanto só a leitura do estado, para a tela não quebrar sem o mock.

Telegram e WhatsApp aparecem desconectados; o chat interno (widget) está sempre ativo. Conectar,
verificar, enviar teste e os webhooks chegam na fatia de integrações (Twilio e Telegram).
Só o administrador (`channels:manage`).
"""

from __future__ import annotations

from dataclasses import dataclass

from assessoria.modules.identity.domain.models import Actor
from assessoria.shared.domain.errors import Forbidden
from assessoria.shared.domain.permissions import Permission

#: Número fixo do Sandbox do WhatsApp no Twilio.
TWILIO_SANDBOX_NUMBER = "+1 415 523 8886"


@dataclass(frozen=True, slots=True)
class ChannelsView:
    whatsapp_webhook_url: str


class ChannelsService:
    def __init__(self, public_api_url: str) -> None:
        self._public_api_url = public_api_url.rstrip("/")

    def status(self, actor: Actor) -> ChannelsView:
        _require(actor)
        return ChannelsView(f"{self._public_api_url}/webhooks/twilio/whatsapp")

    def events(self, actor: Actor) -> list[object]:
        _require(actor)
        return []


def _require(actor: Actor) -> None:
    if Permission.CHANNELS_MANAGE not in actor.permissions:
        raise Forbidden()
