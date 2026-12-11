"""Tradução dos erros para o corpo que o front espera: {code, message, details}."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import StatementError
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
from assessoria.shared.infrastructure.http.schemas import UNSTORABLE_TEXT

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


#: SQLSTATE do Postgres para texto que não cabe na codificação (o caractere nulo, por exemplo).
_UNSTORABLE_SQLSTATES = {"22021", "22P05"}


def _unstorable_text(exc: BaseException) -> bool:
    """Se a causa, em qualquer ponto da cadeia, é texto que o banco ou o UTF-8 não aceitam."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, UnicodeEncodeError):
            return True
        if getattr(current, "sqlstate", None) in _UNSTORABLE_SQLSTATES:
            return True
        # O SQLAlchemy guarda o erro do driver em `orig`; o resto da cadeia, em __cause__/__context__.
        current = getattr(current, "orig", None) or current.__cause__ or current.__context__
    return False


def _body(code: str, message: str, details: object = None) -> dict[str, object]:
    body: dict[str, object] = {"code": code, "message": message}
    if details is not None:
        body["details"] = details
    return body


_INVALID_TEXT = _body("invalid_text", UNSTORABLE_TEXT)


def install_error_handlers(app: FastAPI, session_cookie: str | None = None) -> None:
    @app.exception_handler(DomainError)
    async def domain_error(request: Request, exc: DomainError) -> JSONResponse:
        response = JSONResponse(_body(exc.code, exc.message, exc.details), status_code=_status_for(exc))
        # 429 com prazo conhecido: o cabeçalho padrão diz em quantos segundos tentar de novo.
        if isinstance(exc, RateLimited) and isinstance(exc.details, dict) and "retryAfter" in exc.details:
            response.headers["Retry-After"] = str(exc.details["retryAfter"])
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

    # Rede de segurança para o que não passa pelos schemas (endereço, query, formulário de envio): o
    # caractere nulo ou o surrogate solto chegam ao banco ou à cifra. É entrada ruim, não erro nosso.
    @app.exception_handler(StatementError)
    @app.exception_handler(UnicodeEncodeError)
    async def unstorable(request: Request, exc: Exception) -> JSONResponse:
        if _unstorable_text(exc):
            return JSONResponse(_INVALID_TEXT, status_code=422)
        return await unexpected(request, exc)
