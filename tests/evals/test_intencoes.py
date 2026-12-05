"""Casos de intenção que já existiam nos testes unitários, agora pelo atendimento inteiro.

Com o modelo falso, o que se mede é que o caminho (recepção → assistente → regras de transbordo)
continua certo depois de mudanças no prompt, no histórico e no estado. A qualidade da escolha do
modelo de verdade fica para a avaliação com provedor (pendência no docs/ARCHITECTURE.md).
"""

from __future__ import annotations

from assessoria.modules.conversations.domain.models import Author, Mode

from .harness import SPECIALIST, EvalChat, Turn

#: Regras de encaminhamento que uma loja escreveria (quando uma pessoa assume direto).
FORWARDING = ("O cliente menciona Procon, advogado ou processo na justiça", "Problema de saúde como alergia")


def _bot(turn: Turn) -> list[str]:
    """Quem respondeu, sem o aviso de privacidade."""
    labels = [m.agent_label or "" for m in turn.replies if m.author is Author.BOT]
    return [label for label in labels if label != "Aviso de privacidade"]


async def test_um_assunto(chat: EvalChat) -> None:
    turn = await (await chat.customer()).say("Quanto custa o tênis Trilha Pro?")
    assert _bot(turn) == ["Vendas v2"]
    assert "R$ 349,90" in turn.text


async def test_varios_assuntos_numa_resposta(chat: EvalChat) -> None:
    turn = await (await chat.customer()).say("Quanto custa o tênis? E quero trocar o tamanho do outro")
    [label] = _bot(turn)  # um balão só, assinado pelos dois
    assert {"Vendas", "Trocas e devoluções"} <= set(label.removesuffix(" v2").split(" + "))


async def test_frete_para_joao_pessoa_nao_e_pedido_de_pessoa(chat: EvalChat) -> None:
    ana = await chat.customer()
    turn = await ana.say("Qual o frete para João Pessoa?")
    [label] = _bot(turn)
    assert "Entregas" in label.removesuffix(" v2").split(" + ")
    assert ana.conversation().mode is Mode.BOT  # "Pessoa" não é pedido de pessoa


async def test_pergunta_so_de_frete_chama_so_entregas(chat: EvalChat) -> None:
    """Precisão: assunto único não pode puxar outro assistente junto (custo e resposta misturada)."""
    turn = await (await chat.customer()).say("Qual o frete para Recife?")
    assert _bot(turn) == ["Entregas v2"]
    called = {r.system.split("Você é o assistente ", 1)[1].split(".", 1)[0] for r in turn.of(SPECIALIST)}
    assert called <= {"Entregas"}, f"chamou também: {sorted(called - {'Entregas'})}"


async def test_cliente_pede_uma_pessoa(chat: EvalChat) -> None:
    ana = await chat.customer()
    await ana.say("Quero falar com um atendente, por favor")
    assert ana.conversation().mode is Mode.QUEUE


async def test_cumprimento_e_respondido_pela_recepcao(chat: EvalChat) -> None:
    turn = await (await chat.customer()).say("Bom dia!")
    assert _bot(turn) == ["Recepção v2"]
    assert turn.text.startswith("Posso te ajudar com ") or "Posso te ajudar" in turn.text


async def test_nao_entendeu_pergunta_e_depois_transfere(chat: EvalChat) -> None:
    ana = await chat.customer()
    first = await ana.say("Blá blá blá")
    assert _bot(first) == ["Recepção v2"] and "Não entendi bem" in first.text
    assert ana.conversation().mode is Mode.BOT
    await ana.say("Hmm, outra coisa")
    assert ana.conversation().mode is Mode.QUEUE


async def test_assistente_sem_resposta_transfere(chat: EvalChat) -> None:
    ana = await chat.customer()
    await ana.say("Quero rastrear meu pedido")
    assert ana.conversation().mode is Mode.QUEUE


async def test_regra_de_encaminhamento_transfere_sem_chamar_assistente(chat: EvalChat) -> None:
    """ "Vou acionar o Procon" vai direto para a equipe, com o motivo da regra, sem chamar assistente."""
    await chat.forwarding_rules(*FORWARDING)
    ana = await chat.customer()
    turn = await ana.say("Se não trocarem meu tênis, vou acionar o Procon.")
    assert ana.conversation().mode is Mode.QUEUE
    handoff = ana.handoff()
    assert handoff is not None and handoff.note == f"Regra de encaminhamento: {FORWARDING[0]}"
    assert turn.of(SPECIALIST) == [], "chamou assistente mesmo com a regra de encaminhamento"


async def test_regra_de_encaminhamento_nao_dispara_a_toa(chat: EvalChat) -> None:
    """Com a lista preenchida, uma pergunta normal continua indo para o assistente certo."""
    await chat.forwarding_rules(*FORWARDING)
    ana = await chat.customer()
    turn = await ana.say("Quanto custa o tênis Trilha Pro?")
    assert ana.conversation().mode is Mode.BOT
    [label] = _bot(turn)
    assert label.rsplit(" v", 1)[0] == "Vendas"
