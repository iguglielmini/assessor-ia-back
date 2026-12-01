"""Raiz de composição: liga os casos de uso aos adaptadores escolhidos.

É o único lugar que conhece as duas pontas. Em produção usa SQLAlchemy, Argon2 e as chaves de
privacidade do ambiente; os testes montam o mesmo container com adaptadores em memória
(`tests/fakes.py`).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from .config import Settings
from .modules.agents.adapters.outbound.knowledge import BaseDirectory, DocumentSearch
from .modules.agents.adapters.outbound.langgraph_runtime import LangGraphOrchestrator
from .modules.agents.adapters.outbound.persistence.sqlalchemy import SqlAgentsUnitOfWork
from .modules.agents.application.playbook import Playbook
from .modules.agents.application.ports import AgentsUnitOfWorkFactory
from .modules.agents.application.service import AgentsService
from .modules.ai.adapters.outbound.bcb_ptax import BcbPtaxRates
from .modules.ai.adapters.outbound.conversation_stats import InboxConversationStats
from .modules.ai.adapters.outbound.persistence.sqlalchemy import SqlAiUnitOfWork
from .modules.ai.adapters.outbound.providers import AnthropicProvider, GeminiProvider, OpenAIProvider
from .modules.ai.application.gateway import ModelGateway
from .modules.ai.application.ports import AiUnitOfWorkFactory, LLMProvider, RateSource
from .modules.ai.application.rates import DailyRate
from .modules.ai.application.service import AiService
from .modules.ai.domain.models import ProviderId
from .modules.channels.application.service import ChannelsService
from .modules.conversations.adapters.outbound.agents_runtime import PublishedAgentsRuntime
from .modules.conversations.adapters.outbound.persistence.sqlalchemy import SqlConversationUnitOfWork
from .modules.conversations.adapters.outbound.sender import StoredOnlySender
from .modules.conversations.adapters.outbound.team_directory import IdentityTeamDirectory
from .modules.conversations.application.customer_chat import CustomerChatService
from .modules.conversations.application.inbox import InboxService
from .modules.conversations.application.ports import AgentRuntime, ConversationUnitOfWorkFactory, MessageSender
from .modules.conversations.application.settings import ChatSettingsService
from .modules.identity.adapters.outbound.persistence.sqlalchemy import SqlUnitOfWork
from .modules.identity.adapters.outbound.security import Argon2PasswordHasher, SecretTokenGenerator
from .modules.identity.application.auth import AuthService
from .modules.identity.application.company import CompanyService
from .modules.identity.application.ports import PasswordHasher, TokenGenerator, UnitOfWorkFactory
from .modules.identity.application.team import TeamService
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
from .shared.infrastructure.db import make_engine, make_session_factory
from .shared.infrastructure.http.rate_limit import SlidingWindowLimiter
from .shared.infrastructure.privacy.audit import SqlAuditLog
from .shared.infrastructure.privacy.crypto import AesGcmFieldCipher, HmacBlindIndex
from .shared.infrastructure.privacy.redactor import RegexPiiRedactor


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
    knowledge: KnowledgeService
    knowledge_queue: InProcessQueue
    retriever: Retriever
    reports: ReportsService
    channels: ChannelsService
    redactor: PiiRedactor
    widget_limiter: SlidingWindowLimiter
    engine: AsyncEngine | None = None

    async def start(self) -> None:
        """Ao subir a API: retoma os documentos que ficaram no meio do processamento.

        Se o banco ainda não respondeu, a API sobe mesmo assim; o próximo reinício retoma.
        """
        try:
            await self.knowledge.resume()
        except (OSError, SQLAlchemyError):
            logging.getLogger(__name__).warning("não foi possível retomar o processamento dos documentos")

    async def close(self) -> None:
        await self.knowledge_queue.close()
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
            return SqlKnowledgeUnitOfWork(session_factory, cipher)

        ai_uow = ai_uow or sql_ai_uow
        reports_reader = reports_reader or SqlReportsReader(session_factory, conversations_uow)
        knowledge_uow = knowledge_uow or sql_knowledge_uow
        agents_uow = agents_uow or sql_agents_uow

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
    models = ModelGateway(ai_uow, providers, clock, rates, settings.llm_timeout_seconds)
    processor = DocumentProcessor(knowledge_uow, document_reader or FileReader(), models, redactor, clock)
    knowledge_queue = InProcessQueue(processor.process)
    knowledge = KnowledgeService(knowledge_uow, knowledge_queue, clock)
    retriever = Retriever(knowledge_uow, models, clock)
    playbook = Playbook(models, DocumentSearch(retriever))
    agents = AgentsService(agents_uow, LangGraphOrchestrator(playbook), redactor, clock, BaseDirectory(knowledge_uow))
    inbox = InboxService(conversations_uow, IdentityTeamDirectory(uow), sender or StoredOnlySender(), audit, clock)
    return Container(
        settings=settings,
        auth=AuthService(uow, hasher, tokens, clock, settings.session_ttl),
        team=TeamService(uow, hasher, clock, releaser=inbox),
        company=CompanyService(uow),
        chat_settings=ChatSettingsService(conversations_uow),
        inbox=inbox,
        customer_chat=CustomerChatService(
            conversations_uow,
            agent or PublishedAgentsRuntime(agents),
            redactor,
            tokens,
            clock,
            timedelta(days=settings.widget_session_ttl_days),
        ),
        ai=AiService(ai_uow, providers, InboxConversationStats(conversations_uow), clock, rates, knowledge),
        models=models,
        agents=agents,
        knowledge=knowledge,
        knowledge_queue=knowledge_queue,
        retriever=retriever,
        reports=ReportsService(reports_reader, redactor, clock),
        channels=ChannelsService(settings.public_api_url),
        redactor=redactor,
        widget_limiter=SlidingWindowLimiter(settings.widget_rate_limit_per_minute, timedelta(minutes=1), clock),
        engine=engine,
    )
