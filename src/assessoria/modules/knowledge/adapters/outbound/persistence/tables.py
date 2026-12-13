"""Tabelas do conhecimento.

`document_files.data_enc` guarda o arquivo original cifrado e `document_chunks.text_enc`, o texto do
trecho cifrado (já sem CPF e cartão). `document_chunks.embedding` é o vetor de busca (pgvector).
"""

from __future__ import annotations

from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import Boolean, ForeignKey, Index, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from assessoria.modules.knowledge.domain.models import EMBEDDING_DIMENSIONS
from assessoria.shared.infrastructure.db import Base, UtcDateTime


class KnowledgeBaseRow(Base):
    __tablename__ = "knowledge_bases"
    __table_args__ = (Index("ix_knowledge_bases_company", "company_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(60))
    description: Mapped[str | None] = mapped_column(String(200), nullable=True)
    internal: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime())


class DocumentRow(Base):
    __tablename__ = "documents"
    __table_args__ = (
        Index("ix_documents_company_updated", "company_id", "updated_at"),
        Index("ix_documents_base_title", "base_id", "title", "version"),
        UniqueConstraint("base_id", "title", "version", name="uq_documents_version"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    base_id: Mapped[str] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(120))
    origin: Mapped[str] = mapped_column(String(8))
    file_type: Mapped[str | None] = mapped_column(String(8), nullable=True)
    file_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pages: Mapped[int | None] = mapped_column(Integer, nullable=True)
    version: Mapped[int] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean)
    stage: Mapped[str] = mapped_column(String(16))
    chunks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(300), nullable=True)
    pii_warning: Mapped[bool] = mapped_column(Boolean)
    #: Trechos deixados de fora por parecerem instrução para o assistente (decisão 0025).
    suspicious_chunks: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    valid_from: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
    valid_until: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime())
    updated_by: Mapped[str] = mapped_column(String(120))


class DocumentFileRow(Base):
    __tablename__ = "document_files"

    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True)
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    media_type: Mapped[str] = mapped_column(String(60))
    data_enc: Mapped[bytes] = mapped_column(LargeBinary)


class DocumentChunkRow(Base):
    __tablename__ = "document_chunks"
    __table_args__ = (
        Index("ix_document_chunks_document", "document_id", "position"),
        Index(
            "ix_document_chunks_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    text_enc: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    embedding_model: Mapped[str] = mapped_column(String(60))
    #: Quantos termos o trecho tem (o tamanho que o BM25 usa). Zero: ainda não indexado.
    term_count: Mapped[int] = mapped_column(Integer, server_default="0")


class DocumentChunkTermRow(Base):
    """Termos de cada trecho para a busca por palavra-chave. O termo é um HMAC por empresa (índice cego):
    o texto dos trechos é cifrado, e um índice de palavras em claro o revelaria."""

    __tablename__ = "document_chunk_terms"
    __table_args__ = (Index("ix_document_chunk_terms_term", "term"),)

    chunk_id: Mapped[str] = mapped_column(ForeignKey("document_chunks.id", ondelete="CASCADE"), primary_key=True)
    term: Mapped[str] = mapped_column(String(64), primary_key=True)
    frequency: Mapped[int] = mapped_column(Integer)
