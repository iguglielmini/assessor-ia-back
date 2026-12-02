"""Telegram: conectar o bot, ler as mensagens, responder pelo atendimento e enviar o que a equipe escreve.

O Telegram é falso (`FakeTelegram`); o atendimento é o de verdade do módulo de conversas, com o
agente por regra dos testes (`SpyAgent`).
"""

from __future__ import annotations

import logging
from dataclasses import replace

import httpx
import pytest

from assessoria.container import Container
from assessoria.modules.channels.adapters.outbound.polling import TelegramPolling
from assessoria.modules.channels.adapters.outbound.sender import ChannelSender
from assessoria.modules.channels.adapters.outbound.telegram_api import HttpTelegramApi
from assessoria.modules.channels.application.ports import TelegramRejected, TelegramUnavailable
from assessoria.modules.channels.application.service import TEST_TEXT
from assessoria.modules.channels.application.telegram import (
    MAX_MESSAGE,
    NOT_TEXT_REPLY,
    telegram_chunks,
    to_telegram_html,
)
from assessoria.modules.channels.domain.models import ChannelStatus, EventKind
from assessoria.modules.conversations.domain.models import Author, Channel, Mode
from assessoria.modules.identity.domain.models import Actor
from assessoria.shared.domain.errors import Conflict, Forbidden, InvalidInput
from tests.fakes import (
    GOOD_TOKEN,
    ChannelsStore,
    ConversationStore,
    FakeTelegram,
    FakeTwilio,
    FixedClock,
    MemoryChannelsUnitOfWork,
    MemoryStore,
)

CHAT = "555001"


def actor(store: MemoryStore, user_id: str = "u_italo") -> Actor:
    user = store.users[user_id]
    return Actor.of(user, store.companies[user.company_id])


async def connect(container: Container, store: MemoryStore) -> None:
    await container.channels.connect_telegram(actor(store), GOOD_TOKEN)


def telegram_conversations(chats: ConversationStore, chat_id: str = CHAT) -> list[str]:
    """As conversas deste chat do Telegram (o seed já tem outras conversas de Telegram)."""
    return [
        c.id
        for c in chats.conversations.values()
        if c.channel is Channel.TELEGRAM and chats.contacts[c.contact_id].handle == chat_id
    ]


# ---------- conectar ----------


async def test_valida_e_conecta_o_bot_guardando_o_token(
    container: Container, store: MemoryStore, telegram: FakeTelegram, channels_store: ChannelsStore
) -> None:
    admin = actor(store)
    with pytest.raises(InvalidInput) as bad:
        await container.channels.validate_telegram(admin, "não é token")
    assert bad.value.code == "invalid_token"
    with pytest.raises(InvalidInput) as rejected:
        await container.channels.validate_telegram(admin, "123456789:" + "x" * 35)
    assert rejected.value.code == "token_rejected"
    telegram.unavailable = True
    with pytest.raises(InvalidInput) as offline:
        await container.channels.validate_telegram(admin, GOOD_TOKEN)
    assert offline.value.code == "telegram_unavailable"
    with pytest.raises(InvalidInput):
        await container.channels.connect_telegram(admin, GOOD_TOKEN)
    telegram.unavailable = False

    bot = await container.channels.validate_telegram(admin, f"  {GOOD_TOKEN} ")
    assert bot.username == "AuroraCalcadosBot"
    view = await container.channels.connect_telegram(admin, GOOD_TOKEN)
    assert view.telegram is not None and view.telegram.receiving
    # A tela só vê o final do token.
    assert view.telegram.token_masked == f"••••••{GOOD_TOKEN[-4:]}"
    assert telegram.webhooks_deleted == 1  # a leitura por getUpdates não convive com webhook
    [event] = await container.channels.events(admin)
    assert event.kind is EventKind.CONNECTED and event.summary == "Bot @AuroraCalcadosBot conectado"
    assert channels_store.telegram["c_aurora"].token == GOOD_TOKEN


async def test_so_o_administrador_mexe_nos_canais(container: Container, store: MemoryStore) -> None:
    gerente = actor(store, "u_marina")
    with pytest.raises(Forbidden):
        await container.channels.status(gerente)
    with pytest.raises(Forbidden):
        await container.channels.connect_telegram(gerente, GOOD_TOKEN)


