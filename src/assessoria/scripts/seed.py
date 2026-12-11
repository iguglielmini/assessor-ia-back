"""Cria a empresa e as pessoas de demonstração, iguais às da API simulada do front.

Uso: `uv run python -m assessoria.scripts.seed`

Pode rodar de novo sem duplicar: quem já existe (pelo id ou pelo e-mail) é mantido como está. A única
coisa que muda numa pessoa que já existe é o e-mail, quando o de demonstração mudou (banco antigo); a
senha nunca é trocada e nada é apagado.
Em produção, recusa rodar: as senhas de demonstração são públicas no README.
"""

from __future__ import annotations

import asyncio
import os
import sys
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
from assessoria.modules.ai.application.service import record_default_stages
from assessoria.modules.ai.domain.models import ProviderId, ProviderKey
from assessoria.modules.conversations.adapters.outbound.persistence.sqlalchemy import SqlConversationUnitOfWork
from assessoria.modules.conversations.application.ports import ConversationUnitOfWorkFactory
from assessoria.modules.conversations.domain.models import (
    MEDIA_MARKERS,
    MEDIA_NOTICE_LABEL,
    MEDIA_REFUSED_REPLY,
    Author,
    Channel,
    ChatSettings,
    Contact,
    Conversation,
    Handoff,
    HandoffOrigin,
    HandoffReason,
    Media,
    MediaKind,
    Message,
    Mode,
)
from assessoria.modules.identity.adapters.outbound.persistence.sqlalchemy import SqlUnitOfWork
from assessoria.modules.identity.adapters.outbound.security import Argon2PasswordHasher
from assessoria.modules.identity.application.ports import PasswordHasher, UnitOfWorkFactory
from assessoria.modules.identity.domain.models import Company, User
from assessoria.modules.knowledge.adapters.outbound.persistence.sqlalchemy import SqlKnowledgeUnitOfWork
from assessoria.modules.knowledge.application.ports import KnowledgeUnitOfWorkFactory, StoredFile
from assessoria.modules.knowledge.domain.models import Document, KnowledgeBase, Origin, ProcessingStage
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
    DemoUser("u_italo", "Ítalo Guglielmini", "admin@assessoria.example", "demoAdmin", Role.ADMIN),
    DemoUser("u_marina", "Marina Souza", "marina@auroracalcados.com.br", "demo", Role.MANAGER),
    DemoUser("u_bianca", "Bianca Rocha", "bianca@auroracalcados.com.br", "demo", Role.MANAGER),
    DemoUser("u_carlos", "Carlos Nunes", "carlos@auroracalcados.com.br", "demo", Role.AGENT),
    DemoUser("u_diego", "Diego Alves", "diego@auroracalcados.com.br", "vemo-4827-tasu", Role.AGENT, True),
    DemoUser("u_paula", "Paula Teixeira", "paula@auroracalcados.com.br", "demo", Role.AGENT, active=False),
)


#: Modo vazio: só o administrador, para montar bases, documentos e agentes do zero pelas telas.
ONLY_ADMIN = DEMO_USERS[:1]


async def seed(
    uow_factory: UnitOfWorkFactory, hasher: PasswordHasher, users: tuple[DemoUser, ...] = DEMO_USERS
) -> list[str]:
    """Devolve os e-mails criados nesta execução (os atualizados aparecem só na saída)."""
    created: list[str] = []
    now = datetime.now(UTC)
    async with uow_factory() as uow:
        if await uow.companies.get(AURORA.id) is None:
            await uow.companies.add(AURORA)
        for demo in users:
            existing = await uow.users.get(demo.id)
            if existing is not None:
                # Banco antigo, de quando a pessoa de demonstração tinha outro e-mail: troca só o e-mail,
                # se ninguém mais estiver usando o novo. Senha, perfil e o resto ficam como estão.
                if existing.email != demo.email and await uow.users.get_by_email(demo.email) is None:
                    await uow.users.save(replace(existing, email=demo.email))
                    print(f"E-mail de demonstração atualizado: {demo.email}.")
                continue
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
#: As mensagens de demonstração que eram arquivos, como no mock: uma foto (decisão 0017), só com o tipo e
#: o tamanho, e um áudio transcrito (decisão 0018), com a duração; o texto é a transcrição.
_DEMO_AUDIO = "Tudo bem, obrigada!"
_DEMO_MEDIA = {
    MEDIA_MARKERS[MediaKind.IMAGE]: Media(MediaKind.IMAGE, 184_320),
    _DEMO_AUDIO: Media(MediaKind.AUDIO, 9_600, 3),
}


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
                (Author.CUSTOMER, _DEMO_AUDIO, 11, None, None),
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
                (Author.CUSTOMER, MEDIA_MARKERS[MediaKind.IMAGE], 44, None, None),
                (Author.BOT, MEDIA_REFUSED_REPLY, 44, None, MEDIA_NOTICE_LABEL),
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


