"""Tabelas das conversas.

Colunas com `_enc` guardam texto cifrado (`FieldCipher`); `handle_index` é o índice cego
(`BlindIndex`). Nenhum dado pessoal do cliente fica em claro no banco.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ARRAY, BigInteger, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from assessoria.shared.infrastructure.db import Base, UtcDateTime


class ChatSettingsRow(Base):
    """Configuração do atendimento por empresa: nome do assistente, aviso de privacidade e widget."""

    __tablename__ = "chat_settings"

    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True)
    assistant_name: Mapped[str] = mapped_column(String(40))
    privacy_policy_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    #: Chave pública que vai no código do widget, no site da empresa. Não é segredo.
    widget_key: Mapped[str] = mapped_column(String(40), unique=True)
    #: Sites que podem usar o widget (CORS), ex.: https://www.loja.com.br
    widget_origins: Mapped[list[str]] = mapped_column(ARRAY(String(255)))


class ContactRow(Base):
    __tablename__ = "contacts"
    __table_args__ = (UniqueConstraint("company_id", "channel", "handle_index", name="uq_contacts_handle"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    channel: Mapped[str] = mapped_column(String(16))
    handle_enc: Mapped[str] = mapped_column(Text)
    handle_index: Mapped[str] = mapped_column(String(64))
    name_enc: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime())
    privacy_notice_sent_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)


class WidgetSessionRow(Base):
    """Sessão do visitante no widget. Como a de login: o banco guarda só o SHA-256 do token."""

    __tablename__ = "widget_sessions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    contact_id: Mapped[str] = mapped_column(ForeignKey("contacts.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime())
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime())


class ConversationRow(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        Index("ix_conversations_inbox", "company_id", "mode", "last_message_at"),
        Index("ix_conversations_assignee", "company_id", "assignee_id"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    contact_id: Mapped[str] = mapped_column(ForeignKey("contacts.id", ondelete="CASCADE"), index=True)
    channel: Mapped[str] = mapped_column(String(16))
    mode: Mapped[str] = mapped_column(String(16))
    assignee_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime())
    last_message_at: Mapped[datetime] = mapped_column(UtcDateTime())


class MessageRow(Base):
    __tablename__ = "messages"
    __table_args__ = (Index("ix_messages_thread", "conversation_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    author: Mapped[str] = mapped_column(String(16))
    text_enc: Mapped[str] = mapped_column(Text)
    author_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    #: Nome de quem da equipe escreveu, como estava na hora (não é dado do cliente).
    author_name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    agent_label: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime())
    #: Arquivo do cliente (decisão 0017): só o tipo e o tamanho. O arquivo nunca é baixado.
    media_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    media_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    #: Duração do áudio, em segundos (decisão 0018). O áudio em si nunca é guardado.
    media_duration: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Resposta do bot: o atendimento que a produziu (`agent_runs.id`, decisão 0023). Sem chave
    #: estrangeira: o atendimento é do módulo de agentes.
    run_id: Mapped[str | None] = mapped_column(String(40), nullable=True)


class HandoffRow(Base):
    """Histórico de transbordos. O resumo da conversa mostra o último; o Painel usa todos."""

    __tablename__ = "handoffs"
    __table_args__ = (Index("ix_handoffs_conversation", "conversation_id", "at"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    origin: Mapped[str] = mapped_column(String(8))
    reason: Mapped[str] = mapped_column(String(32))
    note_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    requested_by_name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    assigned_to_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    at: Mapped[datetime] = mapped_column(UtcDateTime())
    taken_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)


class ConversationStateRow(Base):
    """Estado estruturado da conversa (memória). Um registro por conversa, inteiro e cifrado: tem texto
    do cliente (produto, correções, promessas) e o número do pedido. Nunca vai para `agent_runs`,
    `llm_usage` nem para o Langfuse."""

    __tablename__ = "conversation_states"

    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True)
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    data_enc: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime())
