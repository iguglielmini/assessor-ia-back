"""Raiz de composição: liga os casos de uso aos adaptadores escolhidos.

É o único lugar que conhece as duas pontas. Em produção usa SQLAlchemy, Argon2 e as chaves de
privacidade do ambiente; os testes montam o mesmo container com adaptadores em memória
(`tests/fakes.py`).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from .config import Settings
from .modules.agents.adapters.outbound.chat_intro import ChatIntro
from .modules.agents.adapters.outbound.knowledge import BaseDirectory, DocumentSearch
from .modules.agents.adapters.outbound.langgraph_runtime import LangGraphOrchestrator
from .modules.agents.adapters.outbound.persistence.sqlalchemy import SqlAgentsUnitOfWork
from .modules.agents.application.playbook import Playbook
from .modules.agents.application.ports import AgentsUnitOfWorkFactory
from .modules.agents.application.service import AgentsService
from .modules.agents.application.suggestions import SuggestionService
from .modules.ai.adapters.outbound.bcb_ptax import BcbPtaxRates
from .modules.ai.adapters.outbound.conversation_stats import InboxConversationStats
from .modules.ai.adapters.outbound.persistence.sqlalchemy import SqlAiUnitOfWork
from .modules.ai.adapters.outbound.providers import AnthropicProvider, GeminiProvider, OpenAIProvider
from .modules.ai.application.gateway import ModelGateway
from .modules.ai.application.ports import AiUnitOfWorkFactory, LLMProvider, RateSource
from .modules.ai.application.rates import DailyRate
from .modules.ai.application.service import AiService
from .modules.ai.domain.models import ProviderId
from .modules.channels.adapters.outbound.conversations import ConversationsInbox
from .modules.channels.adapters.outbound.persistence.sqlalchemy import SqlChannelsUnitOfWork
from .modules.channels.adapters.outbound.polling import TelegramPolling
from .modules.channels.adapters.outbound.sender import ChannelSender
from .modules.channels.adapters.outbound.telegram_api import HttpTelegramApi
from .modules.channels.adapters.outbound.twilio_api import HttpTwilioApi
from .modules.channels.application.audio import AudioReception
from .modules.channels.application.ports import ChannelsUnitOfWorkFactory, TelegramApi, TwilioApi
from .modules.channels.application.service import ChannelsService
from .modules.channels.application.telegram import TelegramPoller
from .modules.channels.application.whatsapp import WhatsappInbound, WhatsappSender
from .modules.conversations.adapters.outbound.agents_runtime import PublishedAgentsRuntime
from .modules.conversations.adapters.outbound.persistence.sqlalchemy import SqlConversationUnitOfWork
from .modules.conversations.adapters.outbound.team_directory import IdentityTeamDirectory
from .modules.conversations.application.customer_chat import CustomerChatService
from .modules.conversations.application.inbox import InboxService
from .modules.conversations.application.ports import AgentRuntime, ConversationUnitOfWorkFactory, MessageSender
from .modules.conversations.application.settings import ChatSettingsService
from .modules.identity.adapters.outbound.persistence.sqlalchemy import SqlUnitOfWork
from .modules.identity.adapters.outbound.security import Argon2PasswordHasher, SecretTokenGenerator
from .modules.identity.application.auth import AuthService, LoginThrottle
from .modules.identity.application.company import CompanyService
from .modules.identity.application.ports import PasswordHasher, TokenGenerator, UnitOfWorkFactory
from .modules.identity.application.team import TeamService
from .modules.identity.domain.login_throttle import ThrottlePolicy
from .modules.knowledge.adapters.outbound.background import InProcessQueue
from .modules.knowledge.adapters.outbound.persistence.sqlalchemy import SqlKnowledgeUnitOfWork
from .modules.knowledge.adapters.outbound.reader import FileReader
from .modules.knowledge.application.ports import DocumentReader, KnowledgeUnitOfWorkFactory
from .modules.knowledge.application.processing import DocumentProcessor
from .modules.knowledge.application.retrieval import Retriever
from .modules.knowledge.application.service import KnowledgeService
from .modules.reports.adapters.outbound.sql_reader import SqlReportsReader
from .modules.reports.application.ports import ReportsReader
from .modules.reports.application.service import ReportsService
from .shared.domain.ports import Clock, SystemClock
from .shared.domain.privacy import AuditLog, PiiRedactor
from .shared.domain.telemetry import NoTelemetry, Telemetry
from .shared.infrastructure.db import make_engine, make_session_factory
from .shared.infrastructure.http.rate_limit import SlidingWindowLimiter
from .shared.infrastructure.privacy.audit import SqlAuditLog
from .shared.infrastructure.privacy.crypto import AesGcmFieldCipher, HmacBlindIndex
from .shared.infrastructure.privacy.redactor import RegexPiiRedactor

#: A checagem de prontidão não pode ficar pendurada num banco lento: passou disso, não está pronta.
READY_TIMEOUT_SECONDS = 2


@dataclass
class Container:
    settings: Settings
    auth: AuthService
    team: TeamService
    company: CompanyService
    chat_settings: ChatSettingsService
    inbox: InboxService
    customer_chat: CustomerChatService
    ai: AiService
    models: ModelGateway
    agents: AgentsService
    agent_suggestions: SuggestionService
    knowledge: KnowledgeService
    knowledge_queue: InProcessQueue
    retriever: Retriever
    reports: ReportsService
    channels: ChannelsService
    telegram_poller: TelegramPoller
    telegram_polling: TelegramPolling
    whatsapp_inbound: WhatsappInbound
    redactor: PiiRedactor
    widget_limiter: SlidingWindowLimiter
    telemetry: Telemetry = field(default_factory=NoTelemetry)
    engine: AsyncEngine | None = None

    async def start(self) -> None:
        """Ao subir a API: retoma os documentos que ficaram no meio do processamento.

        Se o banco ainda não respondeu, a API sobe mesmo assim; o próximo reinício retoma.
        """
        try:
            await self.knowledge.resume()
        except (OSError, SQLAlchemyError):
            logging.getLogger(__name__).warning("não foi possível retomar o processamento dos documentos")
        try:
            indexed = await self.knowledge.index_missing_terms()
            if indexed:
                logging.getLogger(__name__).info("busca por palavra-chave: %d trecho(s) indexado(s)", indexed)
        except (OSError, SQLAlchemyError):
            logging.getLogger(__name__).warning("não foi possível indexar os trechos para a busca por palavra-chave")
        if self.settings.telegram_polling:
            self.telegram_polling.start()

    async def ready(self) -> bool:
        """Se a API consegue atender: o banco responde a uma consulta simples em pouco tempo.

        Sem banco configurado (testes com repositórios em memória), não há o que conferir.
        """
        if self.engine is None:
            return True
        try:
            async with asyncio.timeout(READY_TIMEOUT_SECONDS), self.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except (OSError, SQLAlchemyError, TimeoutError):
            logging.getLogger(__name__).warning("banco indisponível na checagem de prontidão")
            return False
        return True

    async def close(self) -> None:
        await self.telegram_polling.close()
        await self.knowledge_queue.close()
        # O SDK do Langfuse esvazia o lote de forma síncrona (rede): fora do loop de eventos.
        await asyncio.to_thread(self.telemetry.shutdown)
        if self.engine is not None:
            await self.engine.dispose()


def build_container(
    settings: Settings,
    *,
    uow: UnitOfWorkFactory | None = None,
    conversations_uow: ConversationUnitOfWorkFactory | None = None,
    audit: AuditLog | None = None,
    hasher: PasswordHasher | None = None,
    tokens: TokenGenerator | None = None,
    clock: Clock | None = None,
    agent: AgentRuntime | None = None,
    sender: MessageSender | None = None,
    ai_uow: AiUnitOfWorkFactory | None = None,
    llm_providers: dict[ProviderId, LLMProvider] | None = None,
    agents_uow: AgentsUnitOfWorkFactory | None = None,
    rate_source: RateSource | None = None,
    knowledge_uow: KnowledgeUnitOfWorkFactory | None = None,
    document_reader: DocumentReader | None = None,
    reports_reader: ReportsReader | None = None,
    channels_uow: ChannelsUnitOfWorkFactory | None = None,
    telegram_api: TelegramApi | None = None,
    twilio_api: TwilioApi | None = None,
    telemetry: Telemetry | None = None,
) -> Container:
    engine = None
    if (
        uow is None
        or conversations_uow is None
        or audit is None
        or ai_uow is None
        or agents_uow is None
        or knowledge_uow is None
        or reports_reader is None
        or channels_uow is None
    ):
        engine = make_engine(settings.database_url)
        session_factory = make_session_factory(engine)
        cipher = AesGcmFieldCipher(settings.cipher_key)
        index = HmacBlindIndex(settings.index_key)

        def sql_uow() -> SqlUnitOfWork:
            return SqlUnitOfWork(session_factory)

        def sql_conversations_uow() -> SqlConversationUnitOfWork:
            return SqlConversationUnitOfWork(session_factory, cipher, index)

        def sql_ai_uow() -> SqlAiUnitOfWork:
            return SqlAiUnitOfWork(session_factory, cipher)

        uow = uow or sql_uow
        conversations_uow = conversations_uow or sql_conversations_uow
        audit = audit or SqlAuditLog(session_factory)

        def sql_agents_uow() -> SqlAgentsUnitOfWork:
            return SqlAgentsUnitOfWork(session_factory)

        def sql_knowledge_uow() -> SqlKnowledgeUnitOfWork:
            return SqlKnowledgeUnitOfWork(session_factory, cipher, index)

        ai_uow = ai_uow or sql_ai_uow
        reports_reader = reports_reader or SqlReportsReader(session_factory, conversations_uow)
        knowledge_uow = knowledge_uow or sql_knowledge_uow
        agents_uow = agents_uow or sql_agents_uow

        def sql_channels_uow() -> SqlChannelsUnitOfWork:
            return SqlChannelsUnitOfWork(session_factory, cipher)

        channels_uow = channels_uow or sql_channels_uow

    hasher = hasher or Argon2PasswordHasher()
    tokens = tokens or SecretTokenGenerator()
    clock = clock or SystemClock()
    redactor = RegexPiiRedactor()
    providers = llm_providers or {
        ProviderId.ANTHROPIC: AnthropicProvider(),
        ProviderId.OPENAI: OpenAIProvider(),
        ProviderId.GEMINI: GeminiProvider(),
    }
    rates = DailyRate(ai_uow, rate_source or BcbPtaxRates(), clock, settings.usd_brl_rate)
    telemetry = telemetry or _telemetry(settings)
    models = ModelGateway(ai_uow, providers, clock, rates, settings.llm_timeout_seconds, telemetry)
    processor = DocumentProcessor(knowledge_uow, document_reader or FileReader(), models, redactor, clock)
    knowledge_queue = InProcessQueue(processor.process)
    knowledge = KnowledgeService(knowledge_uow, knowledge_queue, clock)
    retriever = Retriever(knowledge_uow, models, clock)
    document_search = DocumentSearch(retriever)
    playbook = Playbook(models, document_search)
    agents = AgentsService(
        agents_uow,
        LangGraphOrchestrator(playbook),
        redactor,
        clock,
        BaseDirectory(knowledge_uow),
        ChatIntro(conversations_uow),
        telemetry,
    )
    telegram_api = telegram_api or HttpTelegramApi()
    twilio_api = twilio_api or HttpTwilioApi()
    sender = sender or ChannelSender(channels_uow, telegram_api, twilio_api, clock, settings.public_api_url)
    inbox = InboxService(conversations_uow, IdentityTeamDirectory(uow), sender, audit, clock)
    customer_chat = CustomerChatService(
        conversations_uow,
        agent or PublishedAgentsRuntime(agents),
        redactor,
        tokens,
        clock,
        timedelta(days=settings.widget_session_ttl_days),
    )
    channels_inbox = ConversationsInbox(customer_chat)
    audio_reception = AudioReception(models, channels_inbox)
    telegram_poller = TelegramPoller(channels_uow, telegram_api, channels_inbox, clock, audio_reception)
    whatsapp_sender = WhatsappSender(twilio_api, settings.public_api_url)
    return Container(
        settings=settings,
        auth=AuthService(uow, hasher, tokens, clock, settings.session_ttl, _login_throttle(settings)),
        team=TeamService(uow, hasher, clock, releaser=inbox),
        company=CompanyService(uow),
        chat_settings=ChatSettingsService(conversations_uow),
        inbox=inbox,
        customer_chat=customer_chat,
        ai=AiService(ai_uow, providers, InboxConversationStats(conversations_uow), clock, rates, knowledge),
        models=models,
        agents=agents,
        agent_suggestions=SuggestionService(models, document_search, BaseDirectory(knowledge_uow)),
        knowledge=knowledge,
        knowledge_queue=knowledge_queue,
        retriever=retriever,
        reports=ReportsService(reports_reader, redactor, clock),
        channels=ChannelsService(channels_uow, telegram_api, twilio_api, clock, settings.public_api_url),
        telegram_poller=telegram_poller,
        telegram_polling=TelegramPolling(telegram_poller),
        whatsapp_inbound=WhatsappInbound(channels_uow, whatsapp_sender, channels_inbox, clock, audio_reception),
        redactor=redactor,
        widget_limiter=SlidingWindowLimiter(settings.widget_rate_limit_per_minute, timedelta(minutes=1), clock),
        telemetry=telemetry,
        engine=engine,
    )


def _telemetry(settings: Settings) -> Telemetry:
    """Langfuse quando as três variáveis estão no .env; senão, nada é enviado."""
    if not settings.langfuse_enabled or settings.langfuse_secret_key is None:
        return NoTelemetry()
    from .shared.infrastructure.observability.langfuse import LangfuseTelemetry

    return LangfuseTelemetry.connect(
        host=str(settings.langfuse_host),
        public_key=str(settings.langfuse_public_key),
        secret_key=settings.langfuse_secret_key.get_secret_value(),
        environment=settings.environment,
    )


def _login_throttle(settings: Settings) -> LoginThrottle:
    window = timedelta(minutes=settings.login_window_minutes)
    return LoginThrottle(
        index=HmacBlindIndex(settings.index_key),
        by_email=ThrottlePolicy(settings.login_email_max_failures, window, timedelta(minutes=1), timedelta(minutes=15)),
        by_ip=ThrottlePolicy(settings.login_ip_max_failures, window, window, window),
    )
