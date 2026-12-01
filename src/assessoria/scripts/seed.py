"""Cria a empresa e as pessoas de demonstração, iguais às da API simulada do front.

Uso: `uv run python -m assessoria.scripts.seed`

Pode rodar de novo sem duplicar: quem já existe (pelo e-mail) é mantido como está.
Em produção, recusa rodar: as senhas de demonstração são públicas no README.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from dotenv import dotenv_values

from assessoria.config import Settings
from assessoria.modules.agents.adapters.outbound.persistence.sqlalchemy import SqlAgentsUnitOfWork
from assessoria.modules.agents.application.ports import AgentsUnitOfWorkFactory
from assessoria.modules.agents.domain.models import (
    Fallback,
    HandoffRules,
    Publication,
    PublishedSpecialist,
    RouterConfig,
    Specialist,
    SpecialistDraft,
)
from assessoria.modules.ai.adapters.outbound.persistence.sqlalchemy import SqlAiUnitOfWork
from assessoria.modules.ai.application.ports import AiUnitOfWorkFactory
from assessoria.modules.ai.domain.models import ProviderId, ProviderKey
from assessoria.modules.conversations.adapters.outbound.persistence.sqlalchemy import SqlConversationUnitOfWork
from assessoria.modules.conversations.application.ports import ConversationUnitOfWorkFactory
from assessoria.modules.conversations.domain.models import (
    Author,
    Channel,
    ChatSettings,
    Contact,
    Conversation,
    Handoff,
    HandoffOrigin,
    HandoffReason,
    Message,
    Mode,
)
from assessoria.modules.identity.adapters.outbound.persistence.sqlalchemy import SqlUnitOfWork
from assessoria.modules.identity.adapters.outbound.security import Argon2PasswordHasher
from assessoria.modules.identity.application.ports import PasswordHasher, UnitOfWorkFactory
from assessoria.modules.identity.domain.models import Company, User
from assessoria.shared.domain.ids import new_id
from assessoria.shared.domain.permissions import Role
from assessoria.shared.infrastructure.db import make_engine, make_session_factory
from assessoria.shared.infrastructure.privacy.crypto import AesGcmFieldCipher, HmacBlindIndex

AURORA = Company(id="c_aurora", name="Aurora Calçados", segment="varejo", timezone="America/Sao_Paulo")


@dataclass(frozen=True)
class DemoUser:
    id: str
    name: str
    email: str
    password: str
    role: Role
    must_change_password: bool = False
    active: bool = True


DEMO_USERS = (
    DemoUser("u_italo", "Ítalo Guglielmini", "italo.guglielmini@gmail.com", "demoAdmin", Role.ADMIN),
    DemoUser("u_marina", "Marina Souza", "marina@auroracalcados.com.br", "demo", Role.MANAGER),
    DemoUser("u_bianca", "Bianca Rocha", "bianca@auroracalcados.com.br", "demo", Role.MANAGER),
    DemoUser("u_carlos", "Carlos Nunes", "carlos@auroracalcados.com.br", "demo", Role.AGENT),
    DemoUser("u_diego", "Diego Alves", "diego@auroracalcados.com.br", "vemo-4827-tasu", Role.AGENT, True),
    DemoUser("u_paula", "Paula Teixeira", "paula@auroracalcados.com.br", "demo", Role.AGENT, active=False),
)


async def seed(uow_factory: UnitOfWorkFactory, hasher: PasswordHasher) -> list[str]:
    """Devolve os e-mails criados nesta execução."""
    created: list[str] = []
    now = datetime.now(UTC)
    async with uow_factory() as uow:
        if await uow.companies.get(AURORA.id) is None:
            await uow.companies.add(AURORA)
        for demo in DEMO_USERS:
            if await uow.users.get_by_email(demo.email):
                continue
            await uow.users.add(
                User(
                    id=demo.id,
                    company_id=AURORA.id,
                    name=demo.name,
                    email=demo.email,
                    role=demo.role,
                    password_hash=hasher.hash(demo.password),
                    must_change_password=demo.must_change_password,
                    active=demo.active,
                    created_at=now,
                )
            )
            created.append(demo.email)
        await uow.commit()
    return created


AURORA_CHAT = ChatSettings(
    company_id=AURORA.id,
    assistant_name="Bidu",
    privacy_policy_url="https://www.auroracalcados.com.br/privacidade",
    widget_key="wk_aurora_demo",
    widget_origins=("http://localhost:3000", "http://localhost:5173"),
)

_T = tuple[Author, str, int, str | None, str | None]  # autor, texto, minutos atrás, quem da equipe, rótulo


@dataclass(frozen=True)
class DemoConversation:
    id: str
    contact_name: str
    channel: Channel
    handle: str
    mode: Mode
    messages: tuple[_T, ...]
    assignee_id: str | None = None
    handoff: Handoff | None = None


def _demo_conversations(now: datetime) -> tuple[DemoConversation, ...]:
    def ago(minutes: int) -> datetime:
        return now - timedelta(minutes=minutes)

    return (
        DemoConversation(
            "c_joao",
            "João Pedro",
            Channel.TELEGRAM,
            "@joaopedro",
            Mode.BOT,
            (
                (Author.CUSTOMER, "Oi, o tênis Trilha Pro que comprei veio com a sola descolando.", 9, None, None),
                (
                    Author.BOT,
                    "Que pena, João! Posso te ajudar com a troca. Pode me passar o número do pedido?",
                    8,
                    None,
                    "Vendas v3",
                ),
                (
                    Author.CUSTOMER,
                    "Já mandei o número três vezes e ninguém resolve. Quero meu dinheiro de volta.",
                    5,
                    None,
                    None,
                ),
                (
                    Author.BOT,
                    "Entendo, João. Para seguir com o reembolso, preciso confirmar o número do pedido.",
                    5,
                    None,
                    "Vendas v3",
                ),
            ),
        ),
        DemoConversation(
            "c_larissa",
            "Larissa Costa",
            Channel.WHATSAPP,
            "+5583999884471",
            Mode.QUEUE,
            (
                (
                    Author.CUSTOMER,
                    "Oi! Comprei a sandália Brisa 37 no pedido 1187 e ficou pequena. Quero trocar pelo 38.",
                    14,
                    None,
                    None,
                ),
                (
                    Author.BOT,
                    "Claro, Larissa! A primeira troca de tamanho é gratuita em até 30 dias. Vou chamar alguém da equipe para gerar sua etiqueta.",
                    13,
                    None,
                    "Vendas v3",
                ),
                (Author.SYSTEM, "Transbordo automático · precisa de ação no sistema", 12, None, None),
                (Author.CUSTOMER, "Tudo bem, obrigada!", 11, None, None),
            ),
            handoff=Handoff(
                "h_larissa",
                "c_larissa",
                AURORA.id,
                HandoffOrigin.AUTO,
                HandoffReason.SYSTEM_ACTION,
                "O agente não tem ferramenta para consultar pedidos.",
                None,
                None,
                None,
                ago(12),
            ),
        ),
        DemoConversation(
            "c_rafael",
            "Rafael Melo",
            Channel.WHATSAPP,
            "+5583999881290",
            Mode.HUMAN,
            (
                (Author.CUSTOMER, "Minha bota chegou com a caixa amassada.", 45, None, None),
                (Author.AGENT, "Oi, Rafael! Já gerei a etiqueta de troca e te mandei por aqui.", 30, "u_carlos", None),
            ),
            assignee_id="u_carlos",
            handoff=Handoff(
                "h_rafael",
                "c_rafael",
                AURORA.id,
                HandoffOrigin.MANUAL,
                HandoffReason.COMPLAINT,
                None,
                "u_marina",
                "Marina Souza",
                "u_carlos",
                ago(40),
            ),
        ),
    )


_STAFF_NAMES = {d.id: d.name for d in DEMO_USERS}


async def seed_conversations(uow_factory: ConversationUnitOfWorkFactory, now: datetime | None = None) -> bool:
    """Configuração do chat da Aurora e as três conversas da API simulada. Devolve se criou algo."""
    now = now or datetime.now(UTC)
    async with uow_factory() as uow:
        if await uow.chat_settings.get(AURORA.id) is not None:
            return False
        await uow.chat_settings.add(AURORA_CHAT)
        for demo in _demo_conversations(now):
            times = [now - timedelta(minutes=m[2]) for m in demo.messages]
            # Os horários do mock se repetem; um microssegundo a mais mantém a ordem.
            times = [t + timedelta(microseconds=i) for i, t in enumerate(times)]
            contact = Contact(
                id=f"ct_{demo.id[2:]}",
                company_id=AURORA.id,
                channel=demo.channel,
                handle=demo.handle,
                name=demo.contact_name,
                created_at=times[0],
                privacy_notice_sent_at=times[0],
            )
            await uow.contacts.add(contact)
            conversation = Conversation(
                id=demo.id,
                company_id=AURORA.id,
                contact_id=contact.id,
                channel=demo.channel,
                mode=demo.mode,
                assignee_id=demo.assignee_id,
                created_at=times[0],
                last_message_at=times[-1],
            )
            await uow.conversations.add(conversation)
            for (author, text, _, staff, label), at in zip(demo.messages, times, strict=True):
                await uow.messages.add(
                    Message(
                        id=new_id("m"),
                        conversation_id=demo.id,
                        company_id=AURORA.id,
                        author=author,
                        text=text,
                        created_at=at,
                        author_user_id=staff,
                        author_name=_STAFF_NAMES.get(staff) if staff else None,
                        agent_label=label,
                    )
                )
            if demo.handoff:
                await uow.handoffs.add(demo.handoff)
        await uow.commit()
    return True


# ---------- agentes (iguais aos da API simulada do front) ----------

AURORA_ROUTER = RouterConfig(
    guidelines=(
        "Você atende clientes da Aurora Calçados com tom simpático e direto, em frases curtas e sem gírias. "
        "Nunca invente preço, prazo ou política: se não estiver nas bases, diga que vai confirmar com a equipe."
    ),
    fallback=Fallback.ASK,
    confidence_threshold=0.6,
    max_intents_per_message=2,
    handoff_rules=HandoffRules(no_answer=True, customer_asks=True, misunderstandings=2, tool_failure=True),
)
VENDAS = SpecialistDraft(
    name="Vendas",
    intent="Dúvidas de compra: preço, disponibilidade de modelos e tamanhos, promoções e formas de pagamento.",
    examples=(
        "Quanto custa o tênis Trilha Pro?",
        "Tem o 42 em azul?",
        "Está em promoção?",
        "Parcela em quantas vezes?",
    ),
    instructions=(
        "Responda sobre produtos, preços e promoções usando só as bases. Cite promoção apenas se estiver dentro da "
        "validade. Ao final, ofereça ajuda para concluir a compra."
    ),
    base_ids=("b_manual", "b_promo"),
    can_handoff=True,
    active=True,
)
TROCAS = SpecialistDraft(
    name="Trocas e devoluções",
    intent="Trocas de tamanho, devoluções, produtos com defeito e reembolso de pedidos já recebidos.",
    examples=("Quero trocar o tamanho", "Veio com defeito", "Como devolvo?", "Quero meu dinheiro de volta"),
    instructions=(
        "Explique a política de trocas com clareza. Se o cliente precisar de etiqueta, estorno ou consulta de pedido, "
        "transfira para a equipe com o número do pedido."
    ),
    base_ids=("b_trocas",),
    can_handoff=True,
    active=True,
)
ENTREGAS = SpecialistDraft(
    name="Entregas",
    intent="Prazo de entrega, valor do frete, rastreio e retirada de pedidos.",
    examples=("Quanto tempo demora para chegar?", "Qual o frete para João Pessoa?", "Onde está meu pedido?"),
    instructions="Informe prazos e frete conforme as bases. Para rastrear um pedido específico, transfira para a equipe.",
    base_ids=(),
    can_handoff=True,
    active=True,
)


async def seed_agents(uow_factory: AgentsUnitOfWorkFactory, now: datetime | None = None) -> bool:
    """Recepção e três assistentes. Vendas e Trocas estão no ar; Trocas tem um rascunho novo e Entregas
    ainda não foi publicado, como na API simulada. Devolve se criou algo."""
    now = now or datetime.now(UTC)
    async with uow_factory() as uow:
        if await uow.publications.latest(AURORA.id) is not None:
            return False
        await uow.routers.save(AURORA.id, AURORA_ROUTER, now - timedelta(days=4))
        # Rascunho com instruções novas, ainda não publicadas.
        trocas_draft = replace(TROCAS, instructions=f"{TROCAS.instructions} Seja acolhedor quando houver defeito.")
        await uow.specialists.add(Specialist("a_vendas", AURORA.id, VENDAS, now - timedelta(days=4)))
        await uow.specialists.add(Specialist("a_trocas", AURORA.id, trocas_draft, now - timedelta(hours=1)))
        await uow.specialists.add(Specialist("a_entregas", AURORA.id, ENTREGAS, now - timedelta(minutes=30)))
        await uow.publications.add(
            Publication(
                company_id=AURORA.id,
                version=1,
                published_at=now - timedelta(days=4),
                published_by="Marina Souza",
                router=AURORA_ROUTER,
                specialists=(PublishedSpecialist("a_vendas", VENDAS), PublishedSpecialist("a_trocas", TROCAS)),
            )
        )
        await uow.commit()
    return True


async def seed_ai_keys(uow_factory: AiUnitOfWorkFactory, keys: dict[ProviderId, str], now: datetime) -> list[str]:
    """Conecta os provedores cujas chaves estão no ambiente de desenvolvimento. Devolve os conectados."""
    connected: list[str] = []
    async with uow_factory() as uow:
        existing = {k.provider for k in await uow.keys.list(AURORA.id)}
        for provider, key in keys.items():
            if key and provider not in existing:
                await uow.keys.save(ProviderKey(AURORA.id, provider, key.strip(), now))
                connected.append(provider.value)
        await uow.commit()
    return connected


async def main() -> None:  # pragma: no cover - casca de linha de comando
    settings = Settings()
    if settings.is_production:
        raise SystemExit("O seed de demonstração não roda em produção.")
    engine = make_engine(settings.database_url)
    factory = make_session_factory(engine)
    created = await seed(lambda: SqlUnitOfWork(factory), Argon2PasswordHasher())
    cipher, index = AesGcmFieldCipher(settings.cipher_key), HmacBlindIndex(settings.index_key)
    chats = await seed_conversations(lambda: SqlConversationUnitOfWork(factory, cipher, index))
    agents = await seed_agents(lambda: SqlAgentsUnitOfWork(factory))
    # O .env não vai para o ambiente do processo sozinho: lê o arquivo e deixa a variável do shell valer mais.
    env = {**dotenv_values(".env"), **os.environ}
    env_keys = {
        ProviderId.ANTHROPIC: env.get("ANTHROPIC_API_KEY") or "",
        ProviderId.OPENAI: env.get("OPENAI_API_KEY") or "",
        ProviderId.GEMINI: env.get("GEMINI_API_KEY") or "",
    }
    providers = await seed_ai_keys(lambda: SqlAiUnitOfWork(factory, cipher), env_keys, datetime.now(UTC))
    await engine.dispose()
    print(f"{len(created)} pessoa(s) criada(s)." if created else "Nada a criar: os dados de demonstração já existem.")
    if chats:
        print("Chat da Aurora e conversas de demonstração criados (widget: wk_aurora_demo).")
    if agents:
        print("Recepção e assistentes da Aurora criados (versão 1 no ar).")
    if providers:
        print(f"Provedores de IA conectados pelo .env: {', '.join(providers)}.")


if __name__ == "__main__":  # pragma: no cover
    asyncio.run(main())
