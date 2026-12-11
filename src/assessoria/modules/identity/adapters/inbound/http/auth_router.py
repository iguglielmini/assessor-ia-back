"""Rotas de sessão. O token vai num cookie httpOnly; o corpo nunca o devolve."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response, status

from .dependencies import ActorDep, ContainerDep
from .schemas import LoginIn, PasswordIn, SessionUserOut

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login")
async def login(body: LoginIn, request: Request, response: Response, container: ContainerDep) -> SessionUserOut:
    # O IP entra no limite de tentativas. Atrás do Next, só é o do visitante com FORWARDED_ALLOW_IPS.
    client_ip = request.client.host if request.client else None
    result = await container.auth.login(body.email, body.password, client_ip)
    settings = container.settings
    response.set_cookie(
        settings.session_cookie_name,
        result.token,
        max_age=int(result.expires_in.total_seconds()),
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    return SessionUserOut.of(result.actor)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, response: Response, container: ContainerDep) -> None:
    name = container.settings.session_cookie_name
    await container.auth.logout(request.cookies.get(name))
    response.delete_cookie(name, path="/")


@router.get("/me")
async def me(actor: ActorDep) -> SessionUserOut:
    return SessionUserOut.of(actor)


@router.post("/password")
async def set_password(body: PasswordIn, actor: ActorDep, container: ContainerDep) -> SessionUserOut:
    return SessionUserOut.of(await container.auth.set_own_password(actor, body.password))
