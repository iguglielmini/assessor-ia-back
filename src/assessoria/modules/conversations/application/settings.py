"""Como o assessor se apresenta ao cliente: o nome e o link da política de privacidade.

Os dois entram no aviso de privacidade da primeira mensagem (CLAUDE.md, LGPD, regra 8), então a tela
mostra uma prévia do aviso. Só quem tem `company:manage` (administrador).
"""

from __future__ import annotations

from dataclasses import replace

from assessoria.modules.identity.domain.models import Actor
from assessoria.shared.domain.errors import Forbidden, InvalidInput
from assessoria.shared.domain.ids import new_id
from assessoria.shared.domain.permissions import Permission

from ..domain.models import ChatSettings
from .ports import ConversationUnitOfWorkFactory

MAX_ASSISTANT_NAME = 40
MAX_URL = 500
DEFAULT_ASSISTANT_NAME = "Assessor"


class ChatSettingsService:
    def __init__(self, uow: ConversationUnitOfWorkFactory) -> None:
        self._uow = uow

    async def get(self, actor: Actor) -> ChatSettings:
        _require(actor)
        async with self._uow() as uow:
            return await uow.chat_settings.get(actor.company.id) or _default(actor.company.id)

    async def update(self, actor: Actor, assistant_name: str, privacy_policy_url: str | None) -> ChatSettings:
        _require(actor)
        name = " ".join(assistant_name.split())
        if not 2 <= len(name) <= MAX_ASSISTANT_NAME:
            raise InvalidInput(
                f"Dê ao assessor um nome de 2 a {MAX_ASSISTANT_NAME} caracteres.", code="invalid_assistant_name"
            )
        url = (privacy_policy_url or "").strip() or None
        if url is not None and (not url.startswith(("https://", "http://")) or len(url) > MAX_URL or " " in url):
            raise InvalidInput(
                "Informe o endereço completo da política, começando com https://.", code="invalid_policy_url"
            )
        async with self._uow() as uow:
            current = await uow.chat_settings.get(actor.company.id)
            if current is None:
                settings = replace(_default(actor.company.id), assistant_name=name, privacy_policy_url=url)
                await uow.chat_settings.add(settings)
            else:
                settings = replace(current, assistant_name=name, privacy_policy_url=url)
                await uow.chat_settings.save(settings)
            await uow.commit()
        return settings


def _require(actor: Actor) -> None:
    if Permission.COMPANY_MANAGE not in actor.permissions:
        raise Forbidden()


def _default(company_id: str) -> ChatSettings:
    """Empresa que ainda não configurou o chat: um nome genérico e uma chave de widget nova."""
    return ChatSettings(company_id, DEFAULT_ASSISTANT_NAME, None, new_id("wk"), ())
