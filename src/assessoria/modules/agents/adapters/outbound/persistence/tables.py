"""Tabelas dos agentes.

Rascunhos e publicações guardam a configuração em JSON (texto da empresa, não do cliente). Cada
publicação é uma foto imutável do conjunto. `agent_runs` registra cada execução **sem texto**:
o caminho (intenções, resultado, motivo do transbordo) e os números, para o Painel.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from assessoria.shared.infrastructure.db import Base, UtcDateTime


class AgentRouterDraftRow(Base):
    __tablename__ = "agent_router_drafts"

    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime())


class AgentSpecialistRow(Base):
    __tablename__ = "agent_specialists"
    __table_args__ = (Index("ix_agent_specialists_company", "company_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    draft: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime())
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime())
    #: Marcado para remoção; a linha sai de vez na próxima publicação (decisão 0022).
    removed_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)


class AgentPublicationRow(Base):
    __tablename__ = "agent_publications"

    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    published_at: Mapped[datetime] = mapped_column(UtcDateTime())
    published_by: Mapped[str] = mapped_column(String(120))
    #: {"router": {...}, "specialists": [{"id": ..., "draft": {...}}]}
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)


class AgentRunRow(Base):
    __tablename__ = "agent_runs"
    __table_args__ = (Index("ix_agent_runs_company_created", "company_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True
    )
    version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_test: Mapped[bool] = mapped_column(Boolean)
    outcome: Mapped[str] = mapped_column(String(16))
    handoff: Mapped[str | None] = mapped_column(String(24), nullable=True)
    #: [{"agentId", "agentName", "confidence", "selected"}]: só nomes de agentes e números.
    intents: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    steps: Mapped[int] = mapped_column(Integer)
    latency_ms: Mapped[int] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(String(40), nullable=True)
    #: Ids dos documentos citados nas respostas (para os mais citados, no Painel).
    cited_documents: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    created_at: Mapped[datetime] = mapped_column(UtcDateTime())
