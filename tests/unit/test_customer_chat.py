"""Chat do site (widget): sessão do visitante, aviso de privacidade, resposta do agente e privacidade."""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest

from assessoria.container import Container
from assessoria.modules.conversations.application.customer_chat import CustomerChatService
from assessoria.modules.conversations.application.ports import AgentInput, AgentReply
from assessoria.modules.conversations.domain.models import (
    Author,
    Channel,
    ChatSettings,
    HandoffReason,
    Mode,
    mask_handle,
)
from assessoria.shared.domain.errors import InvalidInput, NotAuthenticated, NotFound
from assessoria.shared.infrastructure.privacy.redactor import RegexPiiRedactor
from tests.fakes import (
    RULE_AGENT_LABEL,
    ConversationStore,
    FixedClock,
    MemoryConversationUnitOfWork,
    ScriptedAgent,
    SequentialTokens,
    SpyAgent,
)

KEY = "wk_aurora_demo"
CPF = "529.982.247-25"
PHONE = "(83) 99988-4471"
EMAIL = "larissa@exemplo.com.br"


async def start(container: Container) -> str:
    return (await container.customer_chat.start_widget(KEY, "Ana")).token


def only_conversation(chats: ConversationStore, contact_name: str = "Ana") -> str:
    contact = next(c for c in chats.contacts.values() if c.name == contact_name)
    return next(c.id for c in chats.conversations.values() if c.contact_id == contact.id)


# ---------- sessão do visitante ----------


async def test_inicia_sessao_e_recusa_token_ruim(container: Container, chats: ConversationStore) -> None:
    started = await container.customer_chat.start_widget(KEY, None)
    assert started.assistant_name == "Bidu"
    contact = next(c for c in chats.contacts.values() if c.channel is Channel.INTERNAL)
    assert contact.name == "Visitante do site"
    assert contact.handle.startswith("v_")

    with pytest.raises(NotFound) as err:
        await container.customer_chat.start_widget("wk_nada", None)
    assert err.value.code == "widget_not_found"
    for token in (None, "token-errado"):
        with pytest.raises(NotAuthenticated) as auth:
            await container.customer_chat.widget_message(KEY, token, "oi")
        assert auth.value.code == "widget_session_invalid"


async def test_token_expira(container: Container, clock: FixedClock) -> None:
    token = await start(container)
    clock.advance(days=31)
    with pytest.raises(NotAuthenticated):
        await container.customer_chat.widget_messages(KEY, token, None)


async def test_token_de_outra_empresa_nao_vale(container: Container, chats: ConversationStore) -> None:
    token = await start(container)
    chats.chat_settings["c_outra"] = ChatSettings("c_outra", "Lia", None, "wk_outra", ())
    with pytest.raises(NotAuthenticated):
        await container.customer_chat.widget_messages("wk_outra", token, None)


# ---------- aviso de privacidade e agente ----------


async def test_primeira_mensagem_recebe_o_aviso_de_privacidade_uma_vez(
    container: Container, chats: ConversationStore
) -> None:
    token = await start(container)
    first = await container.customer_chat.widget_message(KEY, token, "oi")
    assert [(m.author, m.agent_label) for m in first] == [
        (Author.BOT, "Aviso de privacidade"),
        (Author.CUSTOMER, None),
        (Author.BOT, RULE_AGENT_LABEL),
    ]
    assert first[0].text == (
        "Oi! Sou o Bidu, o seu assessor IA. Suas mensagens ficam guardadas para a gente te atender. "
        "Saiba mais em https://www.auroracalcados.com.br/privacidade."
    )
    contact = next(c for c in chats.contacts.values() if c.name == "Ana")
    assert contact.privacy_notice_sent_at is not None

    again = await container.customer_chat.widget_message(KEY, token, "bom dia")
    assert [m.author for m in again] == [Author.CUSTOMER, Author.BOT]


def test_aviso_sem_link_quando_a_empresa_nao_tem_politica() -> None:
    settings = ChatSettings("c", "Bidu", None, "k", ())
    assert settings.privacy_notice().endswith("para a gente te atender.")
    assert settings.allows_origin("https://loja.com.br/") is False


async def test_pedido_de_pessoa_vai_para_a_fila(container: Container, chats: ConversationStore) -> None:
    token = await start(container)
    created = await container.customer_chat.widget_message(KEY, token, "Quero falar com um atendente, por favor")
    assert created[-1].text == "Claro! Vou te passar para alguém da nossa equipe."
    conversation = chats.conversations[only_conversation(chats)]
    assert conversation.mode is Mode.QUEUE
    (handoff,) = [h for h in chats.handoffs.values() if h.conversation_id == conversation.id]
    assert handoff.reason is HandoffReason.CUSTOMER_REQUESTED
    # A mensagem de sistema fica para a equipe; o visitante não a vê.
    visible = await container.customer_chat.widget_messages(KEY, token, None)
    assert Author.SYSTEM not in {m.author for m in visible}

    # Com a equipe, o bot não responde mais.
    waiting = await container.customer_chat.widget_message(KEY, token, "ainda estou aqui")
    assert [m.author for m in waiting] == [Author.CUSTOMER]


