"""Áudio do cliente no Telegram e no WhatsApp (decisão 0018).

O áudio é baixado com a credencial do canal, transcrito pelo modelo da etapa Áudio (com o reserva) e
descartado. A transcrição é atendida como uma mensagem escrita: passa pelo `PiiRedactor` antes do agente
e fica marcada como áudio. Sem transcrição (falha, vazio, longo demais), o cliente recebe o pedido para
escrever e o agente não responde. Nada do áudio ou da transcrição vai para log, evento, uso ou telemetria.
"""

from __future__ import annotations

import asyncio
import logging
import struct
from dataclasses import replace
from decimal import Decimal

import httpx
import pytest

from assessoria.container import Container
from assessoria.modules.ai.domain.models import ProviderId, ProviderKey
from assessoria.modules.channels.adapters.outbound.telegram_api import HttpTelegramApi
from assessoria.modules.channels.adapters.outbound.twilio_api import HttpTwilioApi
from assessoria.modules.channels.application.audio import (
    AUDIO_RECEIVED_REPLY,
    MAX_AUDIO_BYTES,
    AudioReception,
    audio_format,
    ogg_seconds,
)
from assessoria.modules.channels.application.ports import (
    AudioProblem,
    DownloadFailed,
    Inbound,
    MediaTooLarge,
    ReceivedAudio,
    TelegramUnavailable,
    TelegramUpdate,
    TwilioRejected,
    TwilioUnavailable,
)
from assessoria.modules.channels.application.whatsapp import audio_of
from assessoria.modules.channels.domain.models import EventKind
from assessoria.modules.conversations.domain.models import (
    AUDIO_MARKERS,
    AUDIO_NOTICE_LABEL,
    AUDIO_REPLIES,
    Author,
    Channel,
    Media,
    MediaKind,
    Mode,
)
from assessoria.modules.conversations.domain.models import AudioProblem as Problem
from assessoria.shared.domain.llm import AudioClip, CallContext, ModelUnavailable, Stage, Transcript
from tests.fakes import (
    GOOD_TOKEN,
    TWILIO_SID,
    TWILIO_TOKEN,
    AiStore,
    ChannelsStore,
    ConversationStore,
    FakeProvider,
    FakeTelegram,
    FakeTwilio,
    FixedClock,
    MemoryStore,
    RecordingTelemetry,
    SpyAgent,
)

from .test_channel_media import CHAT, PHONE, actor, nowhere, thread, with_media
from .test_whatsapp import deliver, setup

CPF = "529.982.247-25"
VOICE = "AwACAgEAAxkBAAIBvoz"


def ogg(seconds: int, filler: int = 300) -> bytes:
    """Uma nota de voz Ogg Opus mínima: a primeira página com o OpusHead e a última com a posição."""
    first = b"OggS" + bytes(22) + b"OpusHead" + bytes(20)
    last = b"OggS" + b"\x00\x04" + struct.pack("<q", seconds * 48_000) + bytes(20)
    return first + b"v" * filler + last


def keys(ai_store: AiStore, clock: FixedClock, *providers: ProviderId) -> None:
    for provider in providers or (ProviderId.OPENAI, ProviderId.GEMINI):
        ai_store.keys[("c_aurora", provider)] = ProviderKey("c_aurora", provider, "sk-x", clock.now())


def voice(
    update_id: int, seconds: int | None = 8, mime: str = "audio/ogg", size: int | None = 12_000
) -> TelegramUpdate:
    return TelegramUpdate(update_id, CHAT, "Joana Lima", None, audio=ReceivedAudio(mime, size, seconds, (VOICE,)))


async def poll(container: Container, store: MemoryStore, telegram: FakeTelegram, *updates: TelegramUpdate) -> None:
    if "c_aurora" not in await container.telegram_poller.connected():
        await container.channels.connect_telegram(actor(store), GOOD_TOKEN)
    telegram.pending = list(updates)
    assert await container.telegram_poller.poll("c_aurora", 0) is True


# ---------- Telegram ----------


