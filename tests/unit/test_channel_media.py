"""Foto, vídeo e arquivo do cliente no Telegram e no WhatsApp (decisão 0017).

Nada é baixado: fica só o tipo e o tamanho. A mensagem vira um marcador fixo no histórico, a legenda
é atendida como texto e o cliente recebe o aviso de segurança. No WhatsApp, a mídia é apagada da conta
do Twilio. O nome do arquivo, o endereço da mídia e o conteúdo não aparecem em lugar nenhum.
"""

from __future__ import annotations

import logging

import httpx
import pytest

from assessoria.container import Container
from assessoria.modules.channels.adapters.outbound.telegram_api import HttpTelegramApi
from assessoria.modules.channels.adapters.outbound.twilio_api import HttpTwilioApi
from assessoria.modules.channels.application.media import NOT_READ, media_summary
from assessoria.modules.channels.application.ports import (
    ReceivedMedia,
    TwilioRejected,
    TwilioUnavailable,
)
from assessoria.modules.channels.application.telegram import NOT_TEXT_REPLY
from assessoria.modules.channels.application.whatsapp import MEDIA_NOT_DELETED, media_of, media_type
from assessoria.modules.channels.domain.models import EventKind
from assessoria.modules.conversations.domain.models import (
    MEDIA_MARKERS,
    MEDIA_NOTICE_LABEL,
    MEDIA_REFUSED_REPLY,
    Author,
    Channel,
    Media,
    MediaKind,
    Message,
    Mode,
)
from assessoria.modules.identity.domain.models import Actor
from tests.fakes import (
    GOOD_TOKEN,
    TWILIO_SID,
    TWILIO_TOKEN,
    AiStore,
    ChannelsStore,
    ConversationStore,
    FakeTelegram,
    FakeTwilio,
    MemoryStore,
    RecordingTelemetry,
    SpyAgent,
)

from .test_whatsapp import deliver, message, setup

CHAT = "777001"
PHONE = "+558391177678"
#: Um nome de arquivo com dado pessoal: não pode aparecer em lugar nenhum.
FILE = "RG_Joana_Lima_529.982.247-25.pdf"
CAPTION = "Quanto custa o tênis Trilha Pro?"
MESSAGE_SID = "MM" + "a" * 32


def actor(store: MemoryStore) -> Actor:
    user = store.users["u_italo"]
    return Actor.of(user, store.companies[user.company_id])


def thread(chats: ConversationStore, channel: Channel, handle: str) -> list[Message]:
    conversation = next(
        c
        for c in chats.conversations.values()
        if c.channel is channel and chats.contacts[c.contact_id].handle == handle
    )
    return sorted(
        (m for m in chats.messages.values() if m.conversation_id == conversation.id), key=lambda m: m.created_at
    )


def nowhere(text: str, *places: str) -> None:
    for place in places:
        assert text not in place


# ---------- Telegram ----------

#: O que o Telegram entrega no getUpdates (formato real), com nome de arquivo e file_id.
TELEGRAM_UPDATES = [
    {
        "update_id": 1,
        "photo": [{"file_id": "AgAC-pequena", "file_size": 1200}, {"file_id": "AgAC-grande", "file_size": 54321}],
    },
    {"update_id": 2, "photo": [{"file_id": "AgAC-outra"}], "caption": CAPTION},
    {
        "update_id": 3,
        "document": {"file_id": "BQAC-doc", "file_name": FILE, "mime_type": "application/pdf", "file_size": 88000},
    },
    {"update_id": 4, "video": {"file_id": "BAAC-video", "file_name": "entrega.mp4", "file_size": 2_000_000}},
    {"update_id": 5, "animation": {"file_id": "CgAC"}, "document": {"file_id": "CgAC", "file_name": "gif.mp4"}},
    {"update_id": 6, "document": {"file_id": "BQAC-png", "file_name": "foto_cnh.png", "mime_type": "image/png"}},
    {"update_id": 7, "voice": {"file_id": "AwAC-voz", "duration": 4}},
]


