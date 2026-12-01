"""Leitor de arquivos de verdade: PDF com texto, PDF escaneado, PDF com senha, imagem e TXT.

Os arquivos são gerados aqui mesmo (PDF escrito à mão, Pillow e pypdf), sem arquivos binários no repo.
"""

from __future__ import annotations

import io

import pytest
from PIL import Image
from pypdf import PdfWriter

from assessoria.modules.knowledge.adapters.outbound.reader import DAMAGED, LOCKED_PDF, FileReader
from assessoria.modules.knowledge.application.ports import UnreadableDocument
from assessoria.modules.knowledge.domain.models import FileType

TEXT = "Politica de trocas: a primeira troca de tamanho e gratuita em ate 30 dias."


def text_pdf(text: str = TEXT) -> bytes:
    """Um PDF mínimo, com uma página e o texto em Helvetica (tabela xref calculada)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def scanned_pdf() -> bytes:
    """Uma "foto" salva como PDF: página sem nenhum texto."""
    out = io.BytesIO()
    Image.new("RGB", (60, 40), "white").save(out, format="PDF")
    return out.getvalue()


def locked_pdf() -> bytes:
    writer = PdfWriter(clone_from=io.BytesIO(text_pdf()))
    writer.encrypt("segredo")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_pdf_com_texto() -> None:
    [page] = FileReader().read(FileType.PDF, text_pdf())
    assert page.text is not None and "primeira troca" in page.text and page.image is None


def test_pdf_escaneado_vira_imagem_para_a_leitura() -> None:
    [page] = FileReader().read(FileType.PDF, scanned_pdf())
    assert page.text is None and page.image is not None
    assert page.image.media_type == "image/png" and page.image.data.startswith(b"\x89PNG")


def test_pdf_misto_le_o_texto_e_manda_so_a_pagina_sem_texto() -> None:
    writer = PdfWriter()
    writer.append(io.BytesIO(text_pdf()))
    writer.append(io.BytesIO(scanned_pdf()))
    out = io.BytesIO()
    writer.write(out)
    pages = FileReader().read(FileType.PDF, out.getvalue())
    assert [p.text is not None for p in pages] == [True, False]


@pytest.mark.parametrize(("data", "message"), [(locked_pdf(), LOCKED_PDF), (b"%PDF-1.4 quebrado", DAMAGED)])
def test_pdf_com_senha_ou_corrompido(data: bytes, message: str) -> None:
    with pytest.raises(UnreadableDocument) as error:
        FileReader().read(FileType.PDF, data)
    assert error.value.message == message


def test_imagem_e_txt() -> None:
    png = io.BytesIO()
    Image.new("RGB", (10, 10)).save(png, format="PNG")
    [image] = FileReader().read(FileType.IMAGE, png.getvalue())
    assert image.text is None and image.image is not None and image.image.media_type == "image/png"
    assert FileReader().read(FileType.IMAGE, b"RIFF\x00\x00\x00\x00WEBP")[0].image.media_type == "image/webp"  # type: ignore[union-attr]
    assert FileReader().read(FileType.IMAGE, b"\xff\xd8\xff")[0].image.media_type == "image/jpeg"  # type: ignore[union-attr]

    assert FileReader().read(FileType.TXT, "Promoção válida".encode())[0].text == "Promoção válida"
    assert FileReader().read(FileType.TXT, "Promoção válida".encode("latin-1"))[0].text == "Promoção válida"
