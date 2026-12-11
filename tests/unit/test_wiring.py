from dataclasses import replace

from assessoria.config import Settings
from assessoria.container import build_container
from assessoria.main import create_app
from assessoria.models import metadata
from assessoria.scripts.seed import DEMO_USERS, ONLY_ADMIN, seed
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


async def test_seed_atualiza_so_o_email_de_quem_ja_existe() -> None:
    """Banco antigo: o administrador de demonstração foi criado com o e-mail anterior. O seed troca o
    e-mail, mantém a senha (e o resto) e cria normalmente quem ainda não existe."""
    store = MemoryStore()
    await seed(lambda: MemoryUnitOfWork(store), PlainHasher(), ONLY_ADMIN)
    old = replace(store.users["u_italo"], email="antigo@exemplo.com.br", password_hash="hash:senha-trocada")
    store.users["u_italo"] = old

    created = await seed(lambda: MemoryUnitOfWork(store), PlainHasher())

    admin = store.users["u_italo"]
    assert admin.email == "admin@assessoria.example"
    assert admin == replace(old, email="admin@assessoria.example")  # só o e-mail mudou
    assert "admin@assessoria.example" not in created
    assert len(created) == len(DEMO_USERS) - 1 and len(store.users) == len(DEMO_USERS)
    assert await seed(lambda: MemoryUnitOfWork(store), PlainHasher()) == []  # rodar de novo não muda nada


async def test_seed_nao_toma_o_email_de_outra_pessoa() -> None:
    """Se o e-mail novo já é de outra conta, a pessoa de demonstração fica com o antigo (nada quebra)."""
    store = MemoryStore()
    await seed(lambda: MemoryUnitOfWork(store), PlainHasher(), ONLY_ADMIN)
    store.users["u_italo"] = replace(store.users["u_italo"], email="antigo@exemplo.com.br")
    store.users["u_outra"] = replace(store.users["u_italo"], id="u_outra", email="admin@assessoria.example")

    await seed(lambda: MemoryUnitOfWork(store), PlainHasher(), ONLY_ADMIN)

    assert store.users["u_italo"].email == "antigo@exemplo.com.br"
    assert store.users["u_outra"].email == "admin@assessoria.example"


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
    assert await seed(lambda: MemoryUnitOfWork(store), PlainHasher(), ONLY_ADMIN) == ["admin@assessoria.example"]
    assert [u.role.value for u in store.users.values()] == ["admin"] and list(store.companies) == ["c_aurora"]
    assert await seed_chat_settings(lambda: MemoryConversationUnitOfWork(chats)) is True
    assert await seed_chat_settings(lambda: MemoryConversationUnitOfWork(chats)) is False  # idempotente
    assert list(chats.chat_settings) == ["c_aurora"] and chats.conversations == {}
