"""Processamento de um documento: leitura do texto → trechos → vetores de busca.

Cada etapa fica gravada no banco antes de começar (a tela mostra o progresso e, se a API cair no
meio, o processamento é retomado ao subir). Privacidade (CLAUDE.md, LGPD, regra 10):

- CPF e cartão são **sempre** redigidos antes de virar trecho: nunca vão para o modelo de
  embeddings, nunca ficam guardados e nunca chegam a um assistente;
- telefone, e-mail e CNPJ ficam (costumam ser o contato da própria empresa), mas o documento sai
  marcado com `pii_warning` para a tela avisar;
- os trechos ficam cifrados no banco, e o arquivo original também.
"""

from __future__ import annotations

import logging
import re

from assessoria.shared.domain.ids import new_id
from assessoria.shared.domain.injection import detect_in_document
from assessoria.shared.domain.llm import (
    CallContext,
    LanguageModel,
    LlmImage,
    LlmMessage,
    LlmRequest,
    ModelUnavailable,
    Stage,
)
from assessoria.shared.domain.ports import Clock
from assessoria.shared.domain.privacy import PiiKind, PiiRedactor
from assessoria.shared.domain.prompts import PROMPTS

from ..domain.keywords import terms
from ..domain.models import Chunk, Document, FileType, ProcessingStage
from .ports import DocumentReader, KnowledgeUnitOfWorkFactory, UnreadableDocument

log = logging.getLogger(__name__)

CHUNK_SIZE = 3000
CHUNK_OVERLAP = 300
#: Sempre redigidos nos documentos. Os outros tipos ficam e só marcam o aviso.
ALWAYS_REDACTED = (PiiKind.CPF, PiiKind.CARTAO)

OCR_PROMPT = (
    "Transcreva todo o texto visível nesta imagem, em português, na ordem de leitura. Tabelas viram "
    "linhas no formato 'item: valor'. Responda só com o texto transcrito, sem comentários. Se não houver "
    "texto legível, responda vazio."
)
UNREADABLE_IMAGE = (
    "Não conseguimos ler texto nesta imagem. Envie uma foto mais nítida, sem reflexo, ou escreva o conteúdo."
)
UNREADABLE_FILE = "Não conseguimos ler o texto deste arquivo. Tente outra versão ou escreva o conteúdo."
OCR_UNAVAILABLE = (
    "Não conseguimos ler a imagem agora. Confira o modelo de leitura de imagens na tela de IA e tente reprocessar."
)
EMBEDDINGS_UNAVAILABLE = (
    "Não conseguimos preparar a busca deste documento agora. Confira se a OpenAI ou o Gemini está "
    "conectado na tela de IA e reprocesse."
)
FILE_MISSING = "O arquivo deste documento não foi encontrado. Envie de novo."
ONLY_SUSPICIOUS = (
    "Todo o texto deste documento parece instrução para o assistente, não informação para o cliente. "
    "Revise o conteúdo e envie de novo."
)


def ocr_request(image: LlmImage) -> LlmRequest:
    """Leitura do texto de uma imagem (foto ou página escaneada)."""
    return PROMPTS.stamp(
        "leitura",
        LlmRequest(
            system="Você transcreve texto de imagens de documentos de uma empresa.",
            messages=(LlmMessage("user", OCR_PROMPT, images=(image,)),),
            max_tokens=4096,
        ),
    )


PROMPTS.register("leitura", lambda: ocr_request(LlmImage(b"", "image/png")))


