"""Tradução dos erros para o corpo que o front espera: {code, message, details}."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from assessoria.shared.domain.errors import (
    Conflict,
    DomainError,
    Forbidden,
    InvalidInput,
    NotAuthenticated,
    NotFound,
    RateLimited,
    TooLarge,
    UnsupportedMedia,
)

logger = logging.getLogger(__name__)

_STATUS: list[tuple[type[DomainError], int]] = [
    (InvalidInput, 422),
    (NotAuthenticated, 401),
    (Forbidden, 403),
    (NotFound, 404),
    (Conflict, 409),
    (RateLimited, 429),
    (UnsupportedMedia, 415),
    (TooLarge, 413),
]


def _status_for(error: DomainError) -> int:
    for kind, status in _STATUS:
        if isinstance(error, kind):
            return status
    return 400


def _body(code: str, message: str, details: object = None) -> dict[str, object]:
    body: dict[str, object] = {"code": code, "message": message}
    if details is not None:
        body["details"] = details
    return body


def install_error_handlers(app: FastAPI, session_cookie: str | None = None) -> None:
    @app.exception_handler(DomainError)
    async def domain_error(request: Request, exc: DomainError) -> JSONResponse:
        response = JSONResponse(_body(exc.code, exc.message, exc.details), status_code=_status_for(exc))
        # Sessão recusada (vencida, revogada ou de um banco recriado): apaga o cookie. Sem isso, o
        # proxy do front vê o cookie, acha que há sessão e devolve a pessoa do login para o painel.
        if isinstance(exc, NotAuthenticated) and session_cookie and session_cookie in request.cookies:
            response.delete_cookie(session_cookie, path="/")
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = [{"field": ".".join(str(p) for p in err["loc"][1:]), "message": err["msg"]} for err in exc.errors()]
        return JSONResponse(_body("validation_error", "Confira os campos destacados.", details), status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "not_found" if exc.status_code == 404 else f"http_{exc.status_code}"
        return JSONResponse(_body(code, str(exc.detail)), status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def unexpected(_: Request, exc: Exception) -> JSONResponse:
        # O detalhe vai para o log, nunca para quem chamou.
        logger.exception("erro inesperado", exc_info=exc)
        return JSONResponse(_body("internal_error", "Erro no servidor. Tente de novo em instantes."), status_code=500)