async def seed_chat_settings(uow_factory: ConversationUnitOfWorkFactory) -> bool:
    """Só a configuração do chat do site (nome do assistente, link da política, chave e sites do widget),
    sem conversas. Ainda não há tela para isso. Devolve se criou."""
    async with uow_factory() as uow:
        if await uow.chat_settings.get(AURORA.id) is not None:
            return False
        await uow.chat_settings.add(AURORA_CHAT)
        await uow.commit()
    return True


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
                        media=_DEMO_MEDIA.get(text) if author is Author.CUSTOMER else None,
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


# ---------- conhecimento (bases da API simulada, com documentos escritos de verdade) ----------

AURORA_BASES = (
    ("b_manual", "Manual de produtos", "Características, numeração e cuidados.", False),
    ("b_promo", "Promoções", "Campanhas com validade.", False),
    ("b_trocas", "Políticas de troca", None, False),
    ("b_interno", "Interno da equipe", "Roteiros e combinados. Nunca vai para clientes.", True),
)


@dataclass(frozen=True)
class DemoDocument:
    id: str
    base_id: str
    title: str
    content: str
    valid_from: timedelta | None = None
    valid_until: timedelta | None = None


AURORA_DOCUMENTS = (
    DemoDocument(
        "d_precos",
        "b_manual",
        "Tabela de preços e numeração",
        "Tênis Trilha Pro: R$ 349,90, numeração do 37 ao 44, cores azul, preto e areia. "
        "Sandália Brisa: R$ 189,90, numeração do 34 ao 40. Bota Serra: R$ 459,90, couro impermeável, "
        "numeração do 35 ao 42.\n\n"
        "Pagamento: Pix com 5% de desconto, ou cartão em até 6 vezes sem juros para compras acima de R$ 300. "
        "Abaixo disso, até 3 vezes sem juros.\n\n"
        "A forma da Trilha Pro é um pouco justa: para pés largos, indicamos um número acima.",
    ),
    DemoDocument(
        "d_frete",
        "b_promo",
        "Frete grátis Nordeste",
        "Frete grátis para todos os estados do Nordeste em compras a partir de R$ 199. Abaixo disso, o frete "
        "para a Paraíba sai por R$ 19,90 e para os demais estados do Nordeste, R$ 24,90.\n\n"
        "Prazo de entrega: capitais do Nordeste em 3 a 5 dias úteis; interior, 5 a 8 dias úteis.",
    ),
    DemoDocument(
        "d_bf",
        "b_promo",
        "Black Friday 2026",
        "Black Friday Aurora: 20% de desconto em toda a linha Trilha e 15% nas sandálias. Não acumula com "
        "outros cupons. Vale só para compras no site.",
        valid_from=timedelta(hours=9),
        valid_until=timedelta(days=5),
    ),
    DemoDocument(
        "d_inverno",
        "b_promo",
        "Queima de inverno",
        "Queima de inverno: 30% de desconto nas botas. Campanha encerrada.",
        valid_from=timedelta(days=-150),
        valid_until=timedelta(days=-90),
    ),
    DemoDocument(
        "d_trocas",
        "b_trocas",
        "Resumo de trocas e devoluções",
        "A primeira troca de tamanho é gratuita em até 30 dias após o recebimento, com o produto sem uso e na "
        "caixa original.\n\n"
        "Produtos com defeito de fabricação têm troca garantida em até 90 dias. Para devolver e receber o "
        "dinheiro de volta, o prazo é de 7 dias após o recebimento; o valor volta no mesmo meio de pagamento.\n\n"
        "Etiqueta de postagem, estorno e consulta de pedido são feitos pela equipe.",
    ),
    DemoDocument(
        "d_roteiro",
        "b_interno",
        "Roteiro de atendimento",
        "Combinado interno: desconto extra de até 5% só com aprovação da gerente. Nunca informar ao cliente.",
    ),
)


