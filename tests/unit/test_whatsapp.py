"""WhatsApp pelo Sandbox do Twilio: credenciais, webhook assinado, reenvios, atendimento e envio.

O container roda em memória com o Twilio falso; o webhook é chamado direto no caso de uso
(`WhatsappInbound`), com a assinatura calculada como o Twilio calcula.
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace

import httpx
import pytest

from assessoria.container import Container
from assessoria.modules.channels.adapters.outbound.sender import ChannelSender
from assessoria.modules.channels.adapters.outbound.twilio_api import HttpTwilioApi
from assessoria.modules.channels.application.ports import TwilioRefused, TwilioRejected, TwilioUnavailable
from assessoria.modules.channels.application.service import NOT_JOINED_MESSAGE, WHATSAPP_TEST_TEXT
from assessoria.modules.channels.application.whatsapp import (
    MAX_MESSAGE,
    NOT_TEXT_REPLY,
    REJECTED_MESSAGE,
    phone_of,
    signature,
    to_whatsapp,
    valid_signature,
    whatsapp_chunks,
)
from assessoria.modules.channels.domain.models import ChannelStatus, EventKind, mask_phone
from assessoria.modules.conversations.domain.models import Author, Channel, Mode
from assessoria.modules.identity.domain.models import Actor
from assessoria.shared.domain.errors import Conflict, Forbidden, InvalidInput, NotFound
from tests.fakes import (
    TWILIO_SID,
    TWILIO_TOKEN,
    ChannelsStore,
    ConversationStore,
    FakeTwilio,
    FixedClock,
    MemoryChannelsUnitOfWork,
    MemoryStore,
)

PHONE = "+558391177678"
URL = "http://localhost:8000/webhooks/twilio/whatsapp/"


def actor(store: MemoryStore, user_id: str = "u_italo") -> Actor:
    user = store.users[user_id]
    return Actor.of(user, store.companies[user.company_id])


async def setup(container: Container, store: MemoryStore) -> str:
    """Salva as credenciais e devolve a chave do webhook."""
    view = await container.channels.save_twilio(actor(store), f"  {TWILIO_SID} ", TWILIO_TOKEN, "join Tight-Deeply")
    assert view.whatsapp is not None
    return view.whatsapp.webhook_key


def message(sid: str, text: str | None = "Oi", phone: str = PHONE, name: str = "Joana Lima") -> dict[str, str]:
    """Sem texto: um áudio (que, por enquanto, recebe o pedido de texto)."""
    params = {"MessageSid": sid, "From": f"whatsapp:{phone}", "To": "whatsapp:+14155238886", "ProfileName": name}
    params["NumMedia"] = "0" if text is not None else "1"
    if text is None:
        params["MediaContentType0"] = "audio/ogg"
    params["Body"] = text or ""
    return params


async def deliver(container: Container, key: str, params: dict[str, str]) -> None:
    """O que o webhook faz: aceita (assinatura conferida) e, depois de responder, atende."""
    url = URL + key
    delivery = await container.whatsapp_inbound.accept(key, url, params, signature(TWILIO_TOKEN, url, params))
    if delivery is not None:
        await container.whatsapp_inbound.deliver(delivery)


def whatsapp_conversations(chats: ConversationStore, phone: str = PHONE) -> list[str]:
    return [
        c.id
        for c in chats.conversations.values()
        if c.channel is Channel.WHATSAPP and chats.contacts[c.contact_id].handle == phone
    ]


# ---------- assinatura e formatação ----------


def test_assinatura_igual_a_do_twilio() -> None:
    # Exemplo oficial dos SDKs do Twilio (token 12345).
    url = "https://mycompany.com/myapp.php?foo=1&bar=2"
    params = {
        "CallSid": "CA1234567890ABCDE",
        "Caller": "+14158675309",
        "Digits": "1234",
        "From": "+14158675309",
        "To": "+18005551212",
    }
    assert signature("12345", url, params) == "RSOYDt4T1cUTdK1PDd93/VVr8B8="
    assert valid_signature("12345", url, params, "RSOYDt4T1cUTdK1PDd93/VVr8B8=")
    assert not valid_signature("12345", url, {**params, "Digits": "9999"}, "RSOYDt4T1cUTdK1PDd93/VVr8B8=")
    assert not valid_signature("outro", url, params, "RSOYDt4T1cUTdK1PDd93/VVr8B8=")
    assert not valid_signature("12345", url, params, "")


def test_formata_e_quebra_para_o_whatsapp() -> None:
    assert to_whatsapp("Regras do **SAR**:\n- óculos\n- apito") == "Regras do *SAR*:\n- óculos\n- apito"
    long = "\n\n".join(["a" * 1000, "b" * 1000, "c" * 2000])
    chunks = whatsapp_chunks(long)
    assert all(len(c) <= MAX_MESSAGE for c in chunks)
    assert "".join(chunks).replace("\n", "") == long.replace("\n", "")
    assert whatsapp_chunks("curto") == ["curto"]


def test_numero_do_whatsapp_e_mascara() -> None:
    assert phone_of("whatsapp:+558391177678") == "+558391177678"
    assert phone_of("whatsapp:+5583911776780000000") == ""  # longo demais
    assert phone_of("sms:abc") == ""
    assert mask_phone("+558391177678") == "+55 83 ••••-7678"
    assert mask_phone("+1234567") == "••••-4567"
    assert mask_phone("12") == "••••"


# ---------- credenciais e verificação ----------


async def test_salva_credenciais_cifraveis_e_verifica_com_a_primeira_mensagem(
    container: Container, store: MemoryStore, channels_store: ChannelsStore, twilio: FakeTwilio
) -> None:
    key = await setup(container, store)
    connection = channels_store.whatsapp["c_aurora"]
    assert (connection.status, connection.join_code, connection.account_sid) == (
        ChannelStatus.SETUP,
        "tight-deeply",
        TWILIO_SID,
    )
    assert connection.sid_masked == f"AC••••{TWILIO_SID[-4:]}"
    view = await container.channels.status(actor(store))
    assert view.whatsapp_webhook_url == URL + key and len(key) >= 20

    # Sem mensagem ainda: a verificação explica o que falta.
    with pytest.raises(Conflict) as err:
        await container.channels.verify_whatsapp(actor(store))
    assert err.value.code == "not_joined" and err.value.message == NOT_JOINED_MESSAGE

    # Já na configuração o bot responde: é essa primeira mensagem que confirma a conexão.
    await deliver(container, key, message("SM1"))
    assert twilio.sent and twilio.sent[0][0] == PHONE
    view = await container.channels.verify_whatsapp(actor(store))
    assert view.whatsapp is not None and view.whatsapp.status is ChannelStatus.CONNECTED
    events = await container.channels.events(actor(store))
    assert events[0].kind is EventKind.CONNECTED and events[0].summary.endswith("+55 83 ••••-7678")
    # Verificar de novo não muda nada.
    assert (await container.channels.verify_whatsapp(actor(store))).whatsapp == view.whatsapp

    # Salvar de novo a mesma conta mantém a URL e quem já falou; outra conta ganha URL nova.
    await container.channels.save_twilio(actor(store), TWILIO_SID, TWILIO_TOKEN, "tight-deeply")
    again = channels_store.whatsapp["c_aurora"]
    assert again.webhook_key == key and again.joined == (PHONE,) and again.status is ChannelStatus.SETUP
    other = "AC" + "f" * 32
    twilio.accounts[other] = TWILIO_TOKEN
    await container.channels.save_twilio(actor(store), other, TWILIO_TOKEN, "mesa-azul")
    assert channels_store.whatsapp["c_aurora"].webhook_key != key
    assert channels_store.whatsapp["c_aurora"].joined == ()


async def test_credenciais_recusadas_ou_invalidas(container: Container, store: MemoryStore, twilio: FakeTwilio) -> None:
    cases = [
        (("SK123", TWILIO_TOKEN, "mesa-azul"), "invalid_account_sid"),
        ((TWILIO_SID, "curto", "mesa-azul"), "invalid_auth_token"),
        ((TWILIO_SID, TWILIO_TOKEN, "mesa"), "invalid_join_code"),
        ((TWILIO_SID, "x" * 32, "mesa-azul"), "twilio_auth_failed"),
    ]
    for args, code in cases:
        with pytest.raises(InvalidInput) as err:
            await container.channels.save_twilio(actor(store), *args)
        assert err.value.code == code
    twilio.unavailable = True
    with pytest.raises(InvalidInput) as err:
        await container.channels.save_twilio(actor(store), TWILIO_SID, TWILIO_TOKEN, "mesa-azul")
    assert err.value.code == "twilio_unavailable"
    with pytest.raises(Conflict) as conflict:
        await container.channels.verify_whatsapp(actor(store))
    assert conflict.value.code == "missing_credentials"
    with pytest.raises(Forbidden):
        await container.channels.save_twilio(actor(store, "u_marina"), TWILIO_SID, TWILIO_TOKEN, "mesa-azul")


# ---------- webhook ----------


async def test_mensagem_vira_conversa_e_resposta_pelo_twilio(
    container: Container,
    store: MemoryStore,
    chats: ConversationStore,
    twilio: FakeTwilio,
    channels_store: ChannelsStore,
) -> None:
    key = await setup(container, store)
    await deliver(container, key, message("SM1", "Oi"))
    # Aviso de privacidade e resposta do agente, saindo do Sandbox para o número de quem escreveu.
    assert [to for to, _, _ in twilio.sent] == [PHONE, PHONE]
    assert twilio.sent[0][1].startswith("Oi! Sou o ")
    assert twilio.sent[0][2] is None  # sem URL pública (https), sem aviso de entrega
    [conversation_id] = whatsapp_conversations(chats)
    contact = chats.contacts[chats.conversations[conversation_id].contact_id]
    assert (contact.handle, contact.name) == (PHONE, "Joana Lima")
    assert channels_store.whatsapp["c_aurora"].joined == (PHONE,)

    events = await container.channels.events(actor(store))
    assert events[0].channel == "whatsapp" and events[0].kind is EventKind.REPLIED
    assert "Joana" not in events[0].summary and "7678" not in events[0].summary

    # O Twilio reenviou a mesma mensagem: ignorada, sem responder de novo.
    sent = len(twilio.sent)
    await deliver(container, key, message("SM1", "Oi"))
    assert len(twilio.sent) == sent
    assert (await container.channels.events(actor(store)))[0].kind is EventKind.DUPLICATE

    # A mesma pessoa continua na mesma conversa; o aviso de privacidade foi só na primeira.
    await deliver(container, key, message("SM2", "Bom dia"))
    assert whatsapp_conversations(chats) == [conversation_id]
    assert len(twilio.sent) == sent + 1


async def test_assinatura_errada_chave_desconhecida_e_sem_remetente(
    container: Container, store: MemoryStore, twilio: FakeTwilio, caplog: pytest.LogCaptureFixture
) -> None:
    key = await setup(container, store)
    params = message("SM1")
    with caplog.at_level(logging.WARNING), pytest.raises(Forbidden):
        await container.whatsapp_inbound.accept(key, URL + key, params, "assinatura-falsa")
    assert (await container.channels.events(actor(store)))[0].kind is EventKind.INVALID_SIGNATURE
    assert PHONE not in caplog.text and "Oi" not in caplog.text
    with pytest.raises(NotFound):
        await container.whatsapp_inbound.accept("outra-chave", URL + "outra-chave", params, "x")
    # Sem MessageSid ou sem remetente: nada a atender.
    for broken in ({**params, "MessageSid": ""}, {**params, "From": "whatsapp:abc"}):
        url = URL + key
        assert await container.whatsapp_inbound.accept(key, url, broken, signature(TWILIO_TOKEN, url, broken)) is None
    assert twilio.sent == []


async def test_sem_texto_transbordo_e_erros_de_envio(
    container: Container,
    store: MemoryStore,
    chats: ConversationStore,
    twilio: FakeTwilio,
    channels_store: ChannelsStore,
) -> None:
    key = await setup(container, store)
    await deliver(container, key, message("SM1", None))
    assert twilio.sent[-1][1] == NOT_TEXT_REPLY

    await deliver(container, key, message("SM2", "x" * 5000))
    assert "caracteres" in twilio.sent[-1][1]

    await deliver(container, key, message("SM3", "Quero falar com uma pessoa"))
    [conversation_id] = whatsapp_conversations(chats)
    assert chats.conversations[conversation_id].mode is Mode.QUEUE
    assert (await container.channels.events(actor(store)))[0].result.endswith("e passada para a equipe")  # type: ignore[union-attr]

    sent = len(twilio.sent)
    await deliver(container, key, message("SM4", "Alô?"))
    assert len(twilio.sent) == sent
    assert (await container.channels.events(actor(store)))[0].result == "Entregue para a equipe"

    # Fora das 24 horas: o Twilio recusa e a tela de Canais explica.
    twilio.refuse = 63016
    await deliver(container, key, message("SM5", "Oi", phone="+5511999990000"))
    result = (await container.channels.events(actor(store)))[0].result
    assert result == "Não foi entregue: passou de 24 horas desde a última mensagem desse número"
    twilio.refuse = None

    twilio.unavailable = True
    await deliver(container, key, message("SM6", "Oi", phone="+5511999990001"))
    assert (await container.channels.events(actor(store)))[0].result == "Não foi entregue"
    twilio.unavailable = False

    # Auth Token trocado no Twilio: o canal fica pedindo atenção.
    twilio.accounts[TWILIO_SID] = "outro-token-trocado-no-painel"
    await deliver(container, key, message("SM7", "Oi", phone="+5511999990002"))
    connection = channels_store.whatsapp["c_aurora"]
    assert connection.status is ChannelStatus.ERROR and connection.error_message == REJECTED_MESSAGE
    with pytest.raises(NotFound):  # parado: o webhook não atende mais
        await deliver(container, key, message("SM8", "Oi"))


async def test_erro_inesperado_avisa_o_cliente(
    container: Container, store: MemoryStore, twilio: FakeTwilio, caplog: pytest.LogCaptureFixture
) -> None:
    key = await setup(container, store)

    async def broken(*args: object) -> object:
        raise RuntimeError("falha no meio do atendimento")

    container.whatsapp_inbound._inbox.receive = broken  # type: ignore[method-assign]
    with caplog.at_level(logging.ERROR):
        await deliver(container, key, message("SM1", "Oi"))
    assert twilio.sent[-1][1].startswith("Tive um problema")
    assert (await container.channels.events(actor(store)))[0].result == "Erro ao atender"
    assert "Oi" not in caplog.text and PHONE not in caplog.text


async def test_aviso_de_entrega_so_registra_falha(container: Container, store: MemoryStore) -> None:
    key = await setup(container, store)
    url = "http://localhost:8000/webhooks/twilio/status/" + key

    async def status(params: dict[str, str]) -> None:
        await container.whatsapp_inbound.status(key, url, params, signature(TWILIO_TOKEN, url, params))

    await status({"MessageSid": "SM1", "MessageStatus": "delivered"})
    assert await container.channels.events(actor(store)) == []
    failed = {"MessageSid": "SM2", "MessageStatus": "undelivered", "ErrorCode": "63016"}
    await status(failed)
    await status(failed)  # reenvio do aviso: uma vez só
    await status({"MessageSid": "SM3", "MessageStatus": "failed", "ErrorCode": "99999"})
    await status({"MessageSid": "", "MessageStatus": "failed"})
    results = [e.result for e in await container.channels.events(actor(store))]
    assert results == [
        "Não foi entregue: erro 99999 do Twilio",
        "Não foi entregue: passou de 24 horas desde a última mensagem desse número",
    ]
    with pytest.raises(Forbidden):
        await container.whatsapp_inbound.status(key, url, failed, "x")


# ---------- teste, desconectar e resposta da equipe ----------


async def test_envia_teste_desconecta_e_equipe_responde_pelo_whatsapp(
    container: Container,
    store: MemoryStore,
    chats: ConversationStore,
    twilio: FakeTwilio,
    channels_store: ChannelsStore,
    clock: FixedClock,
) -> None:
    key = await setup(container, store)
    with pytest.raises(Conflict) as err:
        await container.channels.send_test(actor(store), "whatsapp")
    assert err.value.code == "not_connected"
    await deliver(container, key, message("SM1", "Oi"))
    await container.channels.verify_whatsapp(actor(store))

    assert await container.channels.send_test(actor(store), "whatsapp") == "+55 83 ••••-7678"
    assert twilio.sent[-1][:2] == (PHONE, WHATSAPP_TEST_TEXT)

    twilio.refuse = 63015
    with pytest.raises(Conflict) as err:
        await container.channels.send_test(actor(store), "whatsapp")
    assert err.value.code == "whatsapp_refused" and "join" not in err.value.message
    assert "Mande uma mensagem do celular" in err.value.message
    twilio.refuse = 21211
    with pytest.raises(Conflict) as err:
        await container.channels.send_test(actor(store), "whatsapp")
    assert "Mande uma mensagem" not in err.value.message
    twilio.refuse = None
    twilio.unavailable = True
    with pytest.raises(InvalidInput) as invalid:
        await container.channels.send_test(actor(store), "whatsapp")
    assert invalid.value.code == "twilio_unavailable"
    twilio.unavailable = False
    twilio.accounts[TWILIO_SID] = "trocado"
    with pytest.raises(InvalidInput) as invalid:
        await container.channels.send_test(actor(store), "whatsapp")
    assert invalid.value.code == "twilio_auth_failed"
    twilio.accounts[TWILIO_SID] = TWILIO_TOKEN

    # Resposta da equipe em Conversas sai pelo WhatsApp, com o aviso de entrega quando há URL pública.
    [conversation_id] = whatsapp_conversations(chats)
    conversation = chats.conversations[conversation_id]
    contact = chats.contacts[conversation.contact_id]
    team = next(m for m in chats.messages.values() if m.conversation_id == conversation_id)
    team = replace(team, author=Author.AGENT, text="Aqui é a **Marina**.")
    sender = ChannelSender(
        lambda: MemoryChannelsUnitOfWork(channels_store),
        None,
        twilio,
        clock,
        "https://abc.trycloudflare.com/",  # type: ignore[arg-type]
    )
    await sender.send(conversation, contact, team)
    assert twilio.sent[-1] == (
        PHONE,
        "Aqui é a *Marina*.",
        f"https://abc.trycloudflare.com/webhooks/twilio/status/{key}",
    )
    twilio.refuse = 63016
    await sender.send(conversation, contact, team)
    twilio.refuse = None
    twilio.unavailable = True
    await sender.send(conversation, contact, team)
    twilio.unavailable = False
    results = [e.result for e in channels_store.events if e.summary == "Resposta da equipe"]
    assert results == [
        "Enviada",
        "Não foi entregue: passou de 24 horas desde a última mensagem desse número",
        "Não foi entregue",
    ]

    view = await container.channels.disconnect(actor(store), "whatsapp")
    assert view.whatsapp is None and view.whatsapp_webhook_url == ""
    await container.channels.disconnect(actor(store), "whatsapp")  # de novo: não é erro
    await sender.send(conversation, contact, team)
    assert channels_store.events[-1].result == "O WhatsApp não está conectado"
    with pytest.raises(NotFound):
        await deliver(container, key, message("SM9", "Oi"))


# ---------- cliente HTTP do Twilio ----------


def _api(handler: object) -> HttpTwilioApi:
    return HttpTwilioApi("https://twilio.test/2010-04-01", transport=httpx.MockTransport(handler))  # type: ignore[arg-type]


async def test_cliente_http_confere_a_conta_e_envia() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/Messages.json"):
            return httpx.Response(201, json={"sid": "SM1"})
        return httpx.Response(200, json={"sid": TWILIO_SID})

    api = _api(handler)
    await api.check_account(TWILIO_SID, TWILIO_TOKEN)
    await api.send_whatsapp(TWILIO_SID, TWILIO_TOKEN, PHONE, "Olá", "https://x.test/status")
    await api.send_whatsapp(TWILIO_SID, TWILIO_TOKEN, PHONE, "Sem aviso", None)
    assert seen[0].method == "GET" and seen[0].url.path == f"/2010-04-01/Accounts/{TWILIO_SID}.json"
    assert seen[0].headers["authorization"].startswith("Basic ")
    form = dict(httpx.QueryParams(seen[1].content.decode()))
    assert form == {
        "From": "whatsapp:+14155238886",
        "To": f"whatsapp:{PHONE}",
        "Body": "Olá",
        "StatusCallback": "https://x.test/status",
    }
    assert "StatusCallback" not in dict(httpx.QueryParams(seen[2].content.decode()))


async def test_cliente_http_traduz_os_erros_sem_vazar_dados() -> None:
    def answer(status: int, body: object = None) -> HttpTwilioApi:
        content = json.dumps(body).encode() if body is not None else b"nao-json"
        return _api(lambda request: httpx.Response(status, content=content))

    with pytest.raises(TwilioRejected):
        await answer(401, {"code": 20003}).check_account(TWILIO_SID, TWILIO_TOKEN)
    with pytest.raises(TwilioUnavailable):
        await answer(503).check_account(TWILIO_SID, TWILIO_TOKEN)
    with pytest.raises(TwilioUnavailable):
        await answer(429).check_account(TWILIO_SID, TWILIO_TOKEN)
    with pytest.raises(TwilioRefused) as refused:
        await answer(400, {"code": 63016, "message": "fora da janela"}).send_whatsapp(
            TWILIO_SID, TWILIO_TOKEN, PHONE, "Oi", None
        )
    assert refused.value.code == 63016
    with pytest.raises(TwilioRefused) as refused:
        await answer(400).send_whatsapp(TWILIO_SID, TWILIO_TOKEN, PHONE, "Oi", None)
    assert refused.value.code is None

    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("sem rede", request=request)

    with pytest.raises(TwilioUnavailable) as down:
        await _api(offline).send_whatsapp(TWILIO_SID, TWILIO_TOKEN, PHONE, "Oi", None)
    assert TWILIO_SID not in str(down.value) and PHONE not in str(down.value)
    assert down.value.__cause__ is None
