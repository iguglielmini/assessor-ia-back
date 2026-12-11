"""O que os módulos precisam para conversar com um modelo de linguagem, sem saber qual.

`agents` (e depois `knowledge`) pedem uma geração dizendo a etapa; o módulo `ai` escolhe o
modelo da etapa, troca para o reserva quando o principal falha e registra o uso em `llm_usage`.
Tudo o que entra aqui já passou pelo `PiiRedactor` (CLAUDE.md, LGPD, regra 2).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal, Protocol


class Stage(StrEnum):
    """Etapas do atendimento que usam modelo (iguais às da tela de IA)."""

    ROUTER = "router"
    SPECIALISTS = "specialists"
    EMBEDDINGS = "embeddings"
    OCR = "ocr"
    #: Transcrição dos áudios do cliente (decisão 0018).
    AUDIO = "audio"


class Effort(StrEnum):
    """Quanto o modelo deve pensar. Classificar a intenção pede pouco; responder, um pouco mais."""

    LOW = "low"
    MEDIUM = "medium"


@dataclass(frozen=True, slots=True)
class LlmImage:
    """Imagem enviada junto com a mensagem (leitura de texto de foto ou de PDF escaneado)."""

    data: bytes
    media_type: str


@dataclass(frozen=True, slots=True)
class LlmMessage:
    role: Literal["user", "assistant"]
    text: str
    images: tuple[LlmImage, ...] = ()


@dataclass(frozen=True, slots=True)
class LlmRequest:
    system: str
    messages: tuple[LlmMessage, ...]
    #: JSON Schema da resposta. Com ele, o provedor devolve um objeto validado em `LlmResult.data`.
    schema: dict[str, Any] | None = None
    max_tokens: int = 1024
    effort: Effort = Effort.LOW
    #: Cache do começo do pedido (memória da conversa, regra 5). Quantos caracteres do `system` não
    #: mudam entre mensagens (regras e instruções; o estado vem depois) e quantas mensagens do começo
    #: são o histórico. Zero nos dois: sem cache. O provedor que tem cache explícito (Anthropic) marca
    #: esses dois pontos; os outros ignoram (o Gemini e a OpenAI fazem cache sozinhos, pelo prefixo).
    cache_system: int = 0
    cache_messages: int = 0
    #: Agrupa no provedor os pedidos que começam igual (OpenAI: `prompt_cache_key`). Quem preenche é o
    #: gateway, com um hash de empresa, etapa e assistente: nunca dado pessoal nem texto da conversa.
    cache_key: str = ""
    #: Qual molde de prompt montou o pedido, como `nome@versão` (`shared.domain.prompts`). Vai para o
    #: `llm_usage` e a telemetria, nunca para o modelo.
    prompt: str = ""


@dataclass(frozen=True, slots=True)
class LlmResult:
    text: str
    #: Tudo o que entrou, lido do cache ou não.
    input_tokens: int
    output_tokens: int
    data: dict[str, Any] | None = None
    #: Região onde o provedor rodou, quando ele informa (transferência internacional, regra 9).
    region: str | None = None
    #: Parte de `input_tokens` lida do cache do provedor (mais barata) e gravada nele (pode custar mais).
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass(frozen=True, slots=True)
class CallContext:
    """Quem pediu a chamada. Vai para o `llm_usage`, nunca para o modelo."""

    company_id: str
    stage: Stage
    conversation_id: str | None = None
    run_id: str | None = None
    agent_id: str | None = None
    #: Molde de prompt da chamada (`nome@versão`). O gateway copia de `LlmRequest.prompt`.
    prompt: str = ""


@dataclass(frozen=True, slots=True)
class Embeddings:
    """Um vetor por texto, na mesma ordem, e o modelo que gerou (só se comparam vetores do mesmo modelo)."""

    vectors: tuple[tuple[float, ...], ...]
    model_id: str


@dataclass(frozen=True, slots=True)
class AudioClip:
    """Um áudio do cliente, só em memória: é transcrito e descartado (decisão 0018). Nunca vai para log."""

    data: bytes
    #: Tipo do arquivo, já normalizado (`audio/ogg`, `audio/mpeg`...).
    media_type: str
    #: Duração, quando o canal informa ou dá para ler do arquivo.
    seconds: int | None = None


@dataclass(frozen=True, slots=True)
class Transcript:
    """O texto falado no áudio, **ainda sem redigir**: quem recebe passa pelo `PiiRedactor` antes de
    qualquer modelo, como uma mensagem escrita."""

    text: str
    #: Duração que o provedor informou (ou a do áudio), em segundos.
    seconds: int | None = None


class ModelUnavailable(Exception):
    """Nenhum modelo da etapa respondeu (sem chave, provedor fora do ar, tempo esgotado)."""


class MediaTranscriber(Protocol):
    """Transcreve o áudio do cliente pelo modelo da etapa Áudio, com o reserva se o principal falhar.

    Levanta `ModelUnavailable` quando nenhum dos dois respondeu. O texto não é registrado em lugar
    nenhum (nem `llm_usage`, nem telemetria): só a duração e o custo.
    """

    async def transcribe(self, ctx: CallContext, clip: AudioClip) -> Transcript: ...


class LanguageModel(Protocol):
    async def generate(self, ctx: CallContext, request: LlmRequest) -> LlmResult: ...
    async def embed(self, ctx: CallContext, texts: Sequence[str]) -> Embeddings: ...