async def seed_knowledge(uow_factory: KnowledgeUnitOfWorkFactory, now: datetime | None = None) -> bool:
    """Bases e documentos escritos da Aurora. Os documentos ficam "recebidos" e a API processa ao subir
    (precisa de uma chave da OpenAI ou do Gemini para os vetores de busca). Devolve se criou algo."""
    now = now or datetime.now(UTC)
    async with uow_factory() as uow:
        if await uow.bases.get("b_manual") is not None:
            return False
        for n, (base_id, name, description, internal) in enumerate(AURORA_BASES):
            await uow.bases.add(
                KnowledgeBase(base_id, AURORA.id, name, description, internal, now - timedelta(days=30, minutes=-n))
            )
        for demo in AURORA_DOCUMENTS:
            await uow.documents.add(
                Document(
                    id=demo.id,
                    company_id=AURORA.id,
                    base_id=demo.base_id,
                    title=demo.title,
                    origin=Origin.TEXT,
                    file_type=None,
                    file_name=None,
                    size_bytes=None,
                    version=1,
                    active=True,
                    stage=ProcessingStage.RECEIVED,
                    updated_at=now,
                    updated_by="Marina Souza",
                    valid_from=now + demo.valid_from if demo.valid_from is not None else None,
                    valid_until=now + demo.valid_until if demo.valid_until is not None else None,
                )
            )
            await uow.files.save(demo.id, AURORA.id, StoredFile(demo.content.encode(), "text/plain"))
        await uow.commit()
    return True


async def main(empty: bool = False) -> None:  # pragma: no cover - casca de linha de comando
    """`--vazio`: só a empresa, o administrador, o chat do site e as chaves de IA do .env.
    Sem isso: tudo o que a API simulada do front tem (pessoas, conversas, agentes, bases, documentos)."""
    settings = Settings()
    if settings.is_production:
        raise SystemExit("O seed de demonstração não roda em produção.")
    engine = make_engine(settings.database_url)
    factory = make_session_factory(engine)
    users = ONLY_ADMIN if empty else DEMO_USERS
    created = await seed(lambda: SqlUnitOfWork(factory), Argon2PasswordHasher(), users)
    cipher, index = AesGcmFieldCipher(settings.cipher_key), HmacBlindIndex(settings.index_key)
    chat_uow = lambda: SqlConversationUnitOfWork(factory, cipher, index)  # noqa: E731
    agents = knowledge = False
    if empty:
        chats = await seed_chat_settings(chat_uow)
    else:
        chats = await seed_conversations(chat_uow)
        agents = await seed_agents(lambda: SqlAgentsUnitOfWork(factory))
        knowledge = await seed_knowledge(lambda: SqlKnowledgeUnitOfWork(factory, cipher, index))
    # O .env não vai para o ambiente do processo sozinho: lê o arquivo e deixa a variável do shell valer mais.
    env = {**dotenv_values(".env"), **os.environ}
    env_keys = {
        ProviderId.ANTHROPIC: env.get("ANTHROPIC_API_KEY") or "",
        ProviderId.OPENAI: env.get("OPENAI_API_KEY") or "",
        ProviderId.GEMINI: env.get("GEMINI_API_KEY") or "",
    }
    ai_uow = lambda: SqlAiUnitOfWork(factory, cipher)  # noqa: E731
    # Empresa nova grava os modelos de cada etapa com o padrão vigente (decisão 0016).
    await record_default_stages(ai_uow, AURORA.id)
    providers = await seed_ai_keys(ai_uow, env_keys, datetime.now(UTC))
    await engine.dispose()
    print(f"{len(created)} pessoa(s) criada(s)." if created else "Nada a criar: os dados de demonstração já existem.")
    if chats:
        print(
            "Chat do site da Aurora criado (widget: wk_aurora_demo)."
            if empty
            else "Chat da Aurora e conversas de demonstração criados (widget: wk_aurora_demo)."
        )
    if agents:
        print("Recepção e assistentes da Aurora criados (versão 1 no ar).")
    if knowledge:
        print("Bases e documentos da Aurora criados; a API lê os documentos ao subir (make dev).")
    if providers:
        print(f"Provedores de IA conectados pelo .env: {', '.join(providers)}.")


if __name__ == "__main__":  # pragma: no cover
    asyncio.run(main(empty="--vazio" in sys.argv[1:]))
