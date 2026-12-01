"""Dependências HTTP: o container da aplicação e o usuário da sessão (cookie httpOnly)."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from assessoria.container import Container
from assessoria.modules.identity.domain.models import Actor


def get_container(request: Request) -> Container:
    container: Container = request.app.state.container
    return container


ContainerDep = Annotated[Container, Depends(get_container)]


async def current_actor(request: Request, container: ContainerDep) -> Actor:
    token = request.cookies.get(container.settings.session_cookie_name)
    return await container.auth.authenticate(token)


ActorDep = Annotated[Actor, Depends(current_actor)]