# ---------- receber e responder ----------


async def test_mensagem_vira_conversa_e_a_resposta_sai_pelo_telegram(
    container: Container,
    store: MemoryStore,
    telegram: FakeTelegram,
    chats: ConversationStore,
    channels_store: ChannelsStore,
) -> None:
    await connect(container, store)
    telegram.message(10, CHAT, "Oi")
    assert await container.telegram_poller.poll("c_aurora", 0) is True

    # Primeiro contato: o aviso de privacidade e a resposta do agente, nessa ordem.
    assert [chat for chat, _ in telegram.sent] == [CHAT, CHAT]
    assert telegram.sent[0][1].startswith("Oi! Sou o ")
    [conversation_id] = telegram_conversations(chats)
    contact = next(c for c in chats.contacts.values() if c.channel is Channel.TELEGRAM and c.handle == CHAT)
    assert contact.handle == CHAT and contact.name == "Joana Lima"

    connection = channels_store.telegram["c_aurora"]
    assert connection.update_offset == 11 and connection.last_chat is not None
    assert connection.last_chat.name == "Joana Lima"
    events = await container.channels.events(actor(store))
    assert events[0].kind is EventKind.REPLIED and events[0].result is not None
    assert events[0].result.startswith("Respondida em")
    # O evento não guarda nome nem conteúdo.
    assert "Joana" not in events[0].summary and "Oi" not in events[0].summary

    # A próxima leitura continua de onde parou e a conversa é a mesma.
    telegram.message(11, CHAT, "Bom dia")
    await container.telegram_poller.poll("c_aurora", 0)
    assert telegram.offsets == [0, 11]
    assert telegram_conversations(chats) == [conversation_id]
    assert len(telegram.sent) == 3  # aviso só na primeira vez


async def test_transbordo_e_conversa_com_a_equipe(
    container: Container, store: MemoryStore, telegram: FakeTelegram, chats: ConversationStore
) -> None:
    await connect(container, store)
    telegram.message(1, CHAT, "Quero falar com uma pessoa")
    await container.telegram_poller.poll("c_aurora", 0)
    [conversation_id] = telegram_conversations(chats)
    assert chats.conversations[conversation_id].mode is Mode.QUEUE
    events = await container.channels.events(actor(store))
    assert events[0].result is not None and events[0].result.endswith("e passada para a equipe")

    # Com a equipe, o bot não responde: a mensagem fica na caixa de Conversas.
    sent = len(telegram.sent)
    telegram.message(2, CHAT, "Alô?")
    await container.telegram_poller.poll("c_aurora", 0)
    assert len(telegram.sent) == sent
    events = await container.channels.events(actor(store))
    assert events[0].kind is EventKind.RECEIVED and events[0].result == "Entregue para a equipe"
    texts = [m.text for m in chats.messages.values() if m.conversation_id == conversation_id]
    assert "Alô?" in texts


async def test_mensagem_sem_texto_longa_demais_e_clientes_em_paralelo(
    container: Container, store: MemoryStore, telegram: FakeTelegram, chats: ConversationStore
) -> None:
    await connect(container, store)
    telegram.message(1, CHAT, None)
    telegram.message(2, "777", "x" * 5000, name="")
    telegram.pending.append(replace(telegram.pending[0], update_id=3, chat_id=None))  # sem chat: ignorada
    await container.telegram_poller.poll("c_aurora", 0)
    assert (CHAT, NOT_TEXT_REPLY) in telegram.sent
    # Longa demais: o cliente recebe o motivo.
    assert any(chat == "777" and "caracteres" in text for chat, text in telegram.sent)
    kinds = {e.result for e in await container.channels.events(actor(store))}
    assert {"Pedimos texto", "Não aceita"} <= kinds


