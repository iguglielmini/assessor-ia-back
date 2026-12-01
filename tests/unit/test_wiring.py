from assessoria.config import Settings
from assessoria.container import build_container
from assessoria.main import create_app
from assessoria.models import metadata
from assessoria.scripts.seed import DEMO_USERS, seed
from tests.fakes import MemoryStore, MemoryUnitOfWork, PlainHasher


def test_metadata_tem_as_tabelas_de_todos_os_modulos() -> None:
    assert {
        "companies",
        "users",
        "sessions",
        "audit_events",
        "chat_settings",
        "contacts",
        "widget_sessions",
        "conversations",
        "messages",
        "handoffs",
    } <= set(metadata.tables)


async def test_ciclo_de_vida_fecha_a_engine() -> None:
    settings = Settings(environment="test", database_url="postgresql+asyncpg://u:p@localhost:1/x")
    container = build_container(settings)
    assert container.engine is not None
    app = create_app(container, settings)
    async with app.router.lifespan_context(app):
        pass  # ao sair, a engine é descartada sem abrir conexão


async def test_seed_nao_duplica() -> None:
    store = MemoryStore()
    first = await seed(lambda: MemoryUnitOfWork(store), PlainHasher())
    again = await seed(lambda: MemoryUnitOfWork(store), PlainHasher())
    assert len(first) == len(DEMO_USERS)
    assert again == []
    assert store.users["u_diego"].must_change_password
    assert not store.users["u_paula"].active


async def test_seed_das_conversas_nao_duplica() -> None:
    from assessoria.scripts.seed import seed_conversations
    from tests.fakes import ConversationStore, MemoryConversationUnitOfWork

    chats = ConversationStore()
    assert await seed_conversations(lambda: MemoryConversationUnitOfWork(chats))
    assert not await seed_conversations(lambda: MemoryConversationUnitOfWork(chats))
    assert set(chats.conversations) == {"c_joao", "c_larissa", "c_rafael"}


async def test_seed_vazio_so_cria_o_administrador_e_o_chat() -> None:
    from assessoria.scripts.seed import ONLY_ADMIN, seed, seed_chat_settings
    from tests.fakes import ConversationStore, MemoryConversationUnitOfWork, MemoryStore, MemoryUnitOfWork, PlainHasher

    store, chats = MemoryStore(), ConversationStore()
    assert await seed(lambda: MemoryUnitOfWork(store), PlainHasher(), ONLY_ADMIN) == ["italo.guglielmini@gmail.com"]
    assert [u.role.value for u in store.users.values()] == ["admin"] and list(store.companies) == ["c_aurora"]
    assert await seed_chat_settings(lambda: MemoryConversationUnitOfWork(chats)) is True
    assert await seed_chat_settings(lambda: MemoryConversationUnitOfWork(chats)) is False  # idempotente
    assert list(chats.chat_settings) == ["c_aurora"] and chats.conversations == {}
