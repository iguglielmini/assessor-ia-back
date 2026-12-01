"""Rotas da tela de Conhecimento. As regras ficam no KnowledgeService."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, File, Form, UploadFile

from assessoria.modules.identity.adapters.inbound.http.dependencies import ActorDep, ContainerDep
from assessoria.modules.knowledge.application.service import DocumentPatch, TextDocument, Upload, Validity
from assessoria.modules.knowledge.domain.models import MAX_UPLOAD_BYTES
from assessoria.shared.domain.errors import InvalidInput

from .schemas import BaseOut, DocumentOut, DocumentPatchIn, NewBaseIn, TextDocumentIn, as_utc

bases_router = APIRouter(prefix="/knowledge-bases", tags=["knowledge"])
documents_router = APIRouter(prefix="/documents", tags=["knowledge"])


@bases_router.get("")
async def list_bases(actor: ActorDep, container: ContainerDep) -> list[BaseOut]:
    return [BaseOut.of(b) for b in await container.knowledge.list_bases(actor)]


@bases_router.post("", status_code=201)
async def create_base(body: NewBaseIn, actor: ActorDep, container: ContainerDep) -> BaseOut:
    return BaseOut.of(await container.knowledge.create_base(actor, body.name, body.description, body.internal))


@documents_router.get("")
async def list_documents(actor: ActorDep, container: ContainerDep, baseId: str | None = None) -> list[DocumentOut]:
    return [DocumentOut.of(d) for d in await container.knowledge.list_documents(actor, baseId)]


@documents_router.post("", status_code=201)
async def upload(
    actor: ActorDep,
    container: ContainerDep,
    file: Annotated[UploadFile | None, File()] = None,
    baseId: Annotated[str, Form(max_length=40)] = "",
    validFrom: Annotated[datetime | None, Form()] = None,
    validUntil: Annotated[datetime | None, Form()] = None,
) -> DocumentOut:
    if file is None:
        raise InvalidInput("Envie um arquivo.", code="file_required")
    # Lê um byte a mais que o limite: basta para saber se passou, sem carregar um arquivo gigante.
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    view = await container.knowledge.upload(
        actor, Upload(baseId, file.filename or "", data, as_utc(validFrom), as_utc(validUntil))
    )
    return DocumentOut.of(view)


@documents_router.post("/text", status_code=201)
async def create_text(body: TextDocumentIn, actor: ActorDep, container: ContainerDep) -> DocumentOut:
    text = TextDocument(body.base_id, body.title, body.content, body.valid_from, body.valid_until)
    return DocumentOut.of(await container.knowledge.create_text(actor, text))


@documents_router.patch("/{document_id}")
async def update_document(
    document_id: str, body: DocumentPatchIn, actor: ActorDep, container: ContainerDep
) -> DocumentOut:
    validity = Validity(body.valid_from, body.valid_until) if body.has_validity else None
    patch = DocumentPatch(validity=validity, active=body.active)
    return DocumentOut.of(await container.knowledge.update(actor, document_id, patch))


@documents_router.post("/{document_id}/reprocess")
async def reprocess(document_id: str, actor: ActorDep, container: ContainerDep) -> DocumentOut:
    return DocumentOut.of(await container.knowledge.reprocess(actor, document_id))