async def test_falhas_ao_responder_ficam_registradas(
    container: Container, store: MemoryStore, telegram: FakeTelegram, channels_store: ChannelsStore
) -> None:
    await connect(container, store)
    telegram.fail_send = True
    telegram.message(1, CHAT, "Oi")
    await container.telegram_poller.poll("c_aurora", 0)
    events = await container.channels.events(actor(store))
    assert events[0].kind is EventKind.SEND_FAILED
    assert channels_store.telegram["c_aurora"].update_offset == 2  # não lê a mesma mensagem de novo


async def test_erro_inesperado_no_atendimento_avisa_o_cliente(
    container: Container, store: MemoryStore, telegram: FakeTelegram, monkeypatch: pytest.MonkeyPatch
) -> None:
    await connect(container, store)

    async def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("banco fora")

    monkeypatch.setattr(container.customer_chat, "receive_from_channel", boom)
    telegram.message(1, CHAT, "Oi")
    await container.telegram_poller.poll("c_aurora", 0)
    assert telegram.sent and telegram.sent[-1][1].startswith("Tive um problema")
    events = await container.channels.events(actor(store))
    assert events[0].result == "Erro ao atender"


async def test_token_recusado_para_a_leitura_e_pede_reconexao(
    container: Container, store: MemoryStore, telegram: FakeTelegram, channels_store: ChannelsStore
) -> None:
    await connect(container, store)
    assert await container.telegram_poller.connected() == ["c_aurora"]
    telegram.valid_tokens.clear()  # o token foi trocado no BotFather
    assert await container.telegram_poller.poll("c_aurora", 0) is False
    connection = channels_store.telegram["c_aurora"]
    assert connection.status is ChannelStatus.ERROR and connection.error_message is not None
    assert "BotFather" in connection.error_message
    assert await container.telegram_poller.connected() == []
    assert await container.telegram_poller.poll("c_aurora", 0) is False

    # Reconectar com o mesmo bot guarda de onde parou.
    telegram.valid_tokens.add(GOOD_TOKEN)
    channels_store.telegram["c_aurora"] = replace(connection, update_offset=40)
    await connect(container, store)
    assert channels_store.telegram["c_aurora"].update_offset == 40


async def test_rede_fora_sobe_para_quem_le_tentar_de_novo(
    container: Container, store: MemoryStore, telegram: FakeTelegram
) -> None:
    await connect(container, store)
    telegram.unavailable = True
    with pytest.raises(TelegramUnavailable):
        await container.telegram_poller.poll("c_aurora", 0)


