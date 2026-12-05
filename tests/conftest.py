from __future__ import annotations

import os
from collections.abc import AsyncIterator, Callable

import httpx
import pytest

from assessoria.config import Settings
from assessoria.container import Container, build_container
from assessoria.main import create_app
from assessoria.modules.ai.domain.models import ProviderId
from assessoria.scripts.seed import seed, seed_agents, seed_conversations, seed_knowledge

from .fakes import (
    AgentsStore,
    AiStore,
    ChannelsStore,
    ConversationStore,
    FakeProvider,
    FakeRateSource,
    FakeReader,
    FakeTelegram,
    FakeTwilio,
    FixedClock,
    KnowledgeStore,
    MemoryAgentsUnitOfWork,
    MemoryAiUnitOfWork,
    MemoryAuditLog,
    MemoryChannelsUnitOfWork,
    MemoryConversationUnitOfWork,
    MemoryKnowledgeUnitOfWork,
    MemoryReportsReader,
    MemoryStore,
    MemoryUnitOfWork,
    PlainHasher,
    RecordingSender,
    RecordingTelemetry,
    SequentialTokens,
    SpyAgent,
    brain,
)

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
    # O endereço público fica fixo: o .env de quem desenvolve pode ter a URL do túnel.
    return Settings(
        environment="test",
        database_url="postgresql+asyncpg://unused/unused",
        telegram_polling=False,
        public_api_url="http://localhost:8000",
        # O .env de quem desenvolve pode ter o Langfuse: os testes nunca enviam telemetria.
        langfuse_host=None,
    )


@pytest.fixture
def telemetry() -> RecordingTelemetry:
    return RecordingTelemetry()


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
async def chats(clock: FixedClock) -> ConversationStore:
    """Conversas em memória já com o chat da Aurora e as três conversas da API simulada."""
    chats = ConversationStore()
    await seed_conversations(lambda: MemoryConversationUnitOfWork(chats), clock.now())
    return chats


@pytest.fixture
def audit() -> MemoryAuditLog:
    return MemoryAuditLog()


@pytest.fixture
def agent() -> SpyAgent:
    return SpyAgent()


@pytest.fixture
def sender() -> RecordingSender:
    return RecordingSender()


@pytest.fixture
def ai_store() -> AiStore:
    return AiStore()


@pytest.fixture
def llm() -> FakeProvider:
    """Um só provedor falso atrás dos três. Responde como roteador e especialistas (`brain`)."""
    return FakeProvider(brain)


@pytest.fixture
async def agents_store(clock: FixedClock) -> AgentsStore:
    """Recepção e assistentes da Aurora, como na API simulada (versão 1 no ar)."""
    store = AgentsStore()
    await seed_agents(lambda: MemoryAgentsUnitOfWork(store), clock.now())
    return store


@pytest.fixture
async def knowledge_store(clock: FixedClock) -> KnowledgeStore:
    """Bases e documentos da Aurora, ainda não processados (como o seed deixa)."""
    store = KnowledgeStore()
    await seed_knowledge(lambda: MemoryKnowledgeUnitOfWork(store), clock.now())
    return store


@pytest.fixture
def channels_store() -> ChannelsStore:
    return ChannelsStore()


@pytest.fixture
def telegram() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def twilio() -> FakeTwilio:
    return FakeTwilio()


@pytest.fixture
def container(
    settings: Settings,
    store: MemoryStore,
    chats: ConversationStore,
    audit: MemoryAuditLog,
    agent: SpyAgent,
    sender: RecordingSender,
    clock: FixedClock,
    ai_store: AiStore,
    llm: FakeProvider,
    agents_store: AgentsStore,
    knowledge_store: KnowledgeStore,
    channels_store: ChannelsStore,
    telegram: FakeTelegram,
    twilio: FakeTwilio,
    telemetry: RecordingTelemetry,
) -> Container:
    return build_container(
        settings,
        uow=lambda: MemoryUnitOfWork(store),
        conversations_uow=lambda: MemoryConversationUnitOfWork(chats),
        audit=audit,
        hasher=PlainHasher(),
        tokens=SequentialTokens(),
        clock=clock,
        agent=agent,
        sender=sender,
        ai_uow=lambda: MemoryAiUnitOfWork(ai_store),
        llm_providers=dict.fromkeys(ProviderId, llm),
        agents_uow=lambda: MemoryAgentsUnitOfWork(agents_store),
        rate_source=FakeRateSource(),
        knowledge_uow=lambda: MemoryKnowledgeUnitOfWork(knowledge_store),
        document_reader=FakeReader(),
        reports_reader=MemoryReportsReader(chats, agents_store, ai_store, knowledge_store),
        channels_uow=lambda: MemoryChannelsUnitOfWork(channels_store),
        telegram_api=telegram,
        twilio_api=twilio,
        telemetry=telemetry,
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
