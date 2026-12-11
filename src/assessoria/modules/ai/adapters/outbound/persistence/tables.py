"""Tabelas de IA.

`ai_provider_keys.key_enc` guarda a chave cifrada (`FieldCipher`). `llm_usage` nunca guarda o
texto enviado nem o recebido: só metadados da chamada (LGPD, regras 2 e 9).
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Boolean, Date, ForeignKey, Index, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from assessoria.shared.infrastructure.db import Base, UtcDateTime


class AiProviderKeyRow(Base):
    __tablename__ = "ai_provider_keys"

    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True)
    provider: Mapped[str] = mapped_column(String(16), primary_key=True)
    key_enc: Mapped[str] = mapped_column(Text)
    checked_at: Mapped[datetime] = mapped_column(UtcDateTime())


class AiStageRow(Base):
    __tablename__ = "ai_stages"

    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True)
    stage: Mapped[str] = mapped_column(String(16), primary_key=True)
    model_id: Mapped[str] = mapped_column(String(60))
    fallback_model_id: Mapped[str | None] = mapped_column(String(60), nullable=True)


class AiBudgetRow(Base):
    __tablename__ = "ai_budgets"

    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True)
    #: Em reais. Nulo: sem limite.
    monthly_limit: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    on_limit: Mapped[str] = mapped_column(String(16))


class ExchangeRateRow(Base):
    """Cotação do dólar por dia útil (PTAX de venda). Vale para todas as empresas."""

    __tablename__ = "exchange_rates"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    #: A PTAX tem 5 casas decimais.
    usd_brl: Mapped[Decimal] = mapped_column(Numeric(10, 5))
    source: Mapped[str] = mapped_column(String(32))


class LlmUsageRow(Base):
    __tablename__ = "llm_usage"
    __table_args__ = (Index("ix_llm_usage_company_created", "company_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    #: Some quando a conversa é apagada ou anonimizada; o custo continua no total da empresa.
    conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True
    )
    run_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    agent_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    stage: Mapped[str] = mapped_column(String(16))
    provider: Mapped[str] = mapped_column(String(16))
    #: Onde o provedor processou (transferência internacional, regra 9).
    region: Mapped[str | None] = mapped_column(String(32), nullable=True)
    model_id: Mapped[str] = mapped_column(String(60))
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    latency_ms: Mapped[int] = mapped_column(Integer)
    is_fallback: Mapped[bool] = mapped_column(Boolean)
    error: Mapped[str | None] = mapped_column(String(40), nullable=True)
    cost_brl: Mapped[Decimal] = mapped_column(Numeric(14, 6))
    #: Parte de `input_tokens` lida do cache e gravada nele, e quanto o cache economizou (decisão 0016).
    cache_read_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    cache_write_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    #: Molde de prompt (`nome@versão`, decisão 0022). A versão da configuração da empresa vem pelo
    #: `run_id` (`agent_runs.version`).
    prompt: Mapped[str | None] = mapped_column(String(48), nullable=True)
    cache_savings_brl: Mapped[Decimal] = mapped_column(Numeric(14, 6), server_default="0")
    #: Segundos de áudio transcritos (etapa Áudio, decisão 0018). Nunca o texto nem o áudio.
    audio_seconds: Mapped[int] = mapped_column(Integer, server_default="0")
    price_version: Mapped[str] = mapped_column(String(16))
    usd_brl: Mapped[Decimal] = mapped_column(Numeric(10, 5))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime())