def _raw(update: dict[str, object]) -> dict[str, object]:
    update_id = update.pop("update_id")
    return {
        "update_id": update_id,
        "message": {"chat": {"id": int(CHAT), "type": "private"}, "from": {"first_name": "Joana"}, **update},
    }


async def test_telegram_le_so_o_tipo_e_o_tamanho_sem_baixar() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path.rsplit("/", 1)[-1])
        result = [_raw(dict(u)) for u in TELEGRAM_UPDATES]
        return httpx.Response(200, json={"ok": True, "result": result})

    api = HttpTelegramApi("https://telegram.test", transport=httpx.MockTransport(handler))
    updates = await api.get_updates(GOOD_TOKEN, 0, 0)
    # Só a leitura das mensagens: nenhum getFile, nenhum download.
    assert calls == ["getUpdates"]
    assert [(u.media, u.caption, u.text) for u in updates] == [
        ((ReceivedMedia("image", 54321),), None, None),
        ((ReceivedMedia("image"),), CAPTION, None),
        ((ReceivedMedia("document", 88000),), None, None),
        ((ReceivedMedia("video", 2_000_000),), None, None),
        ((ReceivedMedia("video"),), None, None),
        ((ReceivedMedia("image"),), None, None),  # foto mandada como arquivo
        ((), None, None),  # áudio: fica para a transcrição
    ]
    dump = repr(updates)
    nowhere(FILE, dump)
    nowhere("AgAC", dump)
    nowhere("foto_cnh", dump)


async def test_telegram_foto_documento_e_video_viram_marcador_e_aviso(
    container: Container,
    store: MemoryStore,
    telegram: FakeTelegram,
    chats: ConversationStore,
    channels_store: ChannelsStore,
    agent: SpyAgent,
    telemetry: RecordingTelemetry,
    ai_store: AiStore,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "result": [_raw(dict(u)) for u in TELEGRAM_UPDATES]})

    raw = HttpTelegramApi("https://telegram.test", transport=httpx.MockTransport(handler))
    telegram.pending = await raw.get_updates(GOOD_TOKEN, 0, 0)
    await container.channels.connect_telegram(actor(store), GOOD_TOKEN)
    with caplog.at_level(logging.DEBUG):
        assert await container.telegram_poller.poll("c_aurora", 0) is True

    sent = [text for _, text in telegram.sent]
    # 1: aviso de privacidade (primeiro contato) e o de segurança, sem chamar o agente.
    assert sent[0].startswith("Oi! Sou o ") and sent[1] == MEDIA_REFUSED_REPLY
    # 2: a legenda é respondida pelo agente, e o aviso vai junto.
    assert sent[3] == MEDIA_REFUSED_REPLY and sent[2] not in (MEDIA_REFUSED_REPLY, NOT_TEXT_REPLY)
    # 3 a 6: só o aviso. 7 (áudio): por enquanto, pedimos texto.
    assert sent[4:] == [MEDIA_REFUSED_REPLY] * 4 + [NOT_TEXT_REPLY]

    messages = thread(chats, Channel.TELEGRAM, CHAT)
    customer = [(m.text, m.media) for m in messages if m.author is Author.CUSTOMER]
    assert customer == [
        (MEDIA_MARKERS[MediaKind.IMAGE], Media(MediaKind.IMAGE, 54321)),
        (MEDIA_MARKERS[MediaKind.IMAGE], Media(MediaKind.IMAGE)),
        (CAPTION, None),
        (MEDIA_MARKERS[MediaKind.DOCUMENT], Media(MediaKind.DOCUMENT, 88000)),
        (MEDIA_MARKERS[MediaKind.VIDEO], Media(MediaKind.VIDEO, 2_000_000)),
        (MEDIA_MARKERS[MediaKind.VIDEO], Media(MediaKind.VIDEO)),
        (MEDIA_MARKERS[MediaKind.IMAGE], Media(MediaKind.IMAGE)),
    ]
    notices = [m for m in messages if m.text == MEDIA_REFUSED_REPLY]
    assert len(notices) == 6 and all(m.agent_label == MEDIA_NOTICE_LABEL for m in notices)

    # O agente só rodou para a legenda e viu o marcador no histórico, nunca o arquivo.
    assert [i.text for i in agent.inputs] == [CAPTION]
    assert MEDIA_MARKERS[MediaKind.IMAGE] in [m.text for m in agent.inputs[0].history]

    events = await container.channels.events(actor(store))
    assert [(e.summary, e.result) for e in reversed(events[:7])] == [
        ("Imagem pelo Telegram", NOT_READ),
        ("Imagem pelo Telegram", "Legenda recebida; arquivo não lido, por segurança"),
        ("Arquivo pelo Telegram", NOT_READ),
        ("Vídeo pelo Telegram", NOT_READ),
        ("Vídeo pelo Telegram", NOT_READ),
        ("Imagem pelo Telegram", NOT_READ),
        ("Mensagem sem texto pelo Telegram", "Pedimos texto"),
    ]

    places = (
        repr(chats.messages),
        repr(chats.contacts),
        repr(channels_store.events),
        caplog.text,
        agent.everything_received(),
        repr(telemetry.__dict__),
        repr(ai_store.__dict__),
        "".join(sent),
    )
    for secret in (FILE, "foto_cnh", "entrega.mp4", "AgAC", "BQAC"):
        nowhere(secret, *places)