async def test_polling_devolve_so_o_que_veio_depois(container: Container) -> None:
    token = await start(container)
    assert await container.customer_chat.widget_messages(KEY, token, None) == []
    first = await container.customer_chat.widget_message(KEY, token, "oi")
    after = await container.customer_chat.widget_messages(KEY, token, first[0].id)
    assert [m.id for m in after] == [m.id for m in first[1:]]
    assert await container.customer_chat.widget_messages(KEY, token, first[-1].id) == []
    assert len(await container.customer_chat.widget_messages(KEY, token, "m_desconhecida")) == 3


async def test_mensagem_vazia_ou_longa(container: Container) -> None:
    token = await start(container)
    for text, code in (("  ", "empty_message"), ("x" * 4001, "message_too_long")):
        with pytest.raises(InvalidInput) as err:
            await container.customer_chat.widget_message(KEY, token, text)
        assert err.value.code == code


async def test_ordem_da_conversa_com_o_mesmo_horario(container: Container) -> None:
    token = await start(container)
    created = await container.customer_chat.widget_message(KEY, token, "oi")
    times = [m.created_at for m in created]
    assert times == sorted(times) and len(set(times)) == len(times)


# ---------- privacidade (CLAUDE.md, regra 12) ----------


async def test_agente_nunca_recebe_dado_pessoal(container: Container, agent: SpyAgent) -> None:
    token = await start(container)
    await container.customer_chat.widget_message(KEY, token, f"oi, meu cpf é {CPF}")
    # A primeira caiu na fila (o provisório não responde perguntas); abre outra conversa limpa.
    token = await start(container)
    await container.customer_chat.widget_message(KEY, token, "oi")
    await container.customer_chat.widget_message(KEY, token, f"meu zap é {PHONE} e o e-mail {EMAIL}")

    received = agent.everything_received()
    for secret in (CPF, "52998224725", PHONE, "99988", EMAIL):
        assert secret not in received
    assert "[CPF_1]" in received and "[TELEFONE_1]" in received and "[EMAIL_1]" in received


async def test_marcadores_sao_desfeitos_depois_da_resposta(clock: FixedClock) -> None:
    chats = ConversationStore()
    chats.chat_settings["c_aurora"] = ChatSettings("c_aurora", "Bidu", None, KEY, ())
    scripted = ScriptedAgent(AgentReply("Confirmo o CPF [CPF_1], certo?", "Teste", run_id="r_1"))
    service = CustomerChatService(
        lambda: MemoryConversationUnitOfWork(chats),
        scripted,
        RegexPiiRedactor(),
        SequentialTokens(),
        clock,
        timedelta(days=1),
    )
    token = (await service.start_widget(KEY, "Ana")).token
    created = await service.widget_message(KEY, token, f"meu cpf é {CPF}")
    assert scripted.inputs[0].text == "meu cpf é [CPF_1]"
    assert created[-1].text == f"Confirmo o CPF {CPF}, certo?"
    # A resposta guarda o atendimento que a produziu; a mensagem do cliente, não.
    assert created[-1].run_id == "r_1" and created[0].run_id is None


async def test_logs_do_fluxo_nao_tem_o_conteudo(container: Container, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        token = await start(container)
        await container.customer_chat.widget_message(KEY, token, f"meu cpf é {CPF} e o e-mail {EMAIL}")
    for secret in (CPF, EMAIL, "meu cpf"):
        assert secret not in caplog.text


@pytest.mark.parametrize(
    ("channel", "handle", "masked"),
    [
        (Channel.WHATSAPP, "+5583999884471", "+55 83 •••• 4471"),
        (Channel.TELEGRAM, "@joaopedro", "@jo•••"),
        (Channel.TELEGRAM, "123456789", "•••• 6789"),
        (Channel.TELEGRAM, "12", "••••"),
        (Channel.INTERNAL, "v_0123456789abcdef", "Visitante do site •••cdef"),
    ],
)
def test_identificador_sempre_mascarado(channel: Channel, handle: str, masked: str) -> None:
    assert mask_handle(channel, handle) == masked


async def test_resposta_do_agente_e_descartada_se_a_equipe_assumiu_no_meio(
    chats: ConversationStore, clock: FixedClock
) -> None:
    """O agente roda fora da transação: se alguém assumir enquanto ele pensa, a resposta não entra."""

    class TakenOverWhileThinking:
        async def reply(self, data: AgentInput) -> AgentReply:
            conversation = chats.conversations[data.conversation_id]
            chats.conversations[data.conversation_id] = conversation.with_changes(
                mode=Mode.HUMAN, assignee_id="u_carlos"
            )
            return AgentReply("Resposta atrasada do bot", "Vendas v1")

    service = CustomerChatService(
        lambda: MemoryConversationUnitOfWork(chats),
        TakenOverWhileThinking(),
        RegexPiiRedactor(),
        SequentialTokens(),
        clock,
        timedelta(days=30),
    )
    token = (await service.start_widget(KEY, "Ana")).token
    created = await service.widget_message(KEY, token, "Quanto custa?")
    assert [m.author for m in created] == [Author.BOT, Author.CUSTOMER]  # aviso e a mensagem, sem a resposta
    texts = [m.text for m in chats.messages.values()]
    assert "Quanto custa?" in texts and "Resposta atrasada do bot" not in texts
