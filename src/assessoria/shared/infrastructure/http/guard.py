"""Guarda do endereço: caractere nulo no caminho ou na query nunca chega ao código nem ao banco.

O Postgres recusa o caractere nulo e devolveria um erro de banco (500). Um id com `%00` é entrada
ruim: responde 422 antes de qualquer middleware ou rota (inclusive o CORS do widget, que consulta o
banco com a chave do endereço antes da rota).
"""

from __future__ import annotations

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .schemas import UNSTORABLE_TEXT, has_unstorable


class UnstorableUrlGuard:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and (
            has_unstorable(scope["path"]) or b"%00" in bytes(scope.get("query_string", b"")).lower()
        ):
            response = JSONResponse({"code": "invalid_text", "message": UNSTORABLE_TEXT}, status_code=422)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)