async def test_legenda_longa_demais_e_conversa_com_a_equipe(
    container: Container, store: MemoryStore, telegram: FakeTelegram, chats: ConversationStore, agent: SpyAgent
) -> None:
    await container.channels.connect_telegram(actor(store), GOOD_TOKEN)
    from assessoria.modules.channels.application.ports import TelegramUpdate

    telegram.pending = [TelegramUpdate(1, CHAT, "Joana", None, (ReceivedMedia("image"),), "x" * 5000)]
    await container.telegram_poller.poll("c_aurora", 0)
    assert "caracteres" in telegram.sent[-1][1]
    events = await container.channels.events(actor(store))
    assert (events[0].summary, events[0].result) == ("Imagem pelo Telegram", "Não aceita")

    # Com a equipe: a legenda fica para a pessoa responder, mas o aviso de segurança vai do mesmo jeito.
    telegram.message(2, CHAT, "Quero falar com uma pessoa")
    await container.telegram_poller.poll("c_aurora", 0)
    conversation = next(c for c in chats.conversations.values() if chats.contacts[c.contact_id].handle == CHAT)
    assert chats.conversations[conversation.id].mode is Mode.QUEUE
    asked = len(agent.inputs)
    telegram.pending = [TelegramUpdate(3, CHAT, "Joana", None, (ReceivedMedia("document", 10),), "Segue o comprovante")]
    await container.telegram_poller.poll("c_aurora", 0)
    assert len(agent.inputs) == asked
    assert telegram.sent[-1][1] == MEDIA_REFUSED_REPLY
    assert thread(chats, Channel.TELEGRAM, CHAT)[-2].text == "Segue o comprovante"


def test_resumo_do_evento() -> None:
    assert media_summary([ReceivedMedia("document")], "WhatsApp") == "Arquivo pelo WhatsApp"
    assert media_summary([ReceivedMedia("image"), ReceivedMedia("video")], "WhatsApp") == "2 arquivos pelo WhatsApp"


# ---------- WhatsApp ----------


def media_url(n: int) -> str:
    return f"https://api.twilio.com/2010-04-01/Accounts/{TWILIO_SID}/Messages/{MESSAGE_SID}/Media/ME{n:032x}"


