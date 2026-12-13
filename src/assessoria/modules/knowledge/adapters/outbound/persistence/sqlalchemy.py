"""Persistência do conhecimento com SQLAlchemy e pgvector. Arquivo e trechos são cifrados aqui."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from types import TracebackType
from typing import Self

from sqlalchemy import ColumnElement, delete, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from assessoria.modules.knowledge.application.ports import SearchQuery, StoredFile
from assessoria.modules.knowledge.domain.keywords import bm25, terms
from assessoria.modules.knowledge.domain.models import (
    Chunk,
    Document,
    FileType,
    KnowledgeBase,
    Origin,
    Passage,
    ProcessingStage,
)
from assessoria.shared.domain.privacy import BlindIndex, FieldCipher

from .tables import DocumentChunkRow, DocumentChunkTermRow, DocumentFileRow, DocumentRow, KnowledgeBaseRow

_FINISHED = (ProcessingStage.DONE.value, ProcessingStage.FAILED.value)


class SqlBaseRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def list(self, company_id: str) -> Sequence[KnowledgeBase]:
        rows = await self._db.scalars(
            select(KnowledgeBaseRow)
            .where(KnowledgeBaseRow.company_id == company_id)
            .order_by(KnowledgeBaseRow.created_at, KnowledgeBaseRow.id)
        )
        return [_base(r) for r in rows]

    async def get(self, base_id: str) -> KnowledgeBase | None:
        row = await self._db.get(KnowledgeBaseRow, base_id)
        return _base(row) if row else None

    async def add(self, base: KnowledgeBase) -> None:
        self._db.add(
            KnowledgeBaseRow(
                id=base.id,
                company_id=base.company_id,
                name=base.name,
                description=base.description,
                internal=base.internal,
                created_at=base.created_at,
            )
        )
        await self._db.flush()


def _base(r: KnowledgeBaseRow) -> KnowledgeBase:
    return KnowledgeBase(r.id, r.company_id, r.name, r.description, r.internal, r.created_at)


class SqlDocumentRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def list(self, company_id: str, base_id: str | None = None) -> Sequence[Document]:
        stmt = select(DocumentRow).where(DocumentRow.company_id == company_id)
        if base_id is not None:
            stmt = stmt.where(DocumentRow.base_id == base_id)
        rows = await self._db.scalars(
            stmt.order_by(DocumentRow.updated_at.desc()).execution_options(populate_existing=True)
        )
        return [_document(r) for r in rows]

    async def get(self, document_id: str) -> Document | None:
        row = await self._db.get(DocumentRow, document_id, populate_existing=True)
        return _document(row) if row else None

    async def add(self, document: Document) -> None:
        self._db.add(DocumentRow(**_document_fields(document)))
        await self._db.flush()

    async def save(self, document: Document) -> None:
        await self._db.execute(
            update(DocumentRow).where(DocumentRow.id == document.id).values(**_document_fields(document))
        )

    async def last_version(self, base_id: str, title: str) -> int:
        value = await self._db.scalar(
            select(func.max(DocumentRow.version)).where(DocumentRow.base_id == base_id, DocumentRow.title == title)
        )
        return int(value or 0)

    async def unfinished(self) -> Sequence[Document]:
        rows = await self._db.scalars(select(DocumentRow).where(DocumentRow.stage.not_in(_FINISHED)))
        return [_document(r) for r in rows]


def _document(r: DocumentRow) -> Document:
    return Document(
        id=r.id,
        company_id=r.company_id,
        base_id=r.base_id,
        title=r.title,
        origin=Origin(r.origin),
        file_type=FileType(r.file_type) if r.file_type else None,
        file_name=r.file_name,
        size_bytes=r.size_bytes,
        version=r.version,
        active=r.active,
        stage=ProcessingStage(r.stage),
        updated_at=r.updated_at,
        updated_by=r.updated_by,
        valid_from=r.valid_from,
        valid_until=r.valid_until,
        pages=r.pages,
        chunks=r.chunks,
        error_message=r.error_message,
        pii_warning=r.pii_warning,
        suspicious_chunks=r.suspicious_chunks,
    )


def _document_fields(d: Document) -> dict[str, object]:
    return {
        "id": d.id,
        "company_id": d.company_id,
        "base_id": d.base_id,
        "title": d.title,
        "origin": d.origin.value,
        "file_type": d.file_type.value if d.file_type else None,
        "file_name": d.file_name,
        "size_bytes": d.size_bytes,
        "pages": d.pages,
        "version": d.version,
        "active": d.active,
        "stage": d.stage.value,
        "chunks": d.chunks,
        "error_message": d.error_message,
        "pii_warning": d.pii_warning,
        "suspicious_chunks": d.suspicious_chunks,
        "valid_from": d.valid_from,
        "valid_until": d.valid_until,
        "updated_at": d.updated_at,
        "updated_by": d.updated_by,
    }


class SqlFileVault:
    def __init__(self, db: AsyncSession, cipher: FieldCipher) -> None:
        self._db = db
        self._cipher = cipher

    async def save(self, document_id: str, company_id: str, file: StoredFile) -> None:
        self._db.add(
            DocumentFileRow(
                document_id=document_id,
                company_id=company_id,
                media_type=file.media_type,
                data_enc=self._cipher.encrypt_bytes(file.data, context=f"document_files.data:{document_id}"),
            )
        )
        await self._db.flush()

    async def get(self, document_id: str) -> StoredFile | None:
        row = await self._db.get(DocumentFileRow, document_id)
        if row is None:
            return None
        data = self._cipher.decrypt_bytes(row.data_enc, context=f"document_files.data:{document_id}")
        return StoredFile(data, row.media_type)


class SqlChunkRepository:
    def __init__(self, db: AsyncSession, cipher: FieldCipher, index: BlindIndex) -> None:
        self._db = db
        self._cipher = cipher
        self._index = index

    def _term(self, company_id: str, term: str) -> str:
        """O termo como HMAC da empresa: a mesma palavra em duas empresas vira códigos diferentes."""
        return self._index.compute(term, scope=f"knowledge.terms:{company_id}")

    async def replace(self, document_id: str, chunks: Sequence[Chunk]) -> None:
        # Os termos saem junto com os trechos (ON DELETE CASCADE).
        await self._db.execute(delete(DocumentChunkRow).where(DocumentChunkRow.document_id == document_id))
        self._db.add_all(
            DocumentChunkRow(
                id=c.id,
                document_id=c.document_id,
                position=c.position,
                text_enc=self._cipher.encrypt(c.text, context=f"document_chunks.text:{c.id}"),
                embedding=list(c.embedding),
                embedding_model=c.embedding_model,
                term_count=sum(c.terms.values()),
            )
            for c in chunks
        )
        await self._db.flush()
        if any(c.terms for c in chunks):
            company_id = await self._db.scalar(select(DocumentRow.company_id).where(DocumentRow.id == document_id))
            self._db.add_all(
                DocumentChunkTermRow(chunk_id=c.id, term=self._term(str(company_id), term), frequency=frequency)
                for c in chunks
                for term, frequency in c.terms.items()
            )
            await self._db.flush()

    async def index_missing_terms(self, limit: int) -> int:
        """Trechos gravados antes da busca por palavra-chave: decifra, conta os termos e grava os HMACs."""
        rows = await self._db.execute(
            select(DocumentChunkRow.id, DocumentChunkRow.text_enc, DocumentRow.company_id)
            .join(DocumentRow, DocumentRow.id == DocumentChunkRow.document_id)
            .where(DocumentChunkRow.term_count == 0)
            .limit(limit)
        )
        done = 0
        for chunk_id, text_enc, company_id in rows.all():
            found = terms(self._open(chunk_id, text_enc))
            # Trecho sem nenhum termo útil fica com 1, para não voltar a cada subida da API.
            await self._db.execute(
                update(DocumentChunkRow)
                .where(DocumentChunkRow.id == chunk_id)
                .values(term_count=max(sum(found.values()), 1))
            )
            self._db.add_all(
                DocumentChunkTermRow(chunk_id=chunk_id, term=self._term(company_id, term), frequency=frequency)
                for term, frequency in found.items()
            )
            done += 1
        await self._db.flush()
        return done

    async def sample(self, company_id: str, base_ids: Sequence[str], now: datetime, limit: int) -> Sequence[Passage]:
        if not base_ids:
            return []
        rows = await self._db.execute(
            select(
                DocumentChunkRow.id, DocumentChunkRow.text_enc, DocumentRow.id, DocumentRow.title, KnowledgeBaseRow.name
            )
            .join(DocumentRow, DocumentRow.id == DocumentChunkRow.document_id)
            .join(KnowledgeBaseRow, KnowledgeBaseRow.id == DocumentRow.base_id)
            .where(*_valid_now(company_id, base_ids, now), DocumentChunkRow.position < 2)
            .order_by(DocumentRow.updated_at.desc(), DocumentRow.id, DocumentChunkRow.position)
            .limit(limit)
        )
        return [
            Passage(document_id, title, base_name, self._open(chunk_id, text_enc), 0.0)
            for chunk_id, text_enc, document_id, title, base_name in rows.all()
        ]

    def _open(self, chunk_id: str, text_enc: str) -> str:
        return self._cipher.decrypt(text_enc, context=f"document_chunks.text:{chunk_id}")

    async def search(self, query: SearchQuery) -> Sequence[Passage]:
        if not query.base_ids:
            return []
        distance = DocumentChunkRow.embedding.cosine_distance(list(query.vector))
        rows = await self._db.execute(
            select(
                DocumentChunkRow.id,
                DocumentChunkRow.text_enc,
                DocumentRow.id,
                DocumentRow.title,
                KnowledgeBaseRow.name,
                distance.label("distance"),
            )
            .join(DocumentRow, DocumentRow.id == DocumentChunkRow.document_id)
            .join(KnowledgeBaseRow, KnowledgeBaseRow.id == DocumentRow.base_id)
            .where(
                *_valid_now(query.company_id, query.base_ids, query.now),
                DocumentChunkRow.embedding_model == query.embedding_model,
            )
            .order_by(distance)
            .limit(query.limit)
        )
        return [
            Passage(
                document_id=document_id,
                title=title,
                base_name=base_name,
                text=self._open(chunk_id, text_enc),
                score=round(1 - float(dist), 4),
            )
            for chunk_id, text_enc, document_id, title, base_name, dist in rows.all()
        ]

    async def keyword_search(self, query: SearchQuery) -> Sequence[Passage]:
        if not query.base_ids or not query.terms:
            return []
        hashed = {self._term(query.company_id, t) for t in query.terms}
        valid = _valid_now(query.company_id, query.base_ids, query.now)
        total, average = (
            await self._db.execute(
                select(func.count(DocumentChunkRow.id), func.avg(DocumentChunkRow.term_count))
                .join(DocumentRow, DocumentRow.id == DocumentChunkRow.document_id)
                .join(KnowledgeBaseRow, KnowledgeBaseRow.id == DocumentRow.base_id)
                .where(*valid)
            )
        ).one()
        if not total:
            return []
        rows = await self._db.execute(
            select(
                DocumentChunkTermRow.chunk_id,
                DocumentChunkTermRow.term,
                DocumentChunkTermRow.frequency,
                DocumentChunkRow.term_count,
            )
            .join(DocumentChunkRow, DocumentChunkRow.id == DocumentChunkTermRow.chunk_id)
            .join(DocumentRow, DocumentRow.id == DocumentChunkRow.document_id)
            .join(KnowledgeBaseRow, KnowledgeBaseRow.id == DocumentRow.base_id)
            .where(*valid, DocumentChunkTermRow.term.in_(hashed))
        )
        matches: dict[str, dict[str, int]] = {}
        lengths: dict[str, int] = {}
        frequency_of: dict[str, int] = {}
        for chunk_id, term, frequency, term_count in rows.all():
            matches.setdefault(chunk_id, {})[term] = frequency
            lengths[chunk_id] = term_count
            frequency_of[term] = frequency_of.get(term, 0) + 1
        scores = bm25(matches, lengths, frequency_of, int(total), float(average or 0))
        best = sorted(scores, key=lambda c: scores[c], reverse=True)[: query.limit]
        if not best:
            return []
        found = await self._db.execute(
            select(
                DocumentChunkRow.id, DocumentChunkRow.text_enc, DocumentRow.id, DocumentRow.title, KnowledgeBaseRow.name
            )
            .join(DocumentRow, DocumentRow.id == DocumentChunkRow.document_id)
            .join(KnowledgeBaseRow, KnowledgeBaseRow.id == DocumentRow.base_id)
            .where(DocumentChunkRow.id.in_(best))
        )
        by_id = {
            chunk_id: Passage(document_id, title, base_name, self._open(chunk_id, text_enc), round(scores[chunk_id], 4))
            for chunk_id, text_enc, document_id, title, base_name in found.all()
        }
        return [by_id[c] for c in best if c in by_id]


def _valid_now(company_id: str, base_ids: Sequence[str], now: datetime) -> list[ColumnElement[bool]]:
    """Documentos que valem agora: da empresa e das bases pedidas, nunca de base interna, ativos, prontos,
    dentro da validade e na versão mais nova que está pronta."""
    newer = aliased(DocumentRow)
    superseded = exists().where(
        newer.base_id == DocumentRow.base_id,
        newer.title == DocumentRow.title,
        newer.version > DocumentRow.version,
        newer.stage == ProcessingStage.DONE.value,
        newer.active.is_(True),
    )
    return [
        DocumentRow.company_id == company_id,
        DocumentRow.base_id.in_(list(base_ids)),
        KnowledgeBaseRow.internal.is_(False),
        DocumentRow.active.is_(True),
        DocumentRow.stage == ProcessingStage.DONE.value,
        or_(DocumentRow.valid_from.is_(None), DocumentRow.valid_from <= now),
        or_(DocumentRow.valid_until.is_(None), DocumentRow.valid_until > now),
        ~superseded,
    ]


class SqlKnowledgeUnitOfWork:
    bases: SqlBaseRepository
    documents: SqlDocumentRepository
    files: SqlFileVault
    chunks: SqlChunkRepository

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], cipher: FieldCipher, index: BlindIndex
    ) -> None:
        self._factory = session_factory
        self._cipher = cipher
        self._index = index

    async def __aenter__(self) -> Self:
        self._db = self._factory()
        self.bases = SqlBaseRepository(self._db)
        self.documents = SqlDocumentRepository(self._db)
        self.files = SqlFileVault(self._db, self._cipher)
        self.chunks = SqlChunkRepository(self._db, self._cipher, self._index)
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self._db.rollback()
        await self._db.close()

    async def commit(self) -> None:
        await self._db.commit()
