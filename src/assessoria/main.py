"""Aplicação FastAPI.

O front chama `/api/*` e o Next reescreve para esta API (sem o prefixo), no mesmo domínio:
por isso não há CORS, e o cookie de sessão é de primeira parte.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .config import Settings
from .container import Container, build_container
from .modules.identity.adapters.inbound.http import auth_router, team_router
from .shared.infrastructure.http.errors import install_error_handlers


def create_app(container: Container | None = None, settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    app_container = container or build_container(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await app_container.close()

    app = FastAPI(
        title="AssessorIA API",
        version="0.1.0",
        lifespan=lifespan,
        # Documentação interativa só fora de produção.
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/openapi.json",
    )
    app.state.container = app_container
    install_error_handlers(app)

    @app.get("/health", tags=["infra"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(auth_router.router)
    app.include_router(team_router.router)
    return app


def app() -> FastAPI:  # pragma: no cover - ponto de entrada do uvicorn (--factory)
    return create_app()
