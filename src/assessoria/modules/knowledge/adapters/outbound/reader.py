"""Leitura do texto dos arquivos.

- PDF: o texto de cada página com `pypdf`. Página sem texto (escaneada) vira imagem PNG com
  `pypdfium2`, para a leitura pelo modelo (etapa `ocr`).
- Imagem: vai inteira para a leitura pelo modelo.
- TXT: UTF-8; se não for, Latin-1 (arquivos antigos do Windows).
"""

from __future__ import annotations

import io

import pypdfium2
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from assessoria.modules.knowledge.application.ports import Page, UnreadableDocument
from assessoria.modules.knowledge.domain.models import FileType
from assessoria.shared.domain.llm import LlmImage

LOCKED_PDF = "O PDF está protegido por senha. Envie uma versão sem senha ou escreva o conteúdo como explicação."
DAMAGED = "Não conseguimos abrir este arquivo. Ele pode estar corrompido. Tente outra versão."
#: Página com menos texto que isso é tratada como escaneada.
MIN_PAGE_TEXT = 20
#: Escala da imagem da página para a leitura (2 = cerca de 144 dpi).
RENDER_SCALE = 2


def _image_media_type(data: bytes) -> str:
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


class FileReader:
    def read(self, file_type: FileType, data: bytes) -> list[Page]:
        if file_type is FileType.TXT:
            try:
                return [Page(data.decode("utf-8"))]
            except UnicodeDecodeError:
                return [Page(data.decode("latin-1"))]
        if file_type is FileType.IMAGE:
            return [Page(None, LlmImage(data, _image_media_type(data)))]
        return self._pdf(data)

    def _pdf(self, data: bytes) -> list[Page]:
        try:
            reader = PdfReader(io.BytesIO(data))
            if reader.is_encrypted and not reader.decrypt(""):
                raise UnreadableDocument(LOCKED_PDF)
            texts = [(page.extract_text() or "").strip() for page in reader.pages]
        except UnreadableDocument:
            raise
        except (PdfReadError, ValueError, KeyError, OSError):
            raise UnreadableDocument(DAMAGED) from None
        if all(len(t) >= MIN_PAGE_TEXT for t in texts):
            return [Page(t) for t in texts]
        rendered = pypdfium2.PdfDocument(data)
        try:
            pages: list[Page] = []
            for number, text in enumerate(texts):
                if len(text) >= MIN_PAGE_TEXT:
                    pages.append(Page(text))
                    continue
                image = rendered[number].render(scale=RENDER_SCALE).to_pil()
                buffer = io.BytesIO()
                image.save(buffer, format="PNG")
                pages.append(Page(None, LlmImage(buffer.getvalue(), "image/png")))
            return pages
        finally:
            rendered.close()
