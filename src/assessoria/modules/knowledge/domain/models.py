"""Domínio do conhecimento: bases, documentos (com versão e validade) e trechos.

O estado que a tela mostra (`status`) é calculado aqui, sempre pelo backend: processando, pronto,
agendado, vencido, erro ou desativado. A validade tem início incluso e fim não incluso.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum

from assessoria.shared.domain.errors import InvalidInput

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_TEXT_LENGTH = 200_000
#: Dimensão dos vetores de busca (OpenAI e Gemini são pedidos com esta dimensão).
EMBEDDING_DIMENSIONS = 1536


class Origin(StrEnum):
    FILE = "file"
    TEXT = "text"


class FileType(StrEnum):
    PDF = "pdf"
    IMAGE = "image"
    TXT = "txt"


class ProcessingStage(StrEnum):
    RECEIVED = "received"
    EXTRACTING = "extracting"
    CHUNKING = "chunking"
    EMBEDDING = "embedding"
    DONE = "done"
    FAILED = "failed"


class DocumentStatus(StrEnum):
    PROCESSING = "processing"
    READY = "ready"
    SCHEDULED = "scheduled"
    EXPIRED = "expired"
    ERROR = "error"
    INACTIVE = "inactive"


#: Quanto do processamento cada etapa representa, para a barra de progresso.
STAGE_PROGRESS = {
    ProcessingStage.RECEIVED: 0.05,
    ProcessingStage.EXTRACTING: 0.2,
    ProcessingStage.CHUNKING: 0.5,
    ProcessingStage.EMBEDDING: 0.7,
}


@dataclass(frozen=True, slots=True)
class KnowledgeBase:
    id: str
    company_id: str
    name: str
    description: str | None
    #: Base interna: só para a equipe, nunca usada em respostas a clientes.
    internal: bool
    created_at: datetime


def validated_base(name: str, description: str | None) -> tuple[str, str | None]:
    name = name.strip()
    if not 2 <= len(name) <= 60:
        raise InvalidInput("Dê à base um nome de 2 a 60 caracteres.", code="invalid_base")
    description = (description or "").strip() or None
    if description and len(description) > 200:
        raise InvalidInput("Use até 200 caracteres na descrição.", code="invalid_base")
    return name, description


def check_validity(valid_from: datetime | None, valid_until: datetime | None) -> None:
    if valid_from and valid_until and valid_until <= valid_from:
        raise InvalidInput("O fim da validade precisa ser depois do início.", code="invalid_validity")


@dataclass(frozen=True, slots=True)
class Document:
    id: str
    company_id: str
    base_id: str
    title: str
    origin: Origin
    file_type: FileType | None
    file_name: str | None
    size_bytes: int | None
    version: int
    active: bool
    stage: ProcessingStage
    updated_at: datetime
    updated_by: str
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    pages: int | None = None
    chunks: int | None = None
    error_message: str | None = None
    #: O texto tinha dado pessoal (CPF e cartão são sempre redigidos; telefone e e-mail, não).
    pii_warning: bool = False
    #: Trechos que pareciam instrução para o assistente e ficaram fora da busca (decisão 0025).
    suspicious_chunks: int = 0

    def status(self, now: datetime) -> DocumentStatus:
        if not self.active:
            return DocumentStatus.INACTIVE
        if self.stage is ProcessingStage.FAILED:
            return DocumentStatus.ERROR
        if self.stage is not ProcessingStage.DONE:
            return DocumentStatus.PROCESSING
        if self.valid_until is not None and self.valid_until <= now:
            return DocumentStatus.EXPIRED
        if self.valid_from is not None and self.valid_from > now:
            return DocumentStatus.SCHEDULED
        return DocumentStatus.READY

    @property
    def progress(self) -> float | None:
        return STAGE_PROGRESS.get(self.stage)

    @property
    def processing(self) -> bool:
        return self.stage not in (ProcessingStage.DONE, ProcessingStage.FAILED)

    def with_changes(self, **changes: object) -> Document:
        return replace(self, **changes)  # type: ignore[arg-type]


@dataclass(frozen=True, slots=True)
class Chunk:
    id: str
    document_id: str
    position: int
    #: Texto do trecho, com CPF e cartão já redigidos. Fica cifrado no banco.
    text: str
    embedding: tuple[float, ...]
    #: Modelo que gerou o vetor. A busca só compara vetores do mesmo modelo.
    embedding_model: str
    #: Termos do texto e a frequência de cada um, para a busca por palavra-chave. Em claro só aqui,
    #: na memória: o banco guarda cada termo como HMAC (ver `keywords`).
    terms: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Passage:
    """Um trecho encontrado pela busca, com de onde ele veio."""

    document_id: str
    title: str
    base_name: str
    text: str
    score: float
