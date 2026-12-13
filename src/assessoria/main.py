"""Aplicação FastAPI.

O front chama `/api/*` e o Next reescreve para esta API (sem o prefixo), no mesmo domínio:
por isso não há CORS, e o cookie de sessão é de primeira parte. A exceção é o widget
(`/widget/*`), que roda no site de cada empresa: ali o CORS vale só para os sites que a
empresa cadastrou.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from .config import Settings
from .container import Container, build_container
from .modules.agents.adapters.inbound.http import router as agents_router
from .modules.ai.adapters.inbound.http import router as ai_router
from .modules.channels.adapters.inbound.http import router as channels_router
from .modules.channels.adapters.inbound.http import webhooks as channels_webhooks
from .modules.conversations.adapters.inbound.http import router as conversations_router
from .modules.conversations.adapters.inbound.http import settings_router, widget_router
from .modules.identity.adapters.inbound.http import auth_router, company_router, team_router
from .modules.knowledge.adapters.inbound.http import router as knowledge_router
from .modules.reports.adapters.inbound.http import router as reports_router
from .shared.infrastructure.http.errors import install_error_handlers
from .shared.infrastructure.http.guard import UnstorableUrlGuard
from .shared.infrastructure.privacy.logging import install_log_redaction


def create_app(container: Container | None = None, settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    app_container = container or build_container(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await app_container.start()
        yield
        await app_container.close()

    app = FastAPI(
        title="Assessor IA API",
        version="0.1.0",
        lifespan=lifespan,
        # Documentação interativa só fora de produção.
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/openapi.json",
        # A telemetria nativa do FastAPI usa o OpenTelemetry (que veio com o Langfuse) e pode gravar o
        # corpo das requisições e mensagens de exceção, ou exportar por variável de ambiente. Desligada
        # de propósito (LGPD, regra 3): a única telemetria é a do Langfuse, só com metadados (decisão 0015).
        telemetry={
            "tracing": False,
            "metrics": False,
            "logs": False,
            "operation_spans": False,
            "auto_configure": False,
        },
    )
    app.state.container = app_container
    install_error_handlers(app, settings.session_cookie_name)
    # Segunda barreira (LGPD): nenhum log sai com CPF, telefone, e-mail ou cartão.
    install_log_redaction(app_container.redactor)

    # /health: o processo está de pé (liveness). Não toca no banco, para um banco lento não fazer a
    # plataforma reiniciar a API à toa.
    @app.get("/health", tags=["infra"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    # /ready: a API consegue atender (readiness). Confere o banco; 503 tira a instância do tráfego até
    # ele voltar, sem reiniciá-la.
    @app.get("/ready", tags=["infra"], response_model=None)
    async def ready() -> dict[str, str] | JSONResponse:
        if await app_container.ready():
            return {"status": "ok"}
        return JSONResponse({"status": "unavailable"}, status_code=503)

    app.include_router(auth_router.router)
    app.include_router(team_router.router)
    app.include_router(company_router.router)
    app.include_router(settings_router.router)
    app.include_router(conversations_router.router)
    app.include_router(widget_router.router)
    app.include_router(ai_router.router)
    app.include_router(agents_router.router)
    app.include_router(knowledge_router.bases_router)
    app.include_router(knowledge_router.documents_router)
    app.include_router(reports_router.router)
    app.include_router(channels_router.router)
    app.include_router(channels_webhooks.router)
    widget_router.install_widget_cors(app)
    # Por último: o middleware adicionado por último é o mais externo, e a guarda vem antes de tudo.
    app.add_middleware(UnstorableUrlGuard)
    return app


def app() -> FastAPI:  # pragma: no cover - ponto de entrada do uvicorn (--factory)
    return create_app()
