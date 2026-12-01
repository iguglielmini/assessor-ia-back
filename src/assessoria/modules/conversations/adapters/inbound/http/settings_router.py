"""Rotas do assessor (tela Configurações): nome, link da política e a prévia do aviso de privacidade."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import Field

from assessoria.modules.conversations.domain.models import ChatSettings
from assessoria.modules.identity.adapters.inbound.http.dependencies import ActorDep, ContainerDep
from assessoria.shared.infrastructure.http.schemas import CamelModel

router = APIRouter(prefix="/chat-settings", tags=["chat-settings"])


class ChatSettingsOut(CamelModel):
    assistant_name: str
    privacy_policy_url: str | None
    #: O texto que o cliente recebe na primeira mensagem, com o nome e o link atuais.
    privacy_notice: str

    @classmethod
    def of(cls, settings: ChatSettings) -> ChatSettingsOut:
        return cls(
            assistant_name=settings.assistant_name,
            privacy_policy_url=settings.privacy_policy_url,
            privacy_notice=settings.privacy_notice(),
        )


class ChatSettingsIn(CamelModel):
    assistant_name: str = Field(max_length=200)
    privacy_policy_url: str | None = Field(default=None, max_length=1000)


@router.get("")
async def get_chat_settings(actor: ActorDep, container: ContainerDep) -> ChatSettingsOut:
    return ChatSettingsOut.of(await container.chat_settings.get(actor))


@router.put("")
async def save_chat_settings(body: ChatSettingsIn, actor: ActorDep, container: ContainerDep) -> ChatSettingsOut:
    settings = await container.chat_settings.update(actor, body.assistant_name, body.privacy_policy_url)
    return ChatSettingsOut.of(settings)