def with_media(sid: str, types: list[str], body: str = "") -> dict[str, str]:
    params = message(sid, body or "x")
    params["Body"] = body
    params["MessageSid"] = sid
    params["NumMedia"] = str(len(types))
    for i, content_type in enumerate(types):
        params[f"MediaContentType{i}"] = content_type
        params[f"MediaUrl{i}"] = media_url(i)
    return params


def test_tipo_da_midia_no_twilio() -> None:
    assert [media_type(t) for t in ("image/jpeg", "VIDEO/mp4", "application/pdf", "text/vcard", "audio/ogg")] == [
        "image",
        "video",
        "document",
        "document",
        None,
    ]
    media, stored = media_of(with_media(MESSAGE_SID, ["image/jpeg", "audio/ogg"]))
    assert media == (ReceivedMedia("image"),)
    assert stored == ((MESSAGE_SID, f"ME{0:032x}"), (MESSAGE_SID, f"ME{1:032x}"))
    # Endereço que não é do Twilio (ou malformado) não vira pedido para apagar; quantidade inválida, nada.
    assert media_of({"NumMedia": "1", "MediaContentType0": "image/png", "MediaUrl0": "https://x.test/a"}) == (
        (ReceivedMedia("image"),),
        (),
    )
    assert media_of({"NumMedia": "muitos"}) == ((), ())


async def test_whatsapp_foto_documento_e_video_sem_baixar_e_apagados_no_twilio(
    container: Container,
    store: MemoryStore,
    twilio: FakeTwilio,
    chats: ConversationStore,
    channels_store: ChannelsStore,
    agent: SpyAgent,
    telemetry: RecordingTelemetry,
    ai_store: AiStore,
    caplog: pytest.LogCaptureFixture,
) -> None:
    key = await setup(container, store)
    sids = ["MM" + c * 32 for c in "1234"]
    with caplog.at_level(logging.DEBUG):
        await deliver(container, key, with_media(sids[0], ["image/jpeg"]))
        await deliver(container, key, with_media(sids[1], ["image/png"], CAPTION))
        # Se o Twilio mandar o nome do arquivo no Body, ele não vira legenda.
        await deliver(container, key, with_media(sids[2], ["application/pdf"], FILE))
        await deliver(container, key, with_media(sids[3], ["video/mp4", "audio/ogg"]))

    sent = [body for _, body, _ in twilio.sent]
    assert sent[0].startswith("Oi! Sou o ") and sent[1] == MEDIA_REFUSED_REPLY
    assert sent[2] != MEDIA_REFUSED_REPLY and sent[3] == MEDIA_REFUSED_REPLY
    assert sent[4:] == [MEDIA_REFUSED_REPLY] * 2

    customer = [(m.text, m.media) for m in thread(chats, Channel.WHATSAPP, PHONE) if m.author is Author.CUSTOMER]
    assert customer == [
        (MEDIA_MARKERS[MediaKind.IMAGE], Media(MediaKind.IMAGE)),
        (MEDIA_MARKERS[MediaKind.IMAGE], Media(MediaKind.IMAGE)),
        (CAPTION, None),
        (MEDIA_MARKERS[MediaKind.DOCUMENT], Media(MediaKind.DOCUMENT)),
        (MEDIA_MARKERS[MediaKind.VIDEO], Media(MediaKind.VIDEO)),
    ]
    assert [i.text for i in agent.inputs] == [CAPTION]

    # Depois de registrar, todas as mídias saem da conta do Twilio (o áudio também). Nada foi baixado:
    # o Twilio falso nem tem como.
    assert len(twilio.deleted_media) == 5
    assert {m for m, _ in twilio.deleted_media} == {MESSAGE_SID}

    events = await container.channels.events(actor(store))
    assert [e.summary for e in reversed(events[:4])] == [
        "Imagem pelo WhatsApp",
        "Imagem pelo WhatsApp",
        "Arquivo pelo WhatsApp",
        "Vídeo pelo WhatsApp",
    ]
    places = (
        repr(chats.messages),
        repr(channels_store.events),
        caplog.text,
        agent.everything_received(),
        repr(telemetry.__dict__),
        repr(ai_store.__dict__),
        "".join(sent),
    )
    for secret in (FILE, "api.twilio.com", f"ME{0:032x}"):
        nowhere(secret, *places)