async def test_desconectou_enquanto_o_agente_respondia(
    container: Container,
    store: MemoryStore,
    telegram: FakeTelegram,
    channels_store: ChannelsStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await connect(container, store)
    original = container.customer_chat.receive_from_channel

    async def disconnect_meanwhile(*args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        await container.channels.disconnect(actor(store), "telegram")
        return await original(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(container.customer_chat, "receive_from_channel", disconnect_meanwhile)
    telegram.message(1, CHAT, "Oi")
    await container.telegram_poller.poll("c_aurora", 0)
    assert "c_aurora" not in channels_store.telegram  # não recria a conexão apagada


# ---------- teste e desconectar ----------


async def test_envia_teste_para_quem_falou_por_ultimo_e_desconecta(
    container: Container, store: MemoryStore, telegram: FakeTelegram
) -> None:
    admin = actor(store)
    with pytest.raises(Conflict) as not_connected:
        await container.channels.send_test(admin, "telegram")
    assert not_connected.value.code == "not_connected"
    with pytest.raises(Conflict):
        await container.channels.send_test(admin, "whatsapp")

    await connect(container, store)
    with pytest.raises(Conflict) as no_chat:
        await container.channels.send_test(admin, "telegram")
    assert no_chat.value.code == "no_chat" and "@AuroraCalcadosBot" in no_chat.value.message

    telegram.message(1, CHAT, "Oi")
    await container.telegram_poller.poll("c_aurora", 0)
    assert await container.channels.send_test(admin, "telegram") == "Joana Lima"
    assert telegram.sent[-1] == (CHAT, TEST_TEXT)

    telegram.fail_send = True
    with pytest.raises(InvalidInput) as offline:
        await container.channels.send_test(admin, "telegram")
    assert offline.value.code == "telegram_unavailable"
    telegram.fail_send = False
    telegram.valid_tokens.clear()
    with pytest.raises(InvalidInput) as rejected:
        await container.channels.send_test(admin, "telegram")
    assert rejected.value.code == "token_rejected"

    view = await container.channels.disconnect(admin, "telegram")
    assert view.telegram is None
    assert (await container.channels.disconnect(admin, "telegram")).telegram is None  # de novo: sem erro
    assert (await container.channels.disconnect(admin, "whatsapp")).telegram is None
    assert await container.telegram_poller.poll("c_aurora", 0) is False


# ---------- resposta da equipe ----------


async def test_resposta_da_equipe_sai_pelo_telegram(
    container: Container,
    store: MemoryStore,
    telegram: FakeTelegram,
    chats: ConversationStore,
    channels_store: ChannelsStore,
    clock: FixedClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await connect(container, store)
    telegram.message(1, CHAT, "Quero falar com uma pessoa")
    await container.telegram_poller.poll("c_aurora", 0)
    [conversation_id] = telegram_conversations(chats)
    conversation = chats.conversations[conversation_id]
    contact = chats.contacts[conversation.contact_id]
    message = next(m for m in chats.messages.values() if m.conversation_id == conversation_id)
    team = replace(message, author=Author.AGENT, text="Oi, Joana! Aqui é a **Marina**.")

    sender = ChannelSender(lambda: MemoryChannelsUnitOfWork(channels_store), telegram, FakeTwilio(), clock)
    await sender.send(conversation, contact, team)
    assert telegram.sent[-1] == (CHAT, "Oi, Joana! Aqui é a <b>Marina</b>.")

    telegram.fail_send = True
    await sender.send(conversation, contact, team)
    telegram.fail_send = False
    channels_store.telegram.clear()
    await sender.send(conversation, contact, team)
    results = [e.result for e in channels_store.events if e.summary == "Resposta da equipe"]
    assert results == ["Entregue", "Não foi entregue", "O Telegram não está conectado"]

    # Chat do site: nada a enviar (o widget busca). WhatsApp desconectado: vira evento, sem o conteúdo.
    sent = len(telegram.sent)
    with caplog.at_level(logging.WARNING):
        await sender.send(replace(conversation, channel=Channel.INTERNAL), contact, team)
        await sender.send(replace(conversation, channel=Channel.WHATSAPP), contact, team)
    assert len(telegram.sent) == sent
    assert channels_store.events[-1].result == "O WhatsApp não está conectado"
    assert "Marina" not in caplog.text


# ---------- formatação ----------


def test_formata_negrito_e_listas_no_html_do_telegram() -> None:
    text = "Regras do **SAR**:\n- óculos <balísticos>\n- apito & relógio\n1. primeiro"
    assert to_telegram_html(text) == (
        "Regras do <b>SAR</b>:\n• óculos &lt;balísticos&gt;\n• apito &amp; relógio\n1. primeiro"
    )


def test_quebra_respostas_longas_sem_cortar_paragrafo() -> None:
    long = "a" * 3000
    chunks = telegram_chunks(f"{long}\n\n{long}\n\n{'b' * (MAX_MESSAGE + 10)}")
    assert chunks[0] == long and chunks[1] == long
    assert all(len(c) <= MAX_MESSAGE for c in chunks)
    assert "".join(chunks[2:]) == "b" * (MAX_MESSAGE + 10)
    assert telegram_chunks("") == []


# ---------- privacidade ----------


async def test_logs_nao_tem_token_nem_conteudo(
    container: Container,
    store: MemoryStore,
    telegram: FakeTelegram,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await connect(container, store)
    caplog.set_level(logging.DEBUG)
    telegram.fail_send = True
    telegram.message(1, CHAT, "Meu CPF é 529.982.247-25")
    await container.telegram_poller.poll("c_aurora", 0)

    async def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("falhou")

    monkeypatch.setattr(container.customer_chat, "receive_from_channel", boom)
    telegram.message(2, CHAT, "Meu CPF é 529.982.247-25")
    await container.telegram_poller.poll("c_aurora", 0)
    assert caplog.records
    assert GOOD_TOKEN not in caplog.text and "529.982.247-25" not in caplog.text and CHAT not in caplog.text


# ---------- cliente HTTP do Telegram ----------


def _api(handler) -> HttpTelegramApi:  # type: ignore[no-untyped-def]
    return HttpTelegramApi("https://telegram.test", transport=httpx.MockTransport(handler))


async def test_cliente_http_le_atualizacoes_e_envia() -> None:
    calls: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        method = request.url.path.rsplit("/", 1)[-1]
        body = json.loads(request.content)
        calls.append((method, body))
        if method == "getMe":
            return httpx.Response(200, json={"ok": True, "result": {"username": "AuroraBot", "first_name": "Aurora"}})
        if method == "getUpdates":
            result = [
                {
                    "update_id": 5,
                    "message": {
                        "chat": {"id": 42, "type": "private"},
                        "from": {"first_name": "Ana", "last_name": "Reis"},
                        "text": "oi",
                    },
                },
                {"update_id": 6, "message": {"chat": {"id": -9, "type": "group"}, "text": "grupo"}},
                {"update_id": 7, "message": {"chat": {"id": 42, "type": "private"}, "photo": []}},
                {"update_id": 8, "edited_message": {}},
                "lixo",
            ]
            return httpx.Response(200, json={"ok": True, "result": result})
        if method == "sendMessage" and body.get("parse_mode"):
            return httpx.Response(400, json={"ok": False, "description": "can't parse entities"})
        return httpx.Response(200, json={"ok": True, "result": True})

    api = _api(handler)
    assert (await api.get_me(GOOD_TOKEN)).name == "Aurora"
    await api.delete_webhook(GOOD_TOKEN)
    updates = await api.get_updates(GOOD_TOKEN, 5, 0)
    assert [(u.update_id, u.chat_id, u.name, u.text) for u in updates] == [
        (5, "42", "Ana Reis", "oi"),
        (6, None, "", None),
        (7, "42", "", None),
        (8, None, "", None),
    ]
    await api.send_message(GOOD_TOKEN, "42", "<b>Oi</b> &amp; tchau")
    # Formatação recusada: manda o texto puro.
    assert calls[-1] == ("sendMessage", {"chat_id": "42", "text": "Oi & tchau"})
    assert calls[2] == ("getUpdates", {"offset": 5, "timeout": 0, "allowed_updates": ["message"]})


async def test_cliente_http_traduz_os_erros_sem_vazar_o_token() -> None:
    def rejected(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"ok": False})

    with pytest.raises(TelegramRejected) as error:
        await _api(rejected).get_me(GOOD_TOKEN)
    assert GOOD_TOKEN not in str(error.value)

    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"falhou {request.url}")

    with pytest.raises(TelegramUnavailable) as down:
        await _api(offline).get_me(GOOD_TOKEN)
    assert GOOD_TOKEN not in str(down.value) and down.value.__suppress_context__

    for status, body in ((429, {"ok": False}), (200, {"ok": False}), (502, None)):

        def answer(request: httpx.Request, status: int = status, body: object = body) -> httpx.Response:
            return httpx.Response(status, json=body) if body is not None else httpx.Response(status, text="<html>")

        with pytest.raises(TelegramUnavailable):
            await _api(answer).get_me(GOOD_TOKEN)


# ---------- leitura em segundo plano ----------


async def test_leitura_em_segundo_plano_le_e_para_quando_desconecta(
    container: Container, store: MemoryStore, telegram: FakeTelegram
) -> None:
    import asyncio

    await connect(container, store)
    telegram.message(1, CHAT, "Oi")
    polling = TelegramPolling(container.telegram_poller, wait_seconds=0, scan_seconds=0.01)
    polling.start()
    polling.start()  # idempotente
    for _ in range(200):
        if telegram.sent:
            break
        await asyncio.sleep(0.01)
    assert telegram.sent

    # Rede fora: espera e tenta de novo, sem derrubar a leitura.
    telegram.unavailable = True
    await asyncio.sleep(0.05)
    telegram.unavailable = False
    await container.channels.disconnect(actor(store), "telegram")
    await asyncio.sleep(0.05)
    await polling.close()
    await polling.close()
