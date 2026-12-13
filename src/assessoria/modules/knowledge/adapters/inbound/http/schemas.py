"""Contratos HTTP do conhecimento. Mesmos campos de `src/features/knowledge/types.ts` no front.

`piiWarning` é um campo a mais: o documento tinha dado pessoal (CPF e cartão já foram redigidos).
O zod do front ignora campos que não conhece, então ele não quebra a tela até ser usado.
"""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import Field, field_validator

from assessoria.modules.knowledge.application.service import BaseView, DocumentView
from assessoria.modules.knowledge.domain.models import DocumentStatus, FileType, Origin, ProcessingStage
from assessoria.shared.infrastructure.http.schemas import CamelModel, UtcDatetime


def as_utc(value: datetime | None) -> datetime | None:
    """Datas sem fuso são lidas como UTC (o front sempre manda com Z)."""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


class BaseOut(CamelModel):
    id: str
    name: str
    description: str | None
    internal: bool
    document_count: int

    @classmethod
    def of(cls, view: BaseView) -> BaseOut:
        b = view.base
        return cls(
            id=b.id, name=b.name, description=b.description, internal=b.internal, document_count=view.document_count
        )


class NewBaseIn(CamelModel):
    name: str = Field(max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    internal: bool = False


class DocumentOut(CamelModel):
    id: str
    base_id: str
    base_name: str
    title: str
    origin: Origin
    file_type: FileType | None
    file_name: str | None
    size_bytes: int | None
    pages: int | None
    version: int
    status: DocumentStatus
    stage: ProcessingStage
    progress: float | None
    chunks: int | None
    error_message: str | None
    valid_from: UtcDatetime | None
    valid_until: UtcDatetime | None
    updated_at: UtcDatetime
    updated_by: str
    pii_warning: bool
    #: Trechos que pareciam instrução para o assistente e ficaram fora das respostas (decisão 0025).
    suspicious_chunks: int

    @classmethod
    def of(cls, view: DocumentView) -> DocumentOut:
        d = view.document
        return cls(
            id=d.id,
            base_id=d.base_id,
            base_name=view.base_name,
            title=d.title,
            origin=d.origin,
            file_type=d.file_type,
            file_name=d.file_name,
            size_bytes=d.size_bytes,
            pages=d.pages,
            version=d.version,
            status=d.status(view.now),
            stage=d.stage,
            progress=d.progress,
            chunks=d.chunks,
            error_message=d.error_message,
            valid_from=d.valid_from,
            valid_until=d.valid_until,
            updated_at=d.updated_at,
            updated_by=d.updated_by,
            pii_warning=d.pii_warning,
            suspicious_chunks=d.suspicious_chunks,
        )


class _Validity(CamelModel):
    valid_from: datetime | None = None
    valid_until: datetime | None = None

    @field_validator("valid_from", "valid_until")
    @classmethod
    def _utc(cls, value: datetime | None) -> datetime | None:
        return as_utc(value)


class TextDocumentIn(_Validity):
    base_id: str = Field(max_length=40)
    title: str = Field(max_length=500)
    content: str = Field(max_length=250_000)


class DocumentPatchIn(_Validity):
    """Ou a validade (`validFrom` e `validUntil`), ou `active`."""

    active: bool | None = None

    @property
    def has_validity(self) -> bool:
        return bool({"valid_from", "valid_until"} & self.model_fields_set)
