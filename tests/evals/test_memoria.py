"""Casos de memória da conversa (CLAUDE.md, "Memória da conversa"; docs/ARCHITECTURE.md).

Cada caso confere o que a Recepção e os assistentes **receberam** na última mensagem: se o fato não
chega ao modelo, nenhum modelo acerta. Onde a regra pede o estado estruturado, confere o estado.
"""

from __future__ import annotations

from assessoria.modules.conversations.domain.models import Mode

from .conversations import LONG_CONVERSATION, LONG_CONVERSATION_FINAL, ORDER_NUMBER, PROMISE
from .harness import ROUTER, SPECIALIST, Customer, EvalChat, Turn, conversation_state

#: Perguntas que os assistentes respondem (o modelo falso tem resposta pronta para custo, troca e frete).
#: Servem para a conversa andar sem transbordo entre o fato e a pergunta sobre ele.
FILLER = [
    "Quanto custa o tênis Trilha Pro?",
    "Qual o frete para João Pessoa?",
    "Posso trocar o tamanho depois?",
    "Quanto custa a Sandália Brisa?",
    "Qual o frete para Campina Grande?",
    "Como funciona a troca de tamanho?",
    "Quanto custa a Bota Serra?",
    "Qual o frete para Recife?",
    "A troca de tamanho é gratuita?",
    "Quanto custa o Corrida Leve?",
]


def _still_with_bot(customer: Customer) -> None:
    # Se a conversa foi para a equipe no meio, o caso não mede memória: é a conversa que está errada.
    assert customer.conversation().mode is Mode.BOT, "a conversa saiu do bot antes da pergunta final"


def _answering(turn: Turn) -> list[tuple[str, str]]:
    """Recepção e assistentes da última mensagem, com o que cada um recebeu."""
    calls = [("recepção", turn.received(ROUTER))]
    calls += [("assistente", "\n".join((r.system, *(m.text for m in r.messages)))) for r in turn.of(SPECIALIST)]
    return calls


def _all_received(turn: Turn, *facts: str) -> None:
    for who, received in _answering(turn):
        for fact in facts:
            assert fact in received, f"{who} não recebeu {fact!r}"


async def test_referencia_antiga(chat: EvalChat) -> None:
    """O cliente cita algo dito 10 mensagens dele antes (cada uma respondida, uns 20 balões)."""
    ana = await chat.customer()
    await ana.say("Quero o tênis Trilha Pro na cor grafite, tamanho 42.")
    await ana.chat(*FILLER)
    _still_with_bot(ana)
    last = await ana.say("Quanto custa aquele tênis na cor que eu falei no começo?")
    _all_received(last, "grafite")


async def test_continuacao_curta(chat: EvalChat) -> None:
    """Continuação curta: "e no azul?" só tem sentido com a pergunta anterior: a Recepção precisa recebê-la."""
    ana = await chat.customer()
    await ana.say("Quanto custa o tênis Trilha Pro?")
    last = await ana.say("e no azul?")
    assert "Trilha Pro" in last.received(ROUTER), "a recepção não recebeu a pergunta anterior"


async def test_correcao_no_meio(chat: EvalChat) -> None:
    """Correção: com "na verdade é 41", o estado troca o tamanho e as chamadas seguintes recebem 41.

    O valor novo substitui o antigo no campo e a correção fica registrada (42 → 41), como na proposta
    do estado (docs/ARCHITECTURE.md).
    """
    ana = await chat.customer()
    await ana.say("Quero o tênis Trilha Pro no tamanho 42.")
    await ana.say("Na verdade é 41.")
    last = await ana.say("Quanto custa?")
    state = ana.state()
    assert state is not None and state.product is not None, "a conversa não tem estado estruturado"
    assert state.product.variant("tamanho") == "41", "o estado não trocou 42 por 41"
    assert [(c.field, c.old, c.new) for c in state.corrections] == [("tamanho", "42", "41")]
    _all_received(last, "tamanho: 41")


async def test_conversa_longa_mantem_pedido_e_promessa(chat: EvalChat) -> None:
    """Conversa de exemplo pronta (uns 60 balões): pedido e promessa do começo chegam na última mensagem."""
    ana = await chat.customer()
    await ana.say("Oi")
    ana.preload(LONG_CONVERSATION)
    last = await ana.say(LONG_CONVERSATION_FINAL)
    _still_with_bot(ana)
    for who, received in _answering(last):
        assert ORDER_NUMBER in received or "[PEDIDO_" in received, f"{who} não recebeu o pedido"
        assert PROMISE in received, f"{who} não recebeu a promessa"
    # O carrinho entra com as ferramentas de carrinho (depois da fatia 2.1): aqui ele fica vazio.


async def test_cliente_que_volta_no_dia_seguinte(chat: EvalChat) -> None:
    """Achado pelo índice cego do Telegram: a conversa nova começa com o contexto da anterior."""
    ana = chat.telegram("9001")
    await ana.say("Quero o tênis Trilha Pro na cor grafite, tamanho 42.")
    await ana.say("Quanto custa o tênis Trilha Pro?")
    first = ana.conversation_id
    ana.close()
    chat.clock.advance(days=1)
    last = await ana.say("Oi, voltei! Ainda tem aquele que eu queria?")
    assert ana.conversation_id != first, "devia começar uma conversa nova"
    # "grafite" só existe na conversa anterior (os documentos da Aurora não têm essa cor).
    assert "grafite" in last.received(ROUTER), "a recepção não recebeu o contexto da conversa anterior"


async def test_cliente_que_volta_depois_do_prazo_nao_recebe(chat: EvalChat) -> None:
    """Passado o prazo de retenção (sugestão de 180 dias, pendência jurídica), nada da conversa antiga vai."""
    ana = chat.telegram("9002")
    await ana.say("Quero o tênis Trilha Pro na cor grafite, tamanho 42.")
    ana.close()
    chat.clock.advance(days=181)
    last = await ana.say("Oi, voltei! Ainda tem aquele que eu queria?")
    assert "grafite" not in last.received(), "o contexto passou do prazo de retenção e ainda foi ao modelo"


async def test_transbordo_leva_o_estado_para_a_equipe(chat: EvalChat) -> None:
    """Ao pedir uma pessoa, o estado (produto e o que já foi dito) chega à equipe."""
    ana = await chat.customer()
    await ana.say("Quero o tênis Trilha Pro na cor grafite, tamanho 42.")
    await ana.say("Quero falar com um atendente, por favor")
    assert ana.conversation().mode is Mode.QUEUE, "a conversa devia ter ido para a fila"
    state = conversation_state(await chat.team_view(ana))
    assert state is not None, "a equipe não recebe o estado da conversa"
    assert "Trilha Pro" in str(state) and "42" in str(state), "o estado chegou sem o produto"