async def test_whatsapp_falha_ao_apagar_vira_evento_sem_quebrar(
    container: Container, store: MemoryStore, twilio: FakeTwilio, caplog: pytest.LogCaptureFixture
) -> None:
    key = await setup(container, store)
    twilio.fail_delete = TwilioUnavailable("rede")
    with caplog.at_level(logging.WARNING):
        await deliver(container, key, with_media("MM" + "5" * 32, ["image/jpeg"]))
    # O cliente recebeu o aviso; a falha ficou registrada para a equipe apagar à mão.
    assert twilio.sent[-1][1] == MEDIA_REFUSED_REPLY
    events = await container.channels.events(actor(store))
    assert (events[0].kind, events[0].summary, events[0].result) == (
        EventKind.MEDIA_NOT_DELETED,
        "Mídia no Twilio",
        MEDIA_NOT_DELETED,
    )
    assert events[1].summary == "Imagem pelo WhatsApp"
    assert (
        "mídia não apagada" in caplog.text
        and "api.twilio.com" not in caplog.text
        and "ME" + "0" * 32 not in caplog.text
    )

    # Áudio (por enquanto pedimos texto) também é apagado.
    twilio.fail_delete = None
    await deliver(container, key, message("SM9", None) | {"MediaUrl0": media_url(7)})
    assert twilio.deleted_media == [(MESSAGE_SID, f"ME{7:032x}")]


async def test_cliente_http_apaga_a_midia_sem_baixar() -> None:
    seen: list[tuple[str, str]] = []
    status = {"code": 204}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        return httpx.Response(status["code"])

    api = HttpTwilioApi("https://twilio.test/2010-04-01", transport=httpx.MockTransport(handler))
    await api.delete_media(TWILIO_SID, TWILIO_TOKEN, MESSAGE_SID, "ME" + "b" * 32)
    assert seen == [("DELETE", f"/2010-04-01/Accounts/{TWILIO_SID}/Messages/{MESSAGE_SID}/Media/ME{'b' * 32}.json")]
    status["code"] = 404  # já apagada: é o que se queria
    await api.delete_media(TWILIO_SID, TWILIO_TOKEN, MESSAGE_SID, "ME" + "b" * 32)
    status["code"] = 401
    with pytest.raises(TwilioRejected):
        await api.delete_media(TWILIO_SID, TWILIO_TOKEN, MESSAGE_SID, "ME" + "b" * 32)
    status["code"] = 503
    with pytest.raises(TwilioUnavailable):
        await api.delete_media(TWILIO_SID, TWILIO_TOKEN, MESSAGE_SID, "ME" + "b" * 32)
    assert all(method == "DELETE" for method, _ in seen)


async def test_contrato_da_mensagem_com_midia(
    container: Container, store: MemoryStore, client: httpx.AsyncClient
) -> None:
    key = await setup(container, store)
    await deliver(container, key, with_media("MM" + "6" * 32, ["application/pdf"]))
    res = await client.post("/auth/login", json={"email": store.users["u_italo"].email, "password": "demoAdmin"})
    assert res.status_code == 200
    summaries = (await client.get("/conversations")).json()
    conversation_id = next(
        c["id"] for c in summaries if c["channel"] == "whatsapp" and c["contactName"] == "Joana Lima"
    )
    messages = (await client.get(f"/conversations/{conversation_id}")).json()["messages"]
    media = [m for m in messages if m["media"] is not None]
    assert [(m["author"], m["text"], m["media"]) for m in media] == [
        ("customer", MEDIA_MARKERS[MediaKind.DOCUMENT], {"kind": "document", "sizeBytes": None})
    ]
