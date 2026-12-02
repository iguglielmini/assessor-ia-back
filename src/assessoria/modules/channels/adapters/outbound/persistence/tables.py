"""Tabelas de canais.

`channel_telegram.token_enc` e `last_chat_enc` são cifrados (`FieldCipher`): o token é segredo da
empresa e o último chat é dado pessoal do cliente. `channel_events` nunca guarda conteúdo de
mensagem nem nome de cliente.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from assessoria.shared.infrastructure.db import Base, UtcDateTime


class TelegramConnectionRow(Base):
    __tablename__ = "channel_telegram"

    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True)
    token_enc: Mapped[str] = mapped_column(Text)
    bot_username: Mapped[str] = mapped_column(String(64))
    bot_name: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16))
    error_message: Mapped[str | None] = mapped_column(String(300), nullable=True)
    update_offset: Mapped[int] = mapped_column(BigInteger, default=0)
    last_chat_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_message_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
    connected_at: Mapped[datetime] = mapped_column(UtcDateTime())


class ChannelEventRow(Base):
    __tablename__ = "channel_events"
    __table_args__ = (Index("ix_channel_events_company_at", "company_id", "at"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    channel: Mapped[str] = mapped_column(String(16))
    kind: Mapped[str] = mapped_column(String(24))
    summary: Mapped[str] = mapped_column(String(200))
    result: Mapped[str | None] = mapped_column(String(200), nullable=True)
    at: Mapped[datetime] = mapped_column(UtcDateTime())