async def test_telegram_audio_transcrito_e_atendido_como_texto(
    container: Container,
    store: MemoryStore,
    telegram: FakeTelegram,
    chats: ConversationStore,
    channels_store: ChannelsStore,
    agent: SpyAgent,
    telemetry: RecordingTelemetry,
    ai_store: AiStore,
    llm: FakeProvider,
    clock: FixedClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    keys(ai_store, clock)
    telegram.files[VOICE] = ogg(8)
    with caplog.at_level(logging.DEBUG):
        await poll(container, store, telegram, voice(1))

    # Baixou uma vez, transcreveu com o principal (gpt-transcribe) e o agente recebeu o texto.
    assert telegram.downloads == [VOICE]
    assert [(model, clip.media_type, clip.seconds) for model, clip in llm.heard] == [("gpt-transcribe", "audio/ogg", 8)]
    assert [i.text for i in agent.inputs] == [llm.transcript]
    customer = [(m.text, m.media) for m in thread(chats, Channel.TELEGRAM, CHAT) if m.author is Author.CUSTOMER]
    assert customer == [(llm.transcript, Media(MediaKind.AUDIO, 12_000, 8))]
    sent = [text for _, text in telegram.sent]
    assert sent[0].startswith("Oi! Sou o ") and AUDIO_RECEIVED_REPLY not in sent and len(sent) == 2

    event = (await container.channels.events(actor(store)))[0]
    assert (event.kind, event.summary) == (EventKind.REPLIED, "Áudio pelo Telegram")
    assert event.result is not None and event.result.startswith("Transcrito e respondido em ")

    # Custo por minuto: 8 s do gpt-transcribe (US$ 0,0045 por minuto) na cotação do dia.
    (usage,) = [u for u in ai_store.usage if u.stage is Stage.AUDIO]
    assert (usage.model_id, usage.audio_seconds, usage.error) == ("gpt-transcribe", 8, None)
    assert usage.cost_brl == (Decimal("0.0045") * 8 / 60 * usage.usd_brl).quantize(Decimal("0.000001"))

    places = (caplog.text, repr(channels_store.events), repr(ai_store.usage), repr(telemetry.__dict__))
    for secret in (llm.transcript, "Trilha", VOICE):
        nowhere(secret, *places)


async def test_telegram_cpf_falado_chega_mascarado_ao_agente(
    container: Container,
    store: MemoryStore,
    telegram: FakeTelegram,
    chats: ConversationStore,
    channels_store: ChannelsStore,
    agent: SpyAgent,
    telemetry: RecordingTelemetry,
    ai_store: AiStore,
    llm: FakeProvider,
    clock: FixedClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    keys(ai_store, clock)
    telegram.files[VOICE] = ogg(6)
    llm.transcript = f"Meu CPF é {CPF} e quero trocar o tênis"
    with caplog.at_level(logging.DEBUG):
        await poll(container, store, telegram, voice(1, seconds=None))

    assert "[CPF_1]" in agent.inputs[0].text
    nowhere(CPF, agent.everything_received(), caplog.text, repr(channels_store.events))
    nowhere(CPF, repr(ai_store.usage), repr(telemetry.__dict__))
    # Sem duração do Telegram, ela vem do próprio arquivo Ogg.
    (message,) = [m for m in thread(chats, Channel.TELEGRAM, CHAT) if m.author is Author.CUSTOMER]
    assert message.media == Media(MediaKind.AUDIO, 12_000, 6) and message.transcribed


async def test_telegram_audio_longo_demais_nem_e_baixado(
    container: Container,
    store: MemoryStore,
    telegram: FakeTelegram,
    chats: ConversationStore,
    agent: SpyAgent,
    ai_store: AiStore,
    llm: FakeProvider,
    clock: FixedClock,
) -> None:
    keys(ai_store, clock)
    await poll(container, store, telegram, voice(1, seconds=200), voice(2, seconds=None, size=MAX_AUDIO_BYTES + 1))

    assert telegram.downloads == [] and llm.heard == [] and agent.inputs == []
    messages = thread(chats, Channel.TELEGRAM, CHAT)
    customer = [(m.text, m.media) for m in messages if m.author is Author.CUSTOMER]
    assert customer == [
        (AUDIO_MARKERS[Problem.TOO_LONG], Media(MediaKind.AUDIO, 12_000, 200)),
        (AUDIO_MARKERS[Problem.TOO_LONG], Media(MediaKind.AUDIO, MAX_AUDIO_BYTES + 1)),
    ]
    assert [m.agent_label for m in messages if m.text == AUDIO_REPLIES[Problem.TOO_LONG]] == [AUDIO_NOTICE_LABEL] * 2
    assert [text for _, text in telegram.sent][1:] == [AUDIO_REPLIES[Problem.TOO_LONG]] * 2
    events = await container.channels.events(actor(store))
    assert [e.result for e in events[:2]] == ["Mais de 3 minutos: pedimos um mais curto"] * 2


async def test_telegram_falha_na_transcricao_pede_texto_e_o_agente_nao_responde(
    container: Container,
    store: MemoryStore,
    telegram: FakeTelegram,
    chats: ConversationStore,
    agent: SpyAgent,
    ai_store: AiStore,
    llm: FakeProvider,
    clock: FixedClock,
) -> None:
    keys(ai_store, clock)
    telegram.files[VOICE] = ogg(5)
    llm.failing = {"gpt-transcribe": "timeout", "gemini-3.5-flash-lite": "provider_error"}
    await poll(container, store, telegram, voice(1))
    # Tentou o principal e o reserva, e registrou as duas falhas (sem texto).
    assert [model for model, _ in llm.heard] == ["gpt-transcribe", "gemini-3.5-flash-lite"]
    assert [(u.model_id, u.error, u.is_fallback) for u in ai_store.usage if u.stage is Stage.AUDIO] == [
        ("gpt-transcribe", "timeout", False),
        ("gemini-3.5-flash-lite", "provider_error", True),
    ]

    llm.failing = {}
    llm.transcript = "   "  # sem fala
    await poll(container, store, telegram, voice(2))
    del telegram.files[VOICE]  # o arquivo sumiu do Telegram
    await poll(container, store, telegram, voice(3), voice(4, mime="audio/amr"))  # e um formato que não dá

    assert agent.inputs == []
    assert telegram.downloads == [VOICE] * 3  # o formato não aceito nem foi baixado
    customer = [m for m in thread(chats, Channel.TELEGRAM, CHAT) if m.author is Author.CUSTOMER]
    assert [m.text for m in customer] == [AUDIO_MARKERS[Problem.FAILED]] * 4
    assert not any(m.transcribed for m in customer) and all(m.is_marker for m in customer)
    assert [text for _, text in telegram.sent][1:] == [AUDIO_REPLIES[Problem.FAILED]] * 4
    events = await container.channels.events(actor(store))
    assert {e.result for e in events[:4]} == {"Não transcrito: pedimos texto"}


async def test_telegram_audio_reserva_quando_o_principal_falha(
    container: Container,
    store: MemoryStore,
    telegram: FakeTelegram,
    agent: SpyAgent,
    ai_store: AiStore,
    llm: FakeProvider,
    clock: FixedClock,
) -> None:
    keys(ai_store, clock)
    telegram.files[VOICE] = ogg(20)
    llm.failing = {"gpt-transcribe": "rate_limited"}
    await poll(container, store, telegram, voice(1, seconds=None))
    assert [i.text for i in agent.inputs] == [llm.transcript]
    gemini = next(u for u in ai_store.usage if u.model_id == "gemini-3.5-flash-lite")
    # Cobrado por token: 1.500 de áudio (US$ 0,50 por milhão), 20 de texto e 40 de saída.
    expected = (Decimal("0.50") * 1500 + Decimal("0.30") * 20 + Decimal("2.50") * 40) / 1_000_000
    assert gemini.cost_brl == (expected * gemini.usd_brl).quantize(Decimal("0.000001"))
    assert (gemini.audio_seconds, gemini.is_fallback) == (20, True)


async def test_telegram_audio_com_a_equipe_fica_na_conversa_sem_o_agente(
    container: Container,
    store: MemoryStore,
    telegram: FakeTelegram,
    chats: ConversationStore,
    agent: SpyAgent,
    ai_store: AiStore,
    llm: FakeProvider,
    clock: FixedClock,
) -> None:
    keys(ai_store, clock)
    telegram.message(1, CHAT, "Oi")
    await poll(container, store, telegram, *telegram.pending)
    conversation = next(
        c for c in chats.conversations.values() if c.id == thread(chats, Channel.TELEGRAM, CHAT)[0].conversation_id
    )
    chats.conversations[conversation.id] = replace(conversation, mode=Mode.HUMAN, assignee_id="u_carlos")
    telegram.files[VOICE] = ogg(4)
    sent_before = len(telegram.sent)
    await poll(container, store, telegram, voice(2))

    assert [i.text for i in agent.inputs] == ["Oi"]
    assert thread(chats, Channel.TELEGRAM, CHAT)[-1].text == llm.transcript
    assert len(telegram.sent) == sent_before  # quem responde é a pessoa
    assert (await container.channels.events(actor(store)))[0].result == "Transcrito e entregue para a equipe"


def test_telegram_le_a_voz_e_o_arquivo_de_audio() -> None:
    from assessoria.modules.channels.adapters.outbound.telegram_api import _update

    def message(**fields: object) -> dict[str, object]:
        chat = {"id": 1, "type": "private"}
        return {"update_id": 9, "message": {"chat": chat, "from": {"first_name": "Ana"}, **fields}}

    voice_note = _update(message(voice={"file_id": "v1", "duration": 7, "mime_type": "audio/ogg", "file_size": 900}))
    music = _update(message(audio={"file_id": "a1", "file_name": "RG_falado.mp3", "title": "Joana"}))
    assert voice_note.audio == ReceivedAudio("audio/ogg", 900, 7, ("v1",))
    assert music.audio == ReceivedAudio("audio/mpeg", None, None, ("a1",))
    assert "RG_falado" not in repr(music) and "Joana" not in repr(music.audio)
    assert _update(message(voice={"duration": 3})).audio is None  # sem file_id não dá para baixar


# ---------- WhatsApp ----------

MEDIA = f"ME{0:032x}"


def with_audio(sid: str, content_type: str) -> dict[str, str]:
    """Uma mensagem só com um áudio, no endereço de mídia dessa mensagem no Twilio."""
    params = with_media(sid, [content_type])
    params["MediaUrl0"] = f"https://api.twilio.com/2010-04-01/Accounts/{TWILIO_SID}/Messages/{sid}/Media/{MEDIA}"
    return params


async def test_whatsapp_audio_baixado_transcrito_e_apagado_do_twilio(
    container: Container,
    store: MemoryStore,
    twilio: FakeTwilio,
    chats: ConversationStore,
    channels_store: ChannelsStore,
    agent: SpyAgent,
    ai_store: AiStore,
    llm: FakeProvider,
    clock: FixedClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    keys(ai_store, clock)
    key = await setup(container, store)
    sid = "MM" + "b" * 32
    twilio.media_files[(sid, MEDIA)] = ogg(12)
    with caplog.at_level(logging.DEBUG):
        await deliver(container, key, with_audio(sid, "audio/ogg; codecs=opus"))

    assert twilio.downloads == [(sid, MEDIA)]
    assert twilio.deleted_media == [(sid, MEDIA)]
    assert [i.text for i in agent.inputs] == [llm.transcript]
    (message,) = [m for m in thread(chats, Channel.WHATSAPP, PHONE) if m.author is Author.CUSTOMER]
    # O Twilio não informa tamanho; a duração vem do arquivo.
    assert (message.text, message.media) == (llm.transcript, Media(MediaKind.AUDIO, None, 12))
    event = (await container.channels.events(actor(store)))[0]
    assert (event.kind, event.summary) == (EventKind.REPLIED, "Áudio pelo WhatsApp")
    nowhere(llm.transcript, caplog.text, repr(channels_store.events))
    nowhere(sid, caplog.text, repr(channels_store.events), repr(chats.messages))


async def test_whatsapp_audio_que_nao_baixa_ou_nao_cabe(
    container: Container,
    store: MemoryStore,
    twilio: FakeTwilio,
    chats: ConversationStore,
    agent: SpyAgent,
    ai_store: AiStore,
    llm: FakeProvider,
    clock: FixedClock,
) -> None:
    keys(ai_store, clock)
    key = await setup(container, store)
    sids = ["MM" + c * 32 for c in "cdef"]
    twilio.media_files[(sids[1], MEDIA)] = ogg(240)  # 4 minutos, lido do arquivo
    twilio.media_files[(sids[2], MEDIA)] = b"x" * (MAX_AUDIO_BYTES + 1)
    await deliver(container, key, with_audio(sids[0], "audio/ogg"))  # não está no Twilio
    await deliver(container, key, with_audio(sids[1], "audio/ogg"))
    await deliver(container, key, with_audio(sids[2], "audio/mpeg"))
    await deliver(container, key, with_audio(sids[3], "audio/amr"))  # formato que não dá

    assert agent.inputs == [] and llm.heard == []
    assert len(twilio.downloads) == 3
    assert len(twilio.deleted_media) == 4  # todos saem do Twilio, transcritos ou não
    customer = [m.text for m in thread(chats, Channel.WHATSAPP, PHONE) if m.author is Author.CUSTOMER]
    failed, too_long = AUDIO_MARKERS[Problem.FAILED], AUDIO_MARKERS[Problem.TOO_LONG]
    assert customer == [failed, too_long, too_long, failed]


def test_audio_no_webhook_do_twilio() -> None:
    sid = "MM" + "a" * 32  # o mesmo dos endereços de `with_media`
    assert audio_of(with_media(sid, ["image/jpeg", "audio/ogg"])) == ReceivedAudio(
        "audio/ogg", ref=(sid, f"ME{1:032x}")
    )
    assert audio_of(with_media(sid, ["image/jpeg"])) is None
    assert audio_of({"NumMedia": "1", "MediaContentType0": "audio/ogg", "MediaUrl0": "https://x.test/a"}) is None
    assert audio_of({"NumMedia": "nenhum"}) is None


# ---------- o serviço de áudio dos canais ----------


class _Inbox:
    def __init__(self) -> None:
        self.received: list[tuple[ReceivedAudio, str | None, AudioProblem | None]] = []

    async def receive(self, company_id: str, channel: str, handle: str, name: str, text: str) -> Inbound:
        raise AssertionError("não é texto")

    async def receive_media(self, *args: object) -> Inbound:
        raise AssertionError("não é foto")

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
        self.received.append((audio, transcript, problem))
        return Inbound(["resposta"] if transcript else [], handed_off=transcript == "quero falar com alguém")


class _Transcriber:
    def __init__(self, text: str = "oi", seconds: int | None = None, delay: float = 0.0) -> None:
        self.text, self.seconds, self.delay = text, seconds, delay
        self.fail = False
        self.contexts: list[CallContext] = []

    async def transcribe(self, ctx: CallContext, clip: AudioClip) -> Transcript:
        self.contexts.append(ctx)
        await asyncio.sleep(self.delay)
        if self.fail:
            raise ModelUnavailable("audio")
        return Transcript(self.text, self.seconds or clip.seconds)


async def _listen(
    transcriber: _Transcriber, audio: ReceivedAudio, data: bytes | Exception = b"mp3", ack_after: float = 1.0
) -> tuple[str, list[str], _Inbox]:
    inbox, sent = _Inbox(), []

    async def download(max_bytes: int) -> bytes:
        if isinstance(data, Exception):
            raise data
        return data

    async def send(text: str) -> None:
        sent.append(text)

    reception = AudioReception(transcriber, inbox, ack_after=ack_after)
    outcome = await reception.receive("c_aurora", "telegram", "1", "Ana", audio, download, send)
    return outcome.result, sent, inbox


async def test_aviso_de_espera_so_quando_a_transcricao_demora() -> None:
    mp3 = ReceivedAudio("audio/mpeg", 4000, 30, ("f",))
    result, sent, inbox = await _listen(_Transcriber(delay=0.05), mp3, ack_after=0.01)
    assert sent == [AUDIO_RECEIVED_REPLY] and result.startswith("Transcrito e respondido")
    # O `ref` (como baixar) não sai do serviço; o contexto da chamada é a etapa Áudio.
    assert inbox.received == [(replace(mp3, ref=()), "oi", None)]

    result, sent, _ = await _listen(_Transcriber(), mp3)
    assert sent == []

    # Se o próprio aviso falhar (canal fora), a transcrição continua.
    inbox = _Inbox()

    async def broken(text: str) -> None:
        raise TelegramUnavailable("rede")

    async def download(max_bytes: int) -> bytes:
        return b"mp3"

    slow = _Transcriber(delay=0.05)
    outcome = await AudioReception(slow, inbox, ack_after=0.01).receive(
        "c_aurora", "telegram", "1", "Ana", mp3, download, broken
    )
    assert outcome.inbound.replies == ["resposta"]
    assert slow.contexts == [CallContext("c_aurora", Stage.AUDIO)]


async def test_limites_e_falhas_do_servico_de_audio() -> None:
    mp3 = ReceivedAudio("audio/mpeg", 4000, None, ("f",))
    result, _, inbox = await _listen(_Transcriber(), mp3, MediaTooLarge())
    assert inbox.received[0][2] == "too_long" and result == "Mais de 3 minutos: pedimos um mais curto"
    _, _, inbox = await _listen(_Transcriber(), mp3, DownloadFailed())
    assert inbox.received[0][1:] == (None, "failed")
    # A duração que o provedor informou também conta para o limite.
    _, _, inbox = await _listen(_Transcriber(seconds=181), mp3)
    assert inbox.received[0][0].seconds == 181 and inbox.received[0][2] == "too_long"
    failing = _Transcriber()
    failing.fail = True
    _, _, inbox = await _listen(failing, mp3)
    assert inbox.received[0][2] == "failed"
    result, _, _ = await _listen(_Transcriber("quero falar com alguém"), mp3)
    assert result.endswith(" e passado para a equipe")


def test_formato_e_duracao_do_audio() -> None:
    assert [audio_format(t) for t in ("audio/ogg; codecs=opus", "AUDIO/MP3", "audio/x-m4a", "audio/amr", "")] == [
        "audio/ogg",
        "audio/mpeg",
        "audio/mp4",
        None,
        None,
    ]
    assert ogg_seconds(ogg(42)) == 42
    assert ogg_seconds(b"ID3 mp3, not ogg") is None
    assert ogg_seconds(b"OggS" + bytes(30)) is None  # Ogg sem OpusHead (Vorbis, por exemplo)
    assert ogg_seconds(ogg(0)) is None


# ---------- clientes HTTP ----------


async def test_telegram_baixa_o_audio_pelo_getfile_sem_vazar_o_token() -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path.endswith("/getFile"):
            file_id = request.read().decode()
            if "grande" in file_id:
                return httpx.Response(200, json={"ok": True, "result": {"file_path": "voice/g.oga", "file_size": 99}})
            if "sumiu" in file_id:
                return httpx.Response(200, json={"ok": True, "result": {}})
            if "erro" in file_id:
                return httpx.Response(200, json={"ok": True, "result": {"file_path": "voice/erro.oga"}})
            return httpx.Response(200, json={"ok": True, "result": {"file_path": "voice/file_1.oga"}})
        if "erro" in request.url.path:
            return httpx.Response(500)
        return httpx.Response(200, content=b"x" * 50)

    api = HttpTelegramApi("https://telegram.test", transport=httpx.MockTransport(handler))
    assert await api.download_file(GOOD_TOKEN, "voz", 60) == b"x" * 50
    assert paths[-1] == f"/file/bot{GOOD_TOKEN}/voice/file_1.oga"
    with pytest.raises(MediaTooLarge):
        await api.download_file(GOOD_TOKEN, "grande", 60)  # o getFile já diz o tamanho: nem baixa
    assert not paths[-1].startswith("/file/")
    with pytest.raises(MediaTooLarge):
        await api.download_file(GOOD_TOKEN, "voz", 10)  # sem tamanho no getFile: para no meio
    with pytest.raises(TelegramUnavailable) as missing:
        await api.download_file(GOOD_TOKEN, "sumiu", 60)
    assert GOOD_TOKEN not in str(missing.value)

    def failing(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/getFile"):
            return httpx.Response(200, json={"ok": True, "result": {"file_path": "voice/erro.oga"}})
        raise httpx.ConnectError("sem rede", request=request)

    for transport in (httpx.MockTransport(handler), httpx.MockTransport(failing)):
        api = HttpTelegramApi("https://telegram.test", transport=transport)
        with pytest.raises(TelegramUnavailable) as error:
            await api.download_file(GOOD_TOKEN, "erro", 60)
        assert GOOD_TOKEN not in str(error.value)


async def test_twilio_baixa_o_audio_com_as_credenciais_e_segue_o_redirecionamento() -> None:
    seen: list[tuple[str, bool]] = []
    msid, mesid = "MM" + "1" * 32, "ME" + "2" * 32

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, "authorization" in request.headers))
        if request.url.host == "api.twilio.test":
            if mesid not in request.url.path:
                return httpx.Response(404)
            return httpx.Response(307, headers={"location": "https://media.test/assinado/abc"})
        if request.url.path.endswith("grande"):
            return httpx.Response(200, headers={"content-length": "999"}, content=b"x" * 999)
        return httpx.Response(200, content=b"ogg")

    api = HttpTwilioApi("https://api.twilio.test/2010-04-01", transport=httpx.MockTransport(handler))
    assert await api.download_media(TWILIO_SID, TWILIO_TOKEN, msid, mesid, 100) == b"ogg"
    # A autenticação vai só para o Twilio, não para o endereço assinado do redirecionamento.
    assert seen == [("api.twilio.test", True), ("media.test", False)]
    with pytest.raises(TwilioRejected):
        await api.download_media(TWILIO_SID, TWILIO_TOKEN, msid, "ME" + "3" * 32, 100)

    def big(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-length": "999"}, content=b"x" * 999)

    def streamed(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 999)

    for transport in (httpx.MockTransport(big), httpx.MockTransport(streamed)):
        with pytest.raises(MediaTooLarge):
            await HttpTwilioApi(transport=transport).download_media(TWILIO_SID, TWILIO_TOKEN, msid, mesid, 100)

    def unavailable(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("sem rede", request=request)

    for transport in (httpx.MockTransport(unavailable), httpx.MockTransport(offline)):
        with pytest.raises(TwilioUnavailable) as error:
            await HttpTwilioApi(transport=transport).download_media(TWILIO_SID, TWILIO_TOKEN, msid, mesid, 100)
        assert TWILIO_TOKEN not in str(error.value)


async def test_contrato_da_mensagem_de_audio(
    container: Container,
    store: MemoryStore,
    client: httpx.AsyncClient,
    twilio: FakeTwilio,
    ai_store: AiStore,
    clock: FixedClock,
) -> None:
    keys(ai_store, clock)
    key = await setup(container, store)
    sids = ["MM" + c * 32 for c in "78"]
    twilio.media_files[(sids[0], MEDIA)] = ogg(42)
    await deliver(container, key, with_audio(sids[0], "audio/ogg"))
    await deliver(container, key, with_audio(sids[1], "audio/ogg"))  # não baixa: sem transcrição
    res = await client.post("/auth/login", json={"email": store.users["u_italo"].email, "password": "demoAdmin"})
    assert res.status_code == 200
    summaries = (await client.get("/conversations")).json()
    conversation_id = next(
        c["id"] for c in summaries if c["channel"] == "whatsapp" and c["contactName"] == "Joana Lima"
    )
    messages = (await client.get(f"/conversations/{conversation_id}")).json()["messages"]
    audios = [m["media"] for m in messages if m["media"] is not None]
    assert audios == [
        {"kind": "audio", "sizeBytes": None, "durationSeconds": 42, "transcribed": True},
        {"kind": "audio", "sizeBytes": None, "durationSeconds": None, "transcribed": False},
    ]
