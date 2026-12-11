"""Integração com Postgres de verdade: migrações, repositórios SQL e o fluxo completo da API.

Roda quando TEST_DATABASE_URL aponta para um banco descartável (o CI sobe um). Sem ela, pula.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import text

from assessoria.config import Settings
from assessoria.container import build_container
from assessoria.main import create_app
from assessoria.modules.identity.adapters.outbound.persistence.sqlalchemy import SqlUnitOfWork
from assessoria.modules.identity.adapters.outbound.security import Argon2PasswordHasher
from assessoria.modules.identity.domain.login_throttle import LoginAttempts
from assessoria.modules.identity.domain.models import Session
from assessoria.scripts.seed import seed
from assessoria.shared.infrastructure.db import make_engine, make_session_factory

URL = os.environ.get("TEST_DATABASE_URL")
# TRUNCATE não dispara o gatilho de linha da auditoria: só os testes limpam a tabela assim.
TABLES = (
    "companies, users, sessions, audit_events, chat_settings, contacts, widget_sessions, "
    "conversations, messages, handoffs, ai_provider_keys, ai_stages, ai_budgets, llm_usage, "
    "agent_router_drafts, agent_specialists, agent_publications, agent_runs, exchange_rates, "
    "knowledge_bases, documents, document_files, document_chunks, channel_telegram, channel_events, "
    "channel_whatsapp, channel_inbound_ids, conversation_states, login_attempts"
)
pytestmark = pytest.mark.skipif(not URL, reason="defina TEST_DATABASE_URL para rodar contra o Postgres")


def _alembic(*args: str) -> None:
    subprocess.run(  # noqa: S603 - comando fixo, sem entrada externa
        ["alembic", *args],  # noqa: S607
        check=True,
        # As duas: um MIGRATION_DATABASE_URL no .env levaria o downgrade para o banco de desenvolvimento.
        env={**os.environ, "DATABASE_URL": URL or "", "MIGRATION_DATABASE_URL": URL or ""},
        capture_output=True,
    )


@pytest.fixture(scope="module", autouse=True)
def migrated() -> None:
    _alembic("downgrade", "base")
    _alembic("upgrade", "head")


@pytest.fixture
async def factory() -> AsyncIterator[object]:
    assert URL
    engine = make_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))
    sf = make_session_factory(engine)
    await seed(lambda: SqlUnitOfWork(sf), Argon2PasswordHasher())
    yield lambda: SqlUnitOfWork(sf)
    await engine.dispose()


async def test_repositorios_sql(factory: object) -> None:
    uow_factory = factory  # type: ignore[assignment]
    now = datetime.now(UTC)
    async with uow_factory() as uow:  # type: ignore[operator]
        assert (await uow.companies.get("c_aurora")).timezone == "America/Sao_Paulo"
        assert await uow.companies.get("c_nada") is None
        assert await uow.users.get("u_nada") is None
        assert await uow.users.get_by_email("nada@x.com") is None
        users = await uow.users.list_by_company("c_aurora")
        assert users[0].name == "Bianca Rocha"

        carlos = await uow.users.get_by_email("carlos@auroracalcados.com.br")
        await uow.users.save(carlos.with_changes(last_login_at=now))
        await uow.sessions.add(Session("s_1", carlos.id, "hash-1", now, now + timedelta(hours=1)))
        await uow.sessions.add(Session("s_2", carlos.id, "hash-2", now, now + timedelta(hours=1)))
        await uow.commit()

    async with uow_factory() as uow:  # type: ignore[operator]
        assert (await uow.users.get("u_carlos")).last_login_at is not None
        assert (await uow.sessions.get_by_token_hash("hash-1")).user_id == "u_carlos"
        assert await uow.sessions.get_by_token_hash("nada") is None
        await uow.sessions.revoke_all_for_user("u_carlos", now)
        await uow.commit()

    async with uow_factory() as uow:  # type: ignore[operator]
        assert (await uow.sessions.get_by_token_hash("hash-2")).revoked_at is not None
        # Sem commit, nada é gravado.
        await uow.users.save((await uow.users.get("u_carlos")).with_changes(name="Outro Nome"))
    async with uow_factory() as uow:  # type: ignore[operator]
        assert (await uow.users.get("u_carlos")).name == "Carlos Nunes"


async def test_tentativas_de_login_sql(factory: object) -> None:
    uow_factory = factory  # type: ignore[assignment]
    now = datetime.now(UTC)
    async with uow_factory() as uow:  # type: ignore[operator]
        assert await uow.login_attempts.get("k1") is None
        await uow.login_attempts.save(LoginAttempts("k1", 1, now))
        await uow.commit()
    async with uow_factory() as uow:  # type: ignore[operator]
        # Gravar de novo a mesma chave atualiza (upsert), não duplica.
        await uow.login_attempts.save(LoginAttempts("k1", 5, now, now + timedelta(minutes=1)))
        await uow.commit()
    async with uow_factory() as uow:  # type: ignore[operator]
        saved = await uow.login_attempts.get("k1")
        assert (saved.failures, saved.locked_until is not None) == (5, True)
        await uow.login_attempts.delete("k1")
        await uow.login_attempts.delete("nada")  # apagar o que não existe não dá erro
        await uow.commit()
    async with uow_factory() as uow:  # type: ignore[operator]
        assert await uow.login_attempts.get("k1") is None


async def test_fluxo_completo_com_argon2(factory: object) -> None:
    assert URL
    settings = Settings(environment="test", database_url=URL)
    container = build_container(settings)
    app = create_app(container, settings)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        res = await c.post("/auth/login", json={"email": "admin@assessoria.example", "password": "demoAdmin"})
        assert res.status_code == 200
        new = {"name": "Ana Ribeiro", "email": "ana@aurora.com.br", "role": "agent", "temporaryPassword": "abcd1234"}
        member = (await c.post("/team/members", json=new)).json()
        assert (await c.patch(f"/team/members/{member['id']}", json={"active": False})).json()["status"] == "disabled"
        assert (await c.post("/auth/logout")).status_code == 204
        assert (await c.get("/auth/me")).status_code == 401
    await container.close()


async def test_migracao_grava_os_modelos_de_quem_nunca_salvou(factory: object) -> None:
    """0009: a empresa que nunca salvou uma etapa ganha a linha com o modelo que usa hoje; a escolha
    salva fica como está."""
    assert URL
    engine = make_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM ai_stages"))
        await conn.execute(
            text(
                "INSERT INTO ai_stages (company_id, stage, model_id, fallback_model_id) "
                "VALUES ('c_aurora', 'specialists', 'claude-opus-5-5', 'gpt-6.2-sol')"
            )
        )
    _alembic("downgrade", "0008")
    _alembic("upgrade", "head")
    async with engine.begin() as conn:
        rows = (
            await conn.execute(
                text("SELECT stage, model_id, fallback_model_id FROM ai_stages WHERE company_id = 'c_aurora'")
            )
        ).all()
    await engine.dispose()
    assert sorted(tuple(r) for r in rows) == [
        ("embeddings", "text-embedding-3-small", None),
        ("ocr", "claude-opus-5-5", None),
        ("router", "claude-haiku-5-5", "gpt-5.4-mini"),
        ("specialists", "claude-opus-5-5", "gpt-6.2-sol"),
    ]
