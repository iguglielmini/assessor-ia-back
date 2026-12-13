"""Domínio das conversas: contato, conversa, mensagem e transbordo.

Classes simples, sem framework. O texto aqui é sempre o original, em claro: quem cifra e
decifra é o adaptador de persistência, na borda.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum


class Channel(StrEnum):
    TELEGRAM = "telegram"
    WHATSAPP = "whatsapp"
    INTERNAL = "internal"


class Mode(StrEnum):
    BOT = "bot"
    QUEUE = "queue"
    HUMAN = "human"
    CLOSED = "closed"


class Author(StrEnum):
    CUSTOMER = "customer"
    BOT = "bot"
    AGENT = "agent"
    SYSTEM = "system"


class HandoffOrigin(StrEnum):
    AUTO = "auto"
    MANUAL = "manual"


class HandoffReason(StrEnum):
    NO_ANSWER = "no_answer"
    CUSTOMER_REQUESTED = "customer_requested"
    COMPLAINT = "complaint"
    SYSTEM_ACTION = "system_action"
    NEGOTIATION = "negotiation"
    #: Regra de encaminhamento da Recepção (`handoffRules.alwaysHuman`). Só o atendimento automático usa.
    RULE = "rule"
    #: Tentativa de manipular o bot ou resposta barrada por vazar as instruções (decisão 0025). Só o
    #: atendimento automático usa.
    SECURITY = "security"
    OTHER = "other"


#: Os mesmos rótulos do front (`handoffReasonLabels`), usados nas mensagens de sistema.
HANDOFF_REASON_LABELS: dict[HandoffReason, str] = {
    HandoffReason.NO_ANSWER: "Bot não soube responder",
    HandoffReason.CUSTOMER_REQUESTED: "Cliente pediu uma pessoa",
    HandoffReason.COMPLAINT: "Reclamação ou insatisfação",
    HandoffReason.SYSTEM_ACTION: "Precisa de ação no sistema",
    HandoffReason.NEGOTIATION: "Negociação ou exceção",
    HandoffReason.RULE: "Regra de encaminhamento",
    HandoffReason.SECURITY: "Tentativa de manipulação",
    HandoffReason.OTHER: "Outro",
}

MAX_MESSAGE_LENGTH = 4000
MAX_NOTE_LENGTH = 280


@dataclass(frozen=True, slots=True)
class ChatSettings:
    company_id: str
    assistant_name: str
    privacy_policy_url: str | None
    widget_key: str
    widget_origins: tuple[str, ...]

    def privacy_notice(self) -> str:
        # Texto aprovado pelo time. A validação jurídica ainda está pendente (CLAUDE.md, regra 8).
        text = (
            f"Oi! Sou o {self.assistant_name}, o seu assessor IA. "
            "Suas mensagens ficam guardadas para a gente te atender."
        )
        if self.privacy_policy_url:
            text += f" Saiba mais em {self.privacy_policy_url}."
        return text

    def allows_origin(self, origin: str) -> bool:
        return origin.rstrip("/") in {o.rstrip("/") for o in self.widget_origins}


@dataclass(frozen=True, slots=True)
class Contact:
    """O cliente final num canal. `handle` é o telefone, o chat id ou o id do visitante do widget."""

    id: str
    company_id: str
    channel: Channel
    handle: str
    name: str
    created_at: datetime
    privacy_notice_sent_at: datetime | None = None

    @property
    def masked_handle(self) -> str:
        return mask_handle(self.channel, self.handle)


@dataclass(frozen=True, slots=True)
class WidgetSession:
    id: str
    company_id: str
    contact_id: str
    token_hash: str
    created_at: datetime
    expires_at: datetime

    def is_valid(self, now: datetime) -> bool:
        return now < self.expires_at


@dataclass(frozen=True, slots=True)
class Conversation:
    id: str
    company_id: str
    contact_id: str
    channel: Channel
    mode: Mode
    assignee_id: str | None
    created_at: datetime
    last_message_at: datetime

    def with_changes(self, **changes: object) -> Conversation:
        return replace(self, **changes)  # type: ignore[arg-type]


class MediaKind(StrEnum):
    """O que o cliente mandou de arquivo. Imagem, vídeo e documento não são baixados, lidos nem guardados
    (decisão 0017). Áudio é transcrito e descartado: fica a transcrição como texto (decisão 0018)."""

    IMAGE = "image"
    VIDEO = "video"
    DOCUMENT = "document"
    AUDIO = "audio"


class AudioProblem(StrEnum):
    """Por que um áudio não virou transcrição. Em nenhum caso o agente responde."""

    #: Os dois provedores falharam, ou a transcrição veio vazia (sem fala), ou o formato não é aceito.
    FAILED = "failed"
    #: Passou do limite de duração (ou de tamanho): nem foi baixado ou foi descartado sem transcrever.
    TOO_LONG = "too_long"


#: O texto fixo que fica no histórico no lugar do arquivo. O agente vê isso, nunca o arquivo.
MEDIA_MARKERS = {
    MediaKind.IMAGE: "[o cliente enviou uma imagem, que não é lida por segurança]",
    MediaKind.VIDEO: "[o cliente enviou um vídeo, que não é lido por segurança]",
    MediaKind.DOCUMENT: "[o cliente enviou um arquivo, que não é lido por segurança]",
}
#: O que o cliente recebe quando manda foto ou arquivo (com ou sem legenda).
MEDIA_REFUSED_REPLY = (
    "Por segurança, não recebemos fotos nem arquivos por aqui, e nunca envie documentos pessoais. "
    "Pode escrever ou mandar um áudio com a sua dúvida?"
)
MEDIA_NOTICE_LABEL = "Aviso de segurança"

#: Áudio que não virou transcrição: o marcador no histórico e o que o cliente recebe (decisão 0018).
AUDIO_MARKERS = {
    AudioProblem.FAILED: "[o cliente enviou um áudio, que não pôde ser transcrito]",
    AudioProblem.TOO_LONG: "[o cliente enviou um áudio com mais de 3 minutos, que não foi transcrito]",
}
AUDIO_REPLIES = {
    AudioProblem.FAILED: "Não consegui entender o seu áudio. Pode escrever a sua dúvida?",
    AudioProblem.TOO_LONG: "Esse áudio passou de 3 minutos. Pode mandar um áudio mais curto ou escrever a sua dúvida?",
}
AUDIO_NOTICE_LABEL = "Aviso sobre o áudio"


@dataclass(frozen=True, slots=True)
class Media:
    """Só o tipo, o tamanho (quando o canal informa) e, no áudio, a duração. Sem nome de arquivo, endereço
    nem conteúdo: o áudio é descartado depois de transcrito."""

    kind: MediaKind
    size_bytes: int | None = None
    duration_seconds: int | None = None


@dataclass(frozen=True, slots=True)
class Message:
    id: str
    conversation_id: str
    company_id: str
    author: Author
    text: str
    created_at: datetime
    author_user_id: str | None = None
    author_name: str | None = None
    #: Para mensagens do bot: quem respondeu (ex.: "Assistente provisório", "Aviso de privacidade").
    agent_label: str | None = None
    #: Mensagem que era um arquivo do cliente. Imagem, vídeo e documento: o texto é o marcador fixo
    #: (`MEDIA_MARKERS`). Áudio: o texto é a transcrição, ou um marcador de `AUDIO_MARKERS`.
    media: Media | None = None
    #: Resposta do bot: o atendimento (`agent_runs.id`) que a produziu, para o raio-x (decisão 0023).
    run_id: str | None = None

    @property
    def transcribed(self) -> bool:
        """Áudio cujo texto é a transcrição (vale como uma mensagem escrita)."""
        return self.media is not None and self.media.kind is MediaKind.AUDIO and self.text not in AUDIO_MARKERS.values()

    @property
    def is_marker(self) -> bool:
        """Arquivo do cliente cujo texto é um marcador fixo, não algo que ele escreveu ou falou."""
        return self.media is not None and not self.transcribed


@dataclass(frozen=True, slots=True)
class Handoff:
    id: str
    conversation_id: str
    company_id: str
    origin: HandoffOrigin
    reason: HandoffReason
    note: str | None
    requested_by_user_id: str | None
    requested_by_name: str | None
    assigned_to_user_id: str | None
    at: datetime
    #: Quando alguém da equipe assumiu a conversa depois deste transbordo (tempo até assumir, no Painel).
    taken_at: datetime | None = None


_DIGITS = re.compile(r"\D")


def mask_handle(channel: Channel, handle: str) -> str:
    """Identificador do cliente sempre mascarado na tela (minimização, LGPD)."""
    if channel is Channel.INTERNAL:
        return f"Visitante do site •••{handle[-4:]}"
    if handle.startswith("@"):
        return f"{handle[:3]}•••"
    digits = _DIGITS.sub("", handle)
    if len(digits) >= 12:
        return f"+{digits[:2]} {digits[2:4]} •••• {digits[-4:]}"
    if len(digits) >= 4:
        return f"•••• {digits[-4:]}"
    return "••••"
