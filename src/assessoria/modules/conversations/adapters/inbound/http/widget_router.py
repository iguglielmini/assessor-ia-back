"""Rotas públicas do chat que a empresa coloca no próprio site (widget).

Diferente do painel, aqui não há cookie da equipe:
- o visitante recebe um token em `POST /widget/{widgetKey}/sessions` e o manda em
  `Authorization: Bearer <token>` (cookie de terceiro é bloqueado pelos navegadores);
- o CORS vale só nestas rotas e só para os sites que a empresa cadastrou (`widget_origins`);
- cada visitante e cada IP têm um limite de requisições por minuto.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, FastAPI, Header, Request, Response
from fastapi.responses import JSONResponse

from assessoria.modules.identity.adapters.inbound.http.dependencies import ContainerDep
from assessoria.shared.domain.errors import RateLimited

from .schemas import MessageIn, WidgetMessageOut, WidgetMessagesOut, WidgetStartIn, WidgetStartOut

router = APIRouter(prefix="/widget/{widget_key}", tags=["widget"])

#: O widget atualiza a conversa a cada poucos segundos; ler pode mais que escrever.
POLL_LIMIT_PER_MINUTE = 120

AuthorizationHeader = Annotated[str | None, Header()]


def _token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer":
        return None
    return token.strip() or None


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "desconhecido"


def _limit(container: ContainerDep, *keys: str, limit: int | None = None) -> None:
    for key in keys:
        if not container.widget_limiter.allow(key, limit):
            raise RateLimited()


@router.post("/sessions", status_code=201)
async def start_session(
    widget_key: str, body: WidgetStartIn, request: Request, container: ContainerDep
) -> WidgetStartOut:
    _limit(container, f"ip:{_client_ip(request)}")
    started = await container.customer_chat.start_widget(widget_key, body.name)
    return WidgetStartOut(token=started.token, assistant_name=started.assistant_name)


@router.post("/messages")
async def send_message(
    widget_key: str,
    body: MessageIn,
    request: Request,
    container: ContainerDep,
    authorization: AuthorizationHeader = None,
) -> WidgetMessagesOut:
    token = _token(authorization)
    _limit(container, f"ip:{_client_ip(request)}", f"visitor:{token}")
    created = await container.customer_chat.widget_message(widget_key, token, body.text)
    return WidgetMessagesOut(messages=[WidgetMessageOut.of(m) for m in created])


@router.get("/messages")
async def list_messages(
    widget_key: str,
    request: Request,
    container: ContainerDep,
    authorization: AuthorizationHeader = None,
    after: str | None = None,
) -> WidgetMessagesOut:
    token = _token(authorization)
    _limit(container, f"poll-ip:{_client_ip(request)}", f"poll:{token}", limit=POLL_LIMIT_PER_MINUTE)
    messages = await container.customer_chat.widget_messages(widget_key, token, after)
    return WidgetMessagesOut(messages=[WidgetMessageOut.of(m) for m in messages])


def _cors_headers(origin: str) -> dict[str, str]:
    return {"Access-Control-Allow-Origin": origin, "Vary": "Origin"}


def _refused() -> JSONResponse:
    return JSONResponse(
        {"code": "origin_not_allowed", "message": "Este site não está autorizado a usar o chat."}, status_code=403
    )


def install_widget_cors(app: FastAPI) -> None:
    """CORS por empresa: cada widget aceita só os sites cadastrados por ela."""

    @app.middleware("http")
    async def widget_cors(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        parts = request.url.path.split("/")
        if len(parts) < 3 or parts[1] != "widget" or not parts[2]:
            return await call_next(request)

        origin = request.headers.get("origin")
        settings = await request.app.state.container.customer_chat.widget_settings(parts[2])
        # Sem Origin (chamada de servidor, não de navegador) não há o que conferir: o limite protege.
        allowed = settings is not None and (origin is None or settings.allows_origin(origin))

        if request.method == "OPTIONS" and origin:
            if not allowed:
                return _refused()
            return Response(
                status_code=204,
                headers={
                    **_cors_headers(origin),
                    "Access-Control-Allow-Methods": "GET, POST",
                    "Access-Control-Allow-Headers": "Authorization, Content-Type",
                    "Access-Control-Max-Age": "600",
                },
            )
        if settings is not None and not allowed:
            return _refused()
        response = await call_next(request)
        if origin and allowed:
            response.headers.update(_cors_headers(origin))
        return response
