from __future__ import annotations

import os
from collections.abc import AsyncIterator, Callable

import httpx
import pytest

from assessoria.config import Settings
from assessoria.container import Container, build_container
from assessoria.main import create_app
from assessoria.scripts.seed import seed

from .fakes import FixedClock, MemoryStore, MemoryUnitOfWork, PlainHasher, SequentialTokens

PASSWORDS = {
    "admin": ("italo.guglielmini@gmail.com", "demoAdmin"),
    "marina": ("marina@auroracalcados.com.br", "demo"),
    "bianca": ("bianca@auroracalcados.com.br", "demo"),
    "carlos": ("carlos@auroracalcados.com.br", "demo"),
    "diego": ("diego@auroracalcados.com.br", "vemo-4827-tasu"),
    "paula": ("paula@auroracalcados.com.br", "demo"),
}


@pytest.fixture
def settings() -> Settings:
    return Settings(environment="test", database_url="postgresql+asyncpg://unused/unused")


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
async def store() -> MemoryStore:
    """Banco em memória já com a Aurora e as pessoas de demonstração."""
    store = MemoryStore()
    await seed(lambda: MemoryUnitOfWork(store), PlainHasher())
    return store


@pytest.fixture
def container(settings: Settings, store: MemoryStore, clock: FixedClock) -> Container:
    return build_container(
        settings,
        uow=lambda: MemoryUnitOfWork(store),
        hasher=PlainHasher(),
        tokens=SequentialTokens(),
        clock=clock,
    )


@pytest.fixture
async def client(container: Container, settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(container, settings)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def login(client: httpx.AsyncClient) -> Callable[[str], object]:
    """Entra como uma das pessoas de demonstração; o cookie fica no cliente."""

    async def _login(who: str) -> httpx.Response:
        email, password = PASSWORDS[who]
        res = await client.post("/auth/login", json={"email": email, "password": password})
        assert res.status_code == 200, res.text
        return res

    return _login


def postgres_url() -> str | None:
    return os.environ.get("TEST_DATABASE_URL")
