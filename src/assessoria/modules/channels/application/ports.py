"""Portas do módulo de canais."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from types import TracebackType
from typing import Literal, Protocol, Self

from ..domain.models import ChannelEvent, TelegramConnection, WhatsappConnection

# ---------- mídia (decisão 0017) ----------

#: Imagem, vídeo ou qualquer outro arquivo. Áudio não entra aqui: é transcrito (decisão 0018).
MediaType = Literal["image", "video", "document"]
#: Por que um áudio não virou transcrição (o agente não responde): falhou ou passou do limite.
AudioProblem = Literal["failed", "too_long"]


@dataclass(frozen=True, slots=True)
class ReceivedMedia:
    """Um arquivo que o cliente mandou e que **não é baixado**: só o tipo e o tamanho, quando o canal
    informa. Nunca o nome do arquivo, o endereço nem o conteúdo."""

    kind: MediaType
    size_bytes: int | None = None


@dataclass(frozen=True, slots=True)
class ReceivedAudio:
    """Um áudio do cliente, ainda não baixado (decisão 0018). `ref` é o que o canal precisa para baixar:
    no Telegram, o `file_id`; no Twilio, os ids da mensagem e da mídia. Nunca vai para log nem banco."""

    media_type: str
    size_bytes: int | None = None
    seconds: int | None = None
    ref: tuple[str, ...] = ()


class MediaTooLarge(Exception):
    """O arquivo passou do tamanho máximo: o download parou (ou nem começou)."""


class DownloadFailed(Exception):
    """Não deu para baixar o áudio (rede, credencial, arquivo que sumiu). Sem detalhe: nada de URL."""


# ---------- Telegram ----------


@dataclass(frozen=True, slots=True)
class TelegramBot:
    username: str
    name: str


@dataclass(frozen=True, slots=True)
class TelegramUpdate:
    """Uma atualização do `getUpdates`. Sem `chat_id`, não é mensagem de cliente (ex.: bot adicionado)."""

    update_id: int
    chat_id: str | None = None
    name: str = ""
    #: None quando a mensagem não é texto (foto, áudio, figurinha).
    text: str | None = None
    #: Foto, vídeo ou documento (sem baixar). Vem com a legenda, se houver.
    media: tuple[ReceivedMedia, ...] = ()
    caption: str | None = None
    #: Mensagem de voz ou arquivo de áudio: é baixado, transcrito e descartado (decisão 0018).
    audio: ReceivedAudio | None = None


class TelegramRejected(Exception):
    """O Telegram recusou o token: inválido, revogado ou trocado no BotFather."""


class TelegramUnavailable(Exception):
    """Não deu para falar com o Telegram agora (rede, limite, instabilidade)."""


class TelegramApi(Protocol):
    """A API de bots do Telegram. As mensagens de erro nunca carregam o token."""

    async def get_me(self, token: str) -> TelegramBot: ...
    async def delete_webhook(self, token: str) -> None:
        """A leitura é por `getUpdates`, que não funciona com webhook registrado."""
        ...

    async def get_updates(self, token: str, offset: int, wait_seconds: int) -> list[TelegramUpdate]: ...
    async def send_message(self, token: str, chat_id: str, html: str) -> None: ...
    async def download_file(self, token: str, file_id: str, max_bytes: int) -> bytes:
        """Baixa um arquivo do cliente (só áudio, decisão 0018). `MediaTooLarge` acima de `max_bytes`."""
        ...


# ---------- Twilio (WhatsApp) ----------


class TwilioRejected(Exception):
    """O Twilio recusou as credenciais (Account SID ou Auth Token errados ou trocados)."""


class TwilioUnavailable(Exception):
    """Não deu para falar com o Twilio agora (rede, limite, instabilidade)."""


class TwilioRefused(Exception):
    """O Twilio recusou esta mensagem. `code` é o código de erro dele (ex.: 63016, fora das 24 horas)."""

    def __init__(self, code: int | None) -> None:
        super().__init__(f"twilio {code}")
        self.code = code


class TwilioApi(Protocol):
    """A API REST do Twilio. As mensagens de erro nunca carregam credenciais, número nem texto."""

    async def check_account(self, account_sid: str, auth_token: str) -> None: ...
    async def send_whatsapp(
        self, account_sid: str, auth_token: str, to: str, body: str, status_callback: str | None
    ) -> None:
        """`to` em E.164 ("+5583..."); o envio sai do número do Sandbox."""
        ...

    async def delete_media(self, account_sid: str, auth_token: str, message_sid: str, media_sid: str) -> None:
        """Apaga da conta do Twilio a mídia de uma mensagem recebida (decisão 0017). Já apagada não é erro."""
        ...

    async def download_media(
        self, account_sid: str, auth_token: str, message_sid: str, media_sid: str, max_bytes: int
    ) -> bytes:
        """Baixa a mídia de uma mensagem recebida, com as credenciais (só áudio, decisão 0018).
        `MediaTooLarge` acima de `max_bytes`."""
        ...


# ---------- conversas ----------


@dataclass(frozen=True, slots=True)
class Inbound:
    """O resultado de uma mensagem do cliente no atendimento."""

    #: O que mandar de volta ao cliente, na ordem (aviso de privacidade, resposta do agente).
    replies: list[str] = field(default_factory=list)
    #: A conversa foi para a fila da equipe nesta mensagem.
    handed_off: bool = False


class CustomerInbox(Protocol):
    """A conversa com o cliente, no módulo de conversas: a mesma regra do chat do site."""

    async def receive(self, company_id: str, channel: str, handle: str, name: str, text: str) -> Inbound: ...
    async def receive_media(
        self,
        company_id: str,
        channel: str,
        handle: str,
        name: str,
        media: Sequence[ReceivedMedia],
        caption: str | None,
    ) -> Inbound:
        """Foto, vídeo ou arquivo: vira marcador no histórico, a legenda é atendida e vai o aviso de segurança."""
        ...

    async def receive_audio(
        self,
        company_id: str,
        channel: str,
        handle: str,
        name: str,
        audio: ReceivedAudio,
        transcript: str | None,
        problem: AudioProblem | None,
    ) -> Inbound:
        """Áudio já transcrito e descartado. Com transcrição, ela é atendida como texto; sem, fica um
        marcador e o cliente recebe o pedido para escrever (o agente não responde)."""
        ...


# ---------- persistência ----------


class TelegramRepository(Protocol):
    async def get(self, company_id: str) -> TelegramConnection | None: ...
    async def connected(self) -> Sequence[str]:
        """As empresas com o Telegram recebendo mensagens."""
        ...

    async def save(self, connection: TelegramConnection) -> None: ...
    async def delete(self, company_id: str) -> None: ...


class WhatsappRepository(Protocol):
    async def get(self, company_id: str) -> WhatsappConnection | None: ...
    async def by_webhook_key(self, key: str) -> WhatsappConnection | None: ...
    async def save(self, connection: WhatsappConnection) -> None: ...
    async def delete(self, company_id: str) -> None: ...


class InboundIdRepository(Protocol):
    """Ids das mensagens já recebidas pelo webhook, para ignorar os reenvios do provedor."""

    async def remember(self, key: str, company_id: str, at: datetime) -> bool:
        """Guarda o id. Devolve False se ele já tinha chegado antes."""
        ...

    async def forget_before(self, at: datetime) -> None: ...


class EventRepository(Protocol):
    async def add(self, event: ChannelEvent) -> None: ...
    async def recent(self, company_id: str, limit: int) -> Sequence[ChannelEvent]:
        """Do mais recente para o mais antigo."""
        ...


class ChannelsUnitOfWork(Protocol):
    @property
    def telegram(self) -> TelegramRepository: ...
    @property
    def whatsapp(self) -> WhatsappRepository: ...
    @property
    def inbound_ids(self) -> InboundIdRepository: ...
    @property
    def events(self) -> EventRepository: ...

    async def __aenter__(self) -> Self: ...
    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None: ...
    async def commit(self) -> None: ...


class ChannelsUnitOfWorkFactory(Protocol):
    def __call__(self) -> ChannelsUnitOfWork: ...
