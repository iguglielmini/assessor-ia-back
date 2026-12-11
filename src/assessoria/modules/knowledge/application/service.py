"""Casos de uso da tela de Conhecimento.

Todos consultam (`knowledge:view`); administrador e gerente alteram (`knowledge:manage`). O tipo do
arquivo é conferido pelo conteúdo, não só pela extensão. Enviar de novo um arquivo com o mesmo
título cria a versão seguinte; a anterior continua valendo até a nova ficar pronta.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from assessoria.modules.identity.domain.models import Actor
from assessoria.shared.domain.errors import (
    Conflict,
    Forbidden,
    InvalidInput,
    NotFound,
    TooLarge,
    UnsupportedMedia,
)
from assessoria.shared.domain.ids import new_id
from assessoria.shared.domain.permissions import Permission
from assessoria.shared.domain.ports import Clock

from ..domain.models import (
    MAX_TEXT_LENGTH,
    MAX_UPLOAD_BYTES,
    Document,
    FileType,
    KnowledgeBase,
    Origin,
    ProcessingStage,
    check_validity,
    validated_base,
)
from .ports import KnowledgeUnitOfWork, KnowledgeUnitOfWorkFactory, ProcessingQueue, StoredFile

EXTENSIONS = {"pdf": FileType.PDF, "txt": FileType.TXT, "jpg": FileType.IMAGE, "jpeg": FileType.IMAGE}
EXTENSIONS |= {"png": FileType.IMAGE, "webp": FileType.IMAGE}
UNSUPPORTED = "Envie um PDF, uma imagem (JPG, PNG ou WebP) ou um TXT."


@dataclass(frozen=True, slots=True)
class BaseView:
    base: KnowledgeBase
    document_count: int


@dataclass(frozen=True, slots=True)
class DocumentView:
    document: Document
    base_name: str
    now: datetime


@dataclass(frozen=True, slots=True)
class Upload:
    base_id: str
    file_name: str
    data: bytes
    valid_from: datetime | None = None
    valid_until: datetime | None = None


@dataclass(frozen=True, slots=True)
class TextDocument:
    base_id: str
    title: str
    content: str
    valid_from: datetime | None = None
    valid_until: datetime | None = None


@dataclass(frozen=True, slots=True)
class Validity:
    valid_from: datetime | None
    valid_until: datetime | None


@dataclass(frozen=True, slots=True)
class DocumentPatch:
    """O front manda a validade inteira (início e fim, `None` = sem data) ou só `active`."""

    validity: Validity | None = None
    active: bool | None = None


def sniff(file_name: str, data: bytes) -> tuple[FileType, str]:
    """Tipo e media type pelo conteúdo. A extensão precisa concordar com o que o arquivo é de verdade."""
    extension = file_name.lower().rsplit(".", 1)[-1] if "." in file_name else ""
    expected = EXTENSIONS.get(extension)
    if data.startswith(b"%PDF-"):
        actual, media = FileType.PDF, "application/pdf"
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        actual, media = FileType.IMAGE, "image/png"
    elif data.startswith(b"\xff\xd8\xff"):
        actual, media = FileType.IMAGE, "image/jpeg"
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        actual, media = FileType.IMAGE, "image/webp"
    elif expected is FileType.TXT and b"\x00" not in data[:4096]:
        actual, media = FileType.TXT, "text/plain"
    else:
        raise UnsupportedMedia(UNSUPPORTED)
    if expected is not actual:
        raise UnsupportedMedia(UNSUPPORTED)
    return actual, media


class KnowledgeService:
    def __init__(self, uow: KnowledgeUnitOfWorkFactory, queue: ProcessingQueue, clock: Clock) -> None:
        self._uow = uow
        self._queue = queue
        self._clock = clock

    # ---------- bases ----------

    async def list_bases(self, actor: Actor) -> list[BaseView]:
        _require(actor, Permission.KNOWLEDGE_VIEW)
        async with self._uow() as uow:
            documents = await uow.documents.list(actor.company.id)
            return [
                BaseView(b, sum(1 for d in documents if d.base_id == b.id))
                for b in await uow.bases.list(actor.company.id)
            ]

    async def create_base(self, actor: Actor, name: str, description: str | None, internal: bool) -> BaseView:
        _require(actor, Permission.KNOWLEDGE_MANAGE)
        name, description = validated_base(name, description)
        async with self._uow() as uow:
            if any(b.name.casefold() == name.casefold() for b in await uow.bases.list(actor.company.id)):
                raise Conflict("Já existe uma base com esse nome.", code="base_exists")
            base = KnowledgeBase(new_id("b"), actor.company.id, name, description, internal, self._clock.now())
            await uow.bases.add(base)
            await uow.commit()
        return BaseView(base, 0)

    # ---------- documentos ----------

    async def list_documents(self, actor: Actor, base_id: str | None) -> list[DocumentView]:
        _require(actor, Permission.KNOWLEDGE_VIEW)
        async with self._uow() as uow:
            names = {b.id: b.name for b in await uow.bases.list(actor.company.id)}
            documents = await uow.documents.list(actor.company.id, base_id)
        now = self._clock.now()
        return [DocumentView(d, names.get(d.base_id, ""), now) for d in documents]

    async def upload(self, actor: Actor, upload: Upload) -> DocumentView:
        _require(actor, Permission.KNOWLEDGE_MANAGE)
        if not upload.data:
            raise InvalidInput("O arquivo está vazio.", code="file_required")
        if len(upload.data) > MAX_UPLOAD_BYTES:
            raise TooLarge("O arquivo passa de 20 MB.", code="file_too_large")
        file_type, media_type = sniff(upload.file_name, upload.data)
        check_validity(upload.valid_from, upload.valid_until)
        title = upload.file_name.strip()[:120] or "Arquivo sem nome"
        return await self._create(
            actor,
            upload.base_id,
            title,
            StoredFile(upload.data, media_type),
            origin=Origin.FILE,
            file_type=file_type,
            file_name=upload.file_name,
            valid_from=upload.valid_from,
            valid_until=upload.valid_until,
        )

    async def create_text(self, actor: Actor, text: TextDocument) -> DocumentView:
        _require(actor, Permission.KNOWLEDGE_MANAGE)
        title, content = text.title.strip(), text.content.strip()
        if not 3 <= len(title) <= 120:
            raise InvalidInput("Dê um título de 3 a 120 caracteres.", code="invalid_document")
        if len(content) < 20:
            raise InvalidInput("Escreva pelo menos algumas frases.", code="invalid_document")
        if len(content) > MAX_TEXT_LENGTH:
            raise InvalidInput("O texto ficou longo demais. Divida em mais de um documento.", code="invalid_document")
        check_validity(text.valid_from, text.valid_until)
        return await self._create(
            actor,
            text.base_id,
            title,
            StoredFile(content.encode(), "text/plain"),
            origin=Origin.TEXT,
            file_type=None,
            file_name=None,
            valid_from=text.valid_from,
            valid_until=text.valid_until,
        )

    async def update(self, actor: Actor, document_id: str, patch: DocumentPatch) -> DocumentView:
        _require(actor, Permission.KNOWLEDGE_MANAGE)
        async with self._uow() as uow:
            document, base = await _find(uow, actor, document_id)
            changes: dict[str, object] = {}
            if patch.validity is not None:
                check_validity(patch.validity.valid_from, patch.validity.valid_until)
                changes |= {"valid_from": patch.validity.valid_from, "valid_until": patch.validity.valid_until}
            if patch.active is not None:
                changes["active"] = patch.active
            document = document.with_changes(**changes, updated_at=self._clock.now(), updated_by=actor.user.name)
            await uow.documents.save(document)
            await uow.commit()
        return DocumentView(document, base.name, self._clock.now())

    async def reprocess(self, actor: Actor, document_id: str) -> DocumentView:
        _require(actor, Permission.KNOWLEDGE_MANAGE)
        async with self._uow() as uow:
            document, base = await _find(uow, actor, document_id)
            if document.processing:
                raise Conflict("Este documento ainda está sendo processado.", code="already_processing")
            document = document.with_changes(
                stage=ProcessingStage.RECEIVED,
                error_message=None,
                updated_at=self._clock.now(),
                updated_by=actor.user.name,
            )
            await uow.documents.save(document)
            await uow.commit()
        self._queue.submit(document.id)
        return DocumentView(document, base.name, self._clock.now())

    async def reprocess_company(self, company_id: str) -> int:
        """Lê de novo todos os documentos (por exemplo, quando o modelo de embeddings muda)."""
        async with self._uow() as uow:
            documents = [d for d in await uow.documents.list(company_id) if not d.processing]
            for document in documents:
                await uow.documents.save(document.with_changes(stage=ProcessingStage.RECEIVED, error_message=None))
            await uow.commit()
        for document in documents:
            self._queue.submit(document.id)
        return len(documents)

    async def embeddings_changed(self, company_id: str) -> None:
        await self.reprocess_company(company_id)

    async def resume(self) -> int:
        """Ao subir a API: volta a processar o que ficou no meio."""
        async with self._uow() as uow:
            pending = await uow.documents.unfinished()
        for document in pending:
            self._queue.submit(document.id)
        return len(pending)

    async def index_missing_terms(self, batch: int = 500) -> int:
        """Ao subir a API: indexa para a busca por palavra-chave os trechos gravados antes dela (decisão 0021).

        Em lotes, cada um na sua transação: uma base grande não segura o banco numa transação só.
        """
        total = 0
        while True:
            async with self._uow() as uow:
                done = await uow.chunks.index_missing_terms(batch)
                await uow.commit()
            total += done
            if done < batch:
                return total

    async def _create(
        self,
        actor: Actor,
        base_id: str,
        title: str,
        stored: StoredFile,
        *,
        origin: Origin,
        file_type: FileType | None,
        file_name: str | None,
        valid_from: datetime | None,
        valid_until: datetime | None,
    ) -> DocumentView:
        async with self._uow() as uow:
            base = await uow.bases.get(base_id)
            if base is None or base.company_id != actor.company.id:
                raise NotFound("Base não encontrada.", code="base_not_found")
            now = self._clock.now()
            document = Document(
                id=new_id("d"),
                company_id=actor.company.id,
                base_id=base.id,
                title=title,
                origin=origin,
                file_type=file_type,
                file_name=file_name,
                size_bytes=len(stored.data) if origin is Origin.FILE else None,
                version=await uow.documents.last_version(base.id, title) + 1,
                active=True,
                stage=ProcessingStage.RECEIVED,
                updated_at=now,
                updated_by=actor.user.name,
                valid_from=valid_from,
                valid_until=valid_until,
            )
            await uow.documents.add(document)
            await uow.files.save(document.id, actor.company.id, stored)
            await uow.commit()
        self._queue.submit(document.id)
        return DocumentView(document, base.name, now)


def _require(actor: Actor, permission: Permission) -> None:
    if permission not in actor.permissions:
        raise Forbidden()


async def _find(uow: KnowledgeUnitOfWork, actor: Actor, document_id: str) -> tuple[Document, KnowledgeBase]:
    document = await uow.documents.get(document_id)
    base = await uow.bases.get(document.base_id) if document else None
    if document is None or base is None or document.company_id != actor.company.id:
        raise NotFound("Documento não encontrado.", code="document_not_found")
    return document, base