def split_text(text: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """Trechos de até `size` caracteres, quebrando em parágrafos e repetindo um pedaço do anterior."""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    pieces: list[str] = []
    for paragraph in paragraphs:
        while len(paragraph) > size:  # parágrafo enorme: corta no último espaço antes do limite
            cut = paragraph.rfind(" ", 0, size)
            cut = cut if cut > size // 2 else size
            pieces.append(paragraph[:cut].strip())
            paragraph = paragraph[cut:].strip()
        pieces.append(paragraph)
    chunks: list[str] = []
    current = ""
    for piece in pieces:
        if current and len(current) + len(piece) + 2 > size:
            chunks.append(current)
            current = current[-overlap:].split(" ", 1)[-1] if overlap else ""
        current = f"{current}\n\n{piece}".strip() if current else piece
    if current:
        chunks.append(current)
    return chunks


class DocumentProcessor:
    def __init__(
        self,
        uow: KnowledgeUnitOfWorkFactory,
        reader: DocumentReader,
        model: LanguageModel,
        redactor: PiiRedactor,
        clock: Clock,
    ) -> None:
        self._uow = uow
        self._reader = reader
        self._model = model
        self._redactor = redactor
        self._clock = clock

    async def process(self, document_id: str) -> None:
        async with self._uow() as uow:
            document = await uow.documents.get(document_id)
            stored = await uow.files.get(document_id) if document else None
        if document is None or not document.processing:
            return
        if stored is None:
            await self._fail(document, FILE_MISSING)
            return
        file_type = document.file_type or FileType.TXT

        document = await self._advance(document, ProcessingStage.EXTRACTING)
        try:
            pages = self._reader.read(file_type, stored.data)
        except UnreadableDocument as error:
            await self._fail(document, error.message)
            return
        try:
            texts = [page.text or await self._ocr(document, page.image) for page in pages]
        except ModelUnavailable:
            await self._fail(document, OCR_UNAVAILABLE)
            return
        text = "\n\n".join(t.strip() for t in texts if t and t.strip())
        if not text:
            await self._fail(document, UNREADABLE_IMAGE if file_type is FileType.IMAGE else UNREADABLE_FILE)
            return

        document = await self._advance(
            document, ProcessingStage.CHUNKING, pages=len(pages) if file_type is FileType.PDF else None
        )
        safe_text, pii_warning = self._protect(text)
        # Trecho que manda no bot ou fala com a IA não vira busca (decisão 0025): fica de fora, e o
        # documento sai marcado para a tela e o aviso do dashboard.
        all_pieces = split_text(safe_text)
        pieces = [p for p in all_pieces if detect_in_document(p) is None]
        suspicious = len(all_pieces) - len(pieces)
        if suspicious:
            log.warning("documento %s: %d trechos com instrução para o assistente", document.id, suspicious)
        if not pieces:
            await self._fail(document.with_changes(suspicious_chunks=suspicious), ONLY_SUSPICIOUS)
            return

        document = await self._advance(
            document, ProcessingStage.EMBEDDING, pii_warning=pii_warning, suspicious_chunks=suspicious
        )
        ctx = CallContext(document.company_id, Stage.EMBEDDINGS)
        try:
            embeddings = await self._model.embed(ctx, pieces)
        except ModelUnavailable:
            await self._fail(document, EMBEDDINGS_UNAVAILABLE)
            return
        chunks = [
            Chunk(new_id("ch"), document.id, n, piece, vector, embeddings.model_id, terms(piece))
            for n, (piece, vector) in enumerate(zip(pieces, embeddings.vectors, strict=True))
        ]
        async with self._uow() as uow:
            await uow.chunks.replace(document.id, chunks)
            await uow.documents.save(
                document.with_changes(stage=ProcessingStage.DONE, chunks=len(chunks), error_message=None)
            )
            await uow.commit()

    def _protect(self, text: str) -> tuple[str, bool]:
        """Redige CPF e cartão; devolve também se havia qualquer dado pessoal (para o aviso)."""
        redaction = self._redactor.redact(text)
        safe = redaction.text
        keep = tuple(f"[{kind.value}_" for kind in ALWAYS_REDACTED)
        for marker, original in redaction.mapping.items():
            if not marker.startswith(keep):
                safe = safe.replace(marker, original)
        # Número de pedido num documento da empresa fica no trecho e não gera o aviso de dado pessoal.
        orders = redaction.originals(PiiKind.PEDIDO)
        return safe, any(marker not in orders for marker in redaction.mapping)

    async def _ocr(self, document: Document, image: LlmImage | None) -> str:
        if image is None:
            return ""
        result = await self._model.generate(CallContext(document.company_id, Stage.OCR), ocr_request(image))
        return result.text

    async def _advance(self, document: Document, stage: ProcessingStage, **changes: object) -> Document:
        document = document.with_changes(stage=stage, **changes)
        async with self._uow() as uow:
            await uow.documents.save(document)
            await uow.commit()
        return document

    async def _fail(self, document: Document, message: str) -> None:
        log.info("documento %s não processado na etapa %s", document.id, document.stage.value)
        await self._advance(document, ProcessingStage.FAILED, error_message=message)
