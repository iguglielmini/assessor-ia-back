"""Áudio do cliente pelo Telegram ou pelo WhatsApp (decisão 0018): baixar, transcrever e descartar.

1. Confere o formato e o limite (3 minutos; e 8 MB, porque o Twilio não informa a duração). Acima do
   limite, quando o canal informa, o áudio nem é baixado.
2. Baixa com a credencial do canal, só para a memória do processo.
3. Transcreve pelo `MediaTranscriber` (modelo da etapa Áudio, com o reserva). Se passar de alguns
   segundos, o cliente recebe "Recebi seu áudio, já te respondo".
4. O áudio é descartado; a transcrição vai para o atendimento como uma mensagem escrita (o
   `PiiRedactor` roda lá, antes de qualquer modelo). Sem transcrição, o cliente recebe o pedido para
   escrever e o agente não responde.

Nada do áudio, da transcrição, do `file_id` ou do endereço vai para log ou evento.

O atendimento já corre fora do caminho do pedido, na fila de cada cliente: no Telegram, a leitura
atende cada chat em ordem; no WhatsApp, o webhook responde na hora e o atendimento roda depois, com uma
trava por número. A transcrição entra nessa mesma fila.
"""

from __future__ import annotations

import asyncio
import logging
import struct
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace

from assessoria.shared.domain.llm import AudioClip, CallContext, MediaTranscriber, ModelUnavailable, Stage

from .ports import AudioProblem, CustomerInbox, DownloadFailed, Inbound, MediaTooLarge, ReceivedAudio

logger = logging.getLogger(__name__)

#: Duração máxima de um áudio (3 minutos). O texto do pedido ao cliente fica no módulo de conversas.
MAX_AUDIO_SECONDS = 180
#: Tamanho máximo do download: 3 minutos de áudio comprimido cabem com folga.
MAX_AUDIO_BYTES = 8 * 1024 * 1024
#: Depois disso sem transcrição pronta, o cliente fica sabendo que o áudio chegou.
ACK_AFTER_SECONDS = 3.0
AUDIO_RECEIVED_REPLY = "Recebi seu áudio, já te respondo."

#: Formatos que os provedores de transcrição aceitam, já normalizados.
_FORMATS = {
    "audio/ogg": "audio/ogg",
    "audio/opus": "audio/ogg",
    "audio/oga": "audio/ogg",
    "audio/mpeg": "audio/mpeg",
    "audio/mp3": "audio/mpeg",
    "audio/mp4": "audio/mp4",
    "audio/m4a": "audio/mp4",
    "audio/x-m4a": "audio/mp4",
    "audio/aac": "audio/aac",
    "audio/wav": "audio/wav",
    "audio/x-wav": "audio/wav",
    "audio/wave": "audio/wav",
    "audio/webm": "audio/webm",
    "audio/flac": "audio/flac",
    "audio/x-flac": "audio/flac",
}


def audio_format(content_type: str) -> str | None:
    """O formato normalizado (`audio/ogg; codecs=opus` vira `audio/ogg`). None: não dá para transcrever."""
    return _FORMATS.get(content_type.split(";", 1)[0].strip().lower())


def ogg_seconds(data: bytes) -> int | None:
    """Duração de um áudio Ogg Opus (a nota de voz do WhatsApp e do Telegram), lida do próprio arquivo:
    a posição da última página dividida por 48 kHz. None se não for Ogg Opus."""
    if not data.startswith(b"OggS") or b"OpusHead" not in data[:200]:
        return None
    last = data.rfind(b"OggS")
    if last < 0 or len(data) < last + 14:
        return None
    (granule,) = struct.unpack_from("<q", data, last + 6)
    return round(granule / 48_000) if granule > 0 else None


@dataclass(frozen=True, slots=True)
class AudioOutcome:
    inbound: Inbound
    #: Resultado para o evento do canal (sem conteúdo).
    result: str


@dataclass(frozen=True, slots=True)
class _Heard:
    transcript: str | None
    seconds: int | None
    problem: AudioProblem | None


