"""Portas do módulo de conhecimento."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from types import TracebackType
from typing import Protocol, Self

from assessoria.shared.domain.llm import LlmImage

from ..domain.models import Chunk, Document, FileType, KnowledgeBase, Passage


class BaseRepository(Protocol):
    async def list(self, company_id: str) -> Sequence[KnowledgeBase]:
        """Na ordem de criação."""
        ...

    async def get(self, base_id: str) -> KnowledgeBase | None: ...
    async def add(self, base: KnowledgeBase) -> None: ...


class DocumentRepository(Protocol):
    async def list(self, company_id: str, base_id: str | None = None) -> Sequence[Document]:
        """Do mais recente para o mais antigo (`updated_at`)."""
        ...

    async def get(self, document_id: str) -> Document | None: ...
    async def add(self, document: Document) -> None: ...
    async def save(self, document: Document) -> None: ...
    async def last_version(self, base_id: str, title: str) -> int:
        """A maior versão de um documento com esse título na base (0 se não houver)."""
        ...

    async def unfinished(self) -> Sequence[Document]:
        """De todas as empresas: os que ficaram no meio do processamento (para retomar ao subir a API)."""
        ...


@dataclass(frozen=True, slots=True)
class StoredFile:
    data: bytes
    media_type: str


class FileVault(Protocol):
    """O arquivo original, cifrado em repouso (pode ter dado pessoal)."""

    async def save(self, document_id: str, company_id: str, file: StoredFile) -> None: ...
    async def get(self, document_id: str) -> StoredFile | None: ...


@dataclass(frozen=True, slots=True)
class SearchQuery:
    company_id: str
    base_ids: Sequence[str]
    vector: Sequence[float]
    embedding_model: str
    now: datetime
    limit: int
    #: Termos da pergunta (`keywords.query_terms`), para a busca por palavra-chave.
    terms: tuple[str, ...] = ()


class ChunkRepository(Protocol):
    async def replace(self, document_id: str, chunks: Sequence[Chunk]) -> None:
        """Troca todos os trechos do documento (reprocessar não deixa trecho velho para trás)."""
        ...

    async def search(self, query: SearchQuery) -> Sequence[Passage]:
        """Os trechos mais próximos, só de documentos que valem agora:

        da empresa e das bases pedidas, nunca de base interna, ativos, prontos, dentro da validade e
        na versão mais nova que está pronta; com vetores do mesmo modelo de embedding.
        """
        ...

    async def keyword_search(self, query: SearchQuery) -> Sequence[Passage]:
        """Os trechos com mais termos da pergunta (BM25), com os mesmos filtros de `search` e sem vetor."""
        ...

    async def index_missing_terms(self, limit: int) -> int:
        """Indexa os termos de trechos gravados antes da busca por palavra-chave. Devolve quantos indexou."""
        ...

    async def sample(self, company_id: str, base_ids: Sequence[str], now: datetime, limit: int) -> Sequence[Passage]:
        """O começo dos documentos que valem agora nessas bases (mesmos filtros da busca, sem o vetor)."""
        ...


class KnowledgeUnitOfWork(Protocol):
    @property
    def bases(self) -> BaseRepository: ...
    @property
    def documents(self) -> DocumentRepository: ...
    @property
    def files(self) -> FileVault: ...
    @property
    def chunks(self) -> ChunkRepository: ...

    async def __aenter__(self) -> Self: ...
    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None: ...
    async def commit(self) -> None: ...


class KnowledgeUnitOfWorkFactory(Protocol):
    def __call__(self) -> KnowledgeUnitOfWork: ...


@dataclass(frozen=True, slots=True)
class Page:
    """Uma página lida. Sem texto (foto, PDF escaneado), vem a imagem para a leitura pelo modelo."""

    text: str | None
    image: LlmImage | None = None


class UnreadableDocument(Exception):
    """O arquivo não pode ser lido (com senha, corrompido). `message` é a explicação para a tela."""

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)


class DocumentReader(Protocol):
    def read(self, file_type: FileType, data: bytes) -> list[Page]: ...


class ProcessingQueue(Protocol):
    """Processa documentos em segundo plano. A etapa fica gravada no banco a cada passo."""

    def submit(self, document_id: str) -> None: ...
