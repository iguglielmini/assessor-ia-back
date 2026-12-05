"""Foto, vídeo e arquivo do cliente nos canais (decisão 0017): nada é baixado, lido nem guardado.

Os eventos da tela de Canais dizem só o tipo ("Imagem pelo Telegram"), nunca o nome do arquivo, o
endereço da mídia nem o conteúdo.
"""

from __future__ import annotations

from collections.abc import Sequence

from .ports import MediaType, ReceivedMedia

MEDIA_LABELS: dict[MediaType, str] = {"image": "Imagem", "video": "Vídeo", "document": "Arquivo"}
NOT_READ = "Não lida, por segurança"


def media_summary(media: Sequence[ReceivedMedia], channel: str) -> str:
    """ "Imagem pelo Telegram", "Arquivo pelo WhatsApp"; com mais de um, "3 arquivos pelo WhatsApp"."""
    if len(media) > 1:
        return f"{len(media)} arquivos pelo {channel}"
    return f"{MEDIA_LABELS[media[0].kind]} pelo {channel}"


def media_result(caption: str | None) -> str:
    # "recebida", não "respondida": com a conversa na equipe, quem responde a legenda é a pessoa.
    if caption and caption.strip():
        return "Legenda recebida; arquivo não lido, por segurança"
    return NOT_READ