class AudioReception:
    def __init__(
        self, transcriber: MediaTranscriber, inbox: CustomerInbox, ack_after: float = ACK_AFTER_SECONDS
    ) -> None:
        self._transcriber = transcriber
        self._inbox = inbox
        self._ack_after = ack_after

    async def receive(
        self,
        company_id: str,
        channel: str,
        handle: str,
        name: str,
        audio: ReceivedAudio,
        download: Callable[[int], Awaitable[bytes]],
        send: Callable[[str], Awaitable[None]],
    ) -> AudioOutcome:
        """Atende um áudio. `download(max_bytes)` baixa pelo canal (levanta `MediaTooLarge` ou
        `DownloadFailed`); `send` manda o aviso de espera. Devolve o que mandar ao cliente."""
        started = time.perf_counter()
        heard = await self._listen(company_id, audio, download, send)
        heard_audio = replace(audio, seconds=heard.seconds, ref=())
        inbound = await self._inbox.receive_audio(
            company_id, channel, handle, name, heard_audio, heard.transcript, heard.problem
        )
        if heard.problem == "too_long":
            return AudioOutcome(inbound, "Mais de 3 minutos: pedimos um mais curto")
        if heard.problem is not None:
            return AudioOutcome(inbound, "Não transcrito: pedimos texto")
        if not inbound.replies:
            return AudioOutcome(inbound, "Transcrito e entregue para a equipe")
        elapsed = f"{time.perf_counter() - started:.1f}".replace(".", ",")
        result = f"Transcrito e respondido em {elapsed} s"
        return AudioOutcome(inbound, result + (" e passado para a equipe" if inbound.handed_off else ""))

    async def _listen(
        self,
        company_id: str,
        audio: ReceivedAudio,
        download: Callable[[int], Awaitable[bytes]],
        send: Callable[[str], Awaitable[None]],
    ) -> _Heard:
        media_type = audio_format(audio.media_type)
        if _too_long(audio.seconds) or (audio.size_bytes or 0) > MAX_AUDIO_BYTES:
            return _Heard(None, audio.seconds, "too_long")  # nem baixa
        if media_type is None:
            return _Heard(None, audio.seconds, "failed")
        work = asyncio.ensure_future(self._transcribe(company_id, media_type, audio, download))
        done, _ = await asyncio.wait({work}, timeout=self._ack_after)
        if not done:
            try:
                await send(AUDIO_RECEIVED_REPLY)
            except Exception:  # o aviso de espera é cortesia: a falha não pode largar a transcrição
                logger.warning("aviso de áudio recebido não enviado (empresa %s)", company_id)
        return await work

    async def _transcribe(
        self, company_id: str, media_type: str, audio: ReceivedAudio, download: Callable[[int], Awaitable[bytes]]
    ) -> _Heard:
        try:
            data = await download(MAX_AUDIO_BYTES)
        except MediaTooLarge:
            return _Heard(None, audio.seconds, "too_long")
        except DownloadFailed:
            logger.warning("áudio não baixado (empresa %s)", company_id)
            return _Heard(None, audio.seconds, "failed")
        seconds = audio.seconds or (ogg_seconds(data) if media_type == "audio/ogg" else None)
        if _too_long(seconds):
            return _Heard(None, seconds, "too_long")
        clip = AudioClip(data, media_type, seconds)
        del data  # o áudio só vive até a transcrição
        try:
            transcript = await self._transcriber.transcribe(CallContext(company_id, Stage.AUDIO), clip)
        except ModelUnavailable:
            logger.warning("áudio não transcrito (empresa %s)", company_id)
            return _Heard(None, seconds, "failed")
        finally:
            del clip
        seconds = seconds or transcript.seconds
        if _too_long(seconds):
            return _Heard(None, seconds, "too_long")
        if not transcript.text.strip():
            return _Heard(None, seconds, "failed")
        return _Heard(transcript.text, seconds, None)


def _too_long(seconds: int | None) -> bool:
    return seconds is not None and seconds > MAX_AUDIO_SECONDS
