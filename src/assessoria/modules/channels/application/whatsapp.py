"""WhatsApp pelo Sandbox do Twilio: webhook assinado, atendimento em segundo plano e envio pela API REST.

O Twilio chama o nosso webhook a cada mensagem e espera no máximo 15 s pela resposta; o agente
pode levar até ~30 s. Por isso o webhook só confere a assinatura, ignora reenvios e responde na
hora; o atendimento roda depois (`deliver`) e as respostas saem pela API de mensagens do Twilio.

Mensagens do mesmo cliente são atendidas em ordem (uma trava por número); de clientes diferentes,
em paralelo. A trava é em memória: vale para uma instância da API, como a leitura do Telegram.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import logging
import re
import time
import weakref
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import timedelta

from assessoria.shared.domain.errors import DomainError, Forbidden, NotFound
from assessoria.shared.domain.ids import new_id
from assessoria.shared.domain.ports import Clock

from ..domain.models import MAX_JOINED, ChannelEvent, ChannelStatus, EventKind, WhatsappConnection
from .audio import AudioReception
from .media import media_result, media_summary
from .ports import (
    ChannelsUnitOfWorkFactory,
    CustomerInbox,
    DownloadFailed,
    MediaType,
    ReceivedAudio,
    ReceivedMedia,
    TwilioApi,
    TwilioRefused,
    TwilioRejected,
    TwilioUnavailable,
)

logger = logging.getLogger(__name__)

WHATSAPP = "whatsapp"
#: Limite do Twilio por mensagem de WhatsApp.
MAX_MESSAGE = 1600
#: Por quanto tempo um id de mensagem recebida é lembrado para ignorar reenvios.
REMEMBER_IDS = timedelta(days=7)
NOT_TEXT_REPLY = "Por enquanto eu só consigo ler mensagens de texto. Pode escrever a sua dúvida?"
FAILED_REPLY = "Tive um problema para responder agora. Pode mandar de novo em instantes?"
REJECTED_MESSAGE = (
    "O Twilio recusou as credenciais. O Auth Token pode ter sido trocado no painel. Salve os dados de novo."
)
#: O que os códigos de erro mais comuns do Twilio querem dizer, para a tela de Canais.
REFUSED_REASONS = {
    63016: "passou de 24 horas desde a última mensagem desse número",
    63015: "o número não está mais no Sandbox (a entrada vale 3 dias)",
    63003: "o número não está no WhatsApp",
    21211: "o número não é válido",
    21608: "o número não está liberado na conta de teste",
}

_BOLD = re.compile(r"\*\*(.+?)\*\*")
#: Fim do endereço de uma mídia no Twilio: os ids da mensagem e da mídia, para apagar. O endereço em si
#: não é guardado nem baixado.
_MEDIA_URL = re.compile(r"/Messages/([A-Z]{2}[0-9a-fA-F]{32})/Media/(ME[0-9a-fA-F]{32})/?$")
#: O Twilio manda no máximo 10 mídias por mensagem.
MAX_MEDIA = 10
MEDIA_NOT_DELETED = "Não foi apagada da conta do Twilio. Apague pelo Console do Twilio"
#: Um texto que é só um nome de arquivo ("RG_joana.pdf"). O Twilio não documenta mandar o nome do
#: arquivo no Body, mas, se mandar, ele não vira legenda nem vai ao modelo.
_FILENAME = re.compile(r"^[^\s/\\]{1,200}\.[A-Za-z0-9]{1,5}$")


def signature(auth_token: str, url: str, params: Mapping[str, str]) -> str:
    """A assinatura do Twilio: HMAC-SHA1 da URL seguida dos parâmetros em ordem alfabética, em base64."""
    payload = url + "".join(f"{key}{params[key]}" for key in sorted(params))
    digest = hmac.new(auth_token.encode(), payload.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def valid_signature(auth_token: str, url: str, params: Mapping[str, str], received: str) -> bool:
    return bool(received) and hmac.compare_digest(signature(auth_token, url, params), received)


def to_whatsapp(text: str) -> str:
    """A formatação das respostas no WhatsApp: **negrito** vira *negrito*; listas com "- " já funcionam."""
    return _BOLD.sub(r"*\1*", text)


def whatsapp_chunks(text: str) -> list[str]:
    """Quebra respostas longas em mensagens de até 1600 caracteres, sem cortar parágrafo ao meio."""
    chunks: list[str] = []
    current = ""
    for paragraph in to_whatsapp(text).split("\n\n"):
        candidate = f"{current}\n\n{paragraph}" if current else paragraph
        if len(candidate) <= MAX_MESSAGE:
            current = candidate
            continue
        if current:
            chunks.append(current)
        while len(paragraph) > MAX_MESSAGE:
            chunks.append(paragraph[:MAX_MESSAGE])
            paragraph = paragraph[MAX_MESSAGE:]
        current = paragraph
    if current:
        chunks.append(current)
    return chunks


def media_type(content_type: str) -> MediaType | None:
    """O tipo pelo Content-Type que o Twilio informa. Áudio: None (é transcrito, `audio_of`)."""
    mime = content_type.strip().lower()
    if mime.startswith("audio/"):
        return None
    if mime.startswith("image/"):
        return "image"
    if mime.startswith("video/"):
        return "video"
    return "document"


def media_of(params: Mapping[str, str]) -> tuple[tuple[ReceivedMedia, ...], tuple[tuple[str, str], ...]]:
    """As mídias de uma mensagem do webhook, sem baixar: o tipo de cada uma (o Twilio não informa o
    tamanho no webhook) e os pares (mensagem, mídia) para apagar depois. Áudio também é apagado."""
    count = params.get("NumMedia", "0")
    total = min(int(count), MAX_MEDIA) if count.isdigit() else 0
    media: list[ReceivedMedia] = []
    stored: list[tuple[str, str]] = []
    for i in range(total):
        match = _MEDIA_URL.search(params.get(f"MediaUrl{i}", ""))
        if match:
            stored.append((match.group(1), match.group(2)))
        kind = media_type(params.get(f"MediaContentType{i}", ""))
        if kind is not None:
            media.append(ReceivedMedia(kind))
    return tuple(media), tuple(stored)


def audio_of(params: Mapping[str, str]) -> ReceivedAudio | None:
    """O primeiro áudio da mensagem, ainda não baixado: o tipo e os ids para baixar. O Twilio não
    informa tamanho nem duração no webhook (a duração vem do arquivo ou do provedor de transcrição)."""
    count = params.get("NumMedia", "0")
    total = min(int(count), MAX_MEDIA) if count.isdigit() else 0
    for i in range(total):
        content_type = params.get(f"MediaContentType{i}", "")
        match = _MEDIA_URL.search(params.get(f"MediaUrl{i}", ""))
        if content_type.strip().lower().startswith("audio/") and match:
            return ReceivedAudio(content_type, ref=(match.group(1), match.group(2)))
    return None


def refused_reason(code: int | None) -> str:
    return REFUSED_REASONS.get(code or 0, f"erro {code} do Twilio" if code else "recusada pelo Twilio")


def phone_of(address: str) -> str:
    """ "whatsapp:+558391177678" vira "+558391177678". O número fica como o WhatsApp entregou (com ou
    sem o 9 dos celulares brasileiros): o mesmo cliente chega sempre do mesmo jeito, e a resposta
    precisa voltar para esse mesmo endereço."""
    number = address.removeprefix("whatsapp:").strip()
    return number if re.fullmatch(r"\+\d{8,15}", number) else ""


class WhatsappSender:
    """Envia textos pelo Sandbox, já formatados e quebrados, com o aviso de entrega quando há URL pública."""

    def __init__(self, api: TwilioApi, public_api_url: str) -> None:
        self._api = api
        self._public_api_url = public_api_url.rstrip("/")

    def status_callback(self, connection: WhatsappConnection) -> str | None:
        # O Twilio só alcança um endereço público (o túnel, em desenvolvimento).
        if not self._public_api_url.startswith("https://"):
            return None
        return f"{self._public_api_url}/webhooks/twilio/status/{connection.webhook_key}"

    async def send(self, connection: WhatsappConnection, to: str, text: str) -> None:
        callback = self.status_callback(connection)
        for chunk in whatsapp_chunks(text):
            await self._api.send_whatsapp(connection.account_sid, connection.auth_token, to, chunk, callback)

    async def delete_media(self, connection: WhatsappConnection, message_sid: str, media_sid: str) -> None:
        await self._api.delete_media(connection.account_sid, connection.auth_token, message_sid, media_sid)

    async def download_media(
        self, connection: WhatsappConnection, message_sid: str, media_sid: str, max_bytes: int
    ) -> bytes:
        return await self._api.download_media(
            connection.account_sid, connection.auth_token, message_sid, media_sid, max_bytes
        )


@dataclass(frozen=True, slots=True)
class Delivery:
    """Uma mensagem aceita pelo webhook, para atender depois de responder ao Twilio."""

    connection: WhatsappConnection
    number: str
    name: str
    #: None quando a mensagem não tem texto. Com mídia, é a legenda.
    text: str | None
    #: Imagem, vídeo ou documento (decisão 0017): só o tipo. Nada foi baixado.
    media: tuple[ReceivedMedia, ...] = ()
    #: (mensagem, mídia) de cada arquivo guardado no Twilio, inclusive áudio, para apagar depois.
    twilio_media: tuple[tuple[str, str], ...] = ()
    #: Áudio (decisão 0018): baixado, transcrito e descartado. Só quando não há outra mídia.
    audio: ReceivedAudio | None = None


class WhatsappInbound:
    def __init__(
        self,
        uow: ChannelsUnitOfWorkFactory,
        sender: WhatsappSender,
        inbox: CustomerInbox,
        clock: Clock,
        audio: AudioReception,
    ) -> None:
        self._uow = uow
        self._sender = sender
        self._inbox = inbox
        self._clock = clock
        self._audio_reception = audio
        self._locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()

    async def accept(self, key: str, url: str, params: Mapping[str, str], received: str) -> Delivery | None:
        """Confere e registra a mensagem que o Twilio entregou. None: nada a atender (reenvio, sem remetente)."""
        connection = await self._authentic(key, url, params, received)
        message_id = params.get("MessageSid") or params.get("SmsSid") or ""
        number = phone_of(params.get("From", ""))
        if not message_id or not number:
            return None
        now = self._clock.now()
        async with self._uow() as uow:
            if not await uow.inbound_ids.remember(f"twilio:{message_id}", connection.company_id, now):
                await uow.events.add(
                    self._event(connection, EventKind.DUPLICATE, "Mensagem repetida pelo Twilio", "Ignorada")
                )
                await uow.commit()
                return None
            await uow.inbound_ids.forget_before(now - REMEMBER_IDS)
            current = await uow.whatsapp.get(connection.company_id) or connection
            joined = (number, *(n for n in current.joined if n != number))[:MAX_JOINED]
            current = replace(current, joined=joined, last_message_at=now)
            await uow.whatsapp.save(current)
            await uow.commit()
        text = params.get("Body", "")
        media, twilio_media = media_of(params)
        if media and _FILENAME.match(text.strip()):
            text = ""
        return Delivery(
            current,
            number,
            params.get("ProfileName", ""),
            text if text.strip() else None,
            media,
            twilio_media,
            None if media else audio_of(params),
        )

    async def deliver(self, delivery: Delivery) -> None:
        """Atende a mensagem e manda as respostas. Nunca levanta: roda depois da resposta ao Twilio."""
        lock = self._locks.setdefault(f"{delivery.connection.company_id}:{delivery.number}", asyncio.Lock())
        async with lock:
            events = [await self._attend(delivery)]
        # Depois de registrar: a mídia sai da conta do Twilio (decisão 0017), mesmo se o atendimento falhou.
        if not await self._delete_media(delivery):
            events.append(
                self._event(delivery.connection, EventKind.MEDIA_NOT_DELETED, "Mídia no Twilio", MEDIA_NOT_DELETED)
            )
        async with self._uow() as uow:
            for event in events:
                await uow.events.add(event)
            await uow.commit()

    async def _delete_media(self, delivery: Delivery) -> bool:
        """Apaga as mídias da mensagem no Twilio. False se alguma ficou (sem quebrar o fluxo)."""
        deleted = True
        for message_sid, media_sid in delivery.twilio_media:
            try:
                await self._sender.delete_media(delivery.connection, message_sid, media_sid)
            except (TwilioRejected, TwilioRefused, TwilioUnavailable):
                deleted = False
        if not deleted:
            logger.warning("mídia não apagada no Twilio (empresa %s)", delivery.connection.company_id)
        return deleted

    async def status(self, key: str, url: str, params: Mapping[str, str], received: str) -> None:
        """Aviso de entrega do Twilio. Só a falha vira evento: "entregue" é o normal."""
        connection = await self._authentic(key, url, params, received)
        state = params.get("MessageStatus", "")
        message_id = params.get("MessageSid", "")
        if state not in ("failed", "undelivered") or not message_id:
            return
        code = params.get("ErrorCode", "")
        reason = refused_reason(int(code) if code.isdigit() else None)
        async with self._uow() as uow:
            if not await uow.inbound_ids.remember(
                f"twilio-status:{message_id}", connection.company_id, self._clock.now()
            ):
                return
            await uow.events.add(
                self._event(connection, EventKind.SEND_FAILED, "Resposta pelo WhatsApp", f"Não foi entregue: {reason}")
            )
            await uow.commit()

    async def _authentic(self, key: str, url: str, params: Mapping[str, str], received: str) -> WhatsappConnection:
        async with self._uow() as uow:
            connection = await uow.whatsapp.by_webhook_key(key)
        if connection is None or not connection.receiving:
            raise NotFound("Endereço desconhecido.", code="webhook_not_found")
        if not valid_signature(connection.auth_token, url, params, received):
            logger.warning("pedido no webhook do Twilio sem assinatura válida (empresa %s)", connection.company_id)
            async with self._uow() as uow:
                await uow.events.add(
                    self._event(connection, EventKind.INVALID_SIGNATURE, "Pedido sem assinatura válida do Twilio", None)
                )
                await uow.commit()
            raise Forbidden("Assinatura inválida.")
        return connection

    async def _attend(self, delivery: Delivery) -> ChannelEvent:
        started = time.perf_counter()
        connection, number = delivery.connection, delivery.number
        try:
            if delivery.media:
                return await self._media(delivery)
            if delivery.audio is not None:
                return await self._audio(delivery, delivery.audio)
            if delivery.text is None:
                await self._sender.send(connection, number, NOT_TEXT_REPLY)
                return self._event(connection, EventKind.RECEIVED, "Mensagem sem texto pelo WhatsApp", "Pedimos texto")
            try:
                inbound = await self._inbox.receive(
                    connection.company_id, WHATSAPP, number, delivery.name, delivery.text
                )
            except DomainError as error:  # mensagem longa demais, por exemplo: o cliente fica sabendo
                await self._sender.send(connection, number, error.message)
                return self._event(connection, EventKind.RECEIVED, "Mensagem pelo WhatsApp", "Não aceita")
            for reply in inbound.replies:
                await self._sender.send(connection, number, reply)
        except TwilioRejected:
            await self._mark_rejected(connection)
            return self._event(connection, EventKind.SEND_FAILED, "Resposta pelo WhatsApp", "Credenciais recusadas")
        except TwilioRefused as error:
            result = f"Não foi entregue: {refused_reason(error.code)}"
            return self._event(connection, EventKind.SEND_FAILED, "Resposta pelo WhatsApp", result)
        except TwilioUnavailable:
            logger.warning("falha ao responder no WhatsApp (empresa %s)", connection.company_id)
            return self._event(connection, EventKind.SEND_FAILED, "Resposta pelo WhatsApp", "Não foi entregue")
        except Exception:  # um erro numa conversa não pode derrubar as outras
            logger.exception("falha ao atender mensagem do WhatsApp (empresa %s)", connection.company_id)
            with contextlib.suppress(TwilioRejected, TwilioRefused, TwilioUnavailable):
                await self._sender.send(connection, number, FAILED_REPLY)
            return self._event(connection, EventKind.SEND_FAILED, "Mensagem pelo WhatsApp", "Erro ao atender")

        if not inbound.replies:
            return self._event(connection, EventKind.RECEIVED, "Mensagem pelo WhatsApp", "Entregue para a equipe")
        result = f"Respondida em {time.perf_counter() - started:.1f} s".replace(".", ",")
        if inbound.handed_off:
            result += " e passada para a equipe"
        return self._event(connection, EventKind.REPLIED, "Mensagem pelo WhatsApp", result)

    async def _media(self, delivery: Delivery) -> ChannelEvent:
        """Foto, vídeo ou documento (decisão 0017): nada é baixado. A legenda é atendida como texto."""
        connection, number = delivery.connection, delivery.number
        summary = media_summary(delivery.media, "WhatsApp")
        try:
            inbound = await self._inbox.receive_media(
                connection.company_id, WHATSAPP, number, delivery.name, delivery.media, delivery.text
            )
        except DomainError as error:  # legenda longa demais, por exemplo
            await self._sender.send(connection, number, error.message)
            return self._event(connection, EventKind.RECEIVED, summary, "Não aceita")
        for reply in inbound.replies:
            await self._sender.send(connection, number, reply)
        return self._event(connection, EventKind.RECEIVED, summary, media_result(delivery.text))

    async def _audio(self, delivery: Delivery, audio: ReceivedAudio) -> ChannelEvent:
        """Áudio (decisão 0018): baixado com as credenciais, transcrito, descartado e atendido como texto.
        Depois, sai da conta do Twilio com as outras mídias (`deliver`)."""
        connection, number = delivery.connection, delivery.number
        message_sid, media_sid = audio.ref

        async def download(max_bytes: int) -> bytes:
            try:
                return await self._sender.download_media(connection, message_sid, media_sid, max_bytes)
            except (TwilioRejected, TwilioRefused, TwilioUnavailable):
                raise DownloadFailed() from None

        async def send(text: str) -> None:
            await self._sender.send(connection, number, text)

        outcome = await self._audio_reception.receive(
            connection.company_id, WHATSAPP, number, delivery.name, audio, download, send
        )
        for reply in outcome.inbound.replies:
            await self._sender.send(connection, number, reply)
        kind = EventKind.REPLIED if outcome.result.startswith("Transcrito e respondido") else EventKind.RECEIVED
        return self._event(connection, kind, "Áudio pelo WhatsApp", outcome.result)

    async def _mark_rejected(self, connection: WhatsappConnection) -> None:
        async with self._uow() as uow:
            current = await uow.whatsapp.get(connection.company_id)
            if current is None or current.auth_token != connection.auth_token:
                return
            await uow.whatsapp.save(replace(current, status=ChannelStatus.ERROR, error_message=REJECTED_MESSAGE))
            await uow.commit()
        logger.warning("o Twilio recusou as credenciais (empresa %s)", connection.company_id)

    def _event(self, connection: WhatsappConnection, kind: EventKind, summary: str, result: str | None) -> ChannelEvent:
        return ChannelEvent(new_id("ev"), connection.company_id, WHATSAPP, kind, summary, result, self._clock.now())
