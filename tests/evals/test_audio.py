"""Áudio do cliente pelo atendimento inteiro (decisão 0018): Telegram → download → transcrição no
`ModelGateway` (etapa Áudio) → o mesmo atendimento de uma mensagem escrita.

Com o modelo falso, a transcrição é combinada pelo caso; o que se mede é o caminho: o texto falado chega à
recepção e aos assistentes como uma mensagem escrita, o dado pessoal falado chega mascarado, e, sem
transcrição, nenhum agente é chamado.
"""

from __future__ import annotations

from assessoria.modules.conversations.domain.models import AUDIO_REPLIES, AudioProblem, Author

from .harness import ROUTER, EvalChat

CPF = "529.982.247-25"


async def test_audio_com_pergunta_simples(chat: EvalChat) -> None:
    turn = await chat.speak("900001", "Quanto custa o tênis Trilha Pro?")
    assert [model for model, _ in chat.llm.heard] == ["gpt-transcribe"]
    assert "Quanto custa o tênis Trilha Pro?" in turn.received(ROUTER)
    assert "R$ 349,90" in turn.text
    customer = [m for m in turn.replies if m.author is Author.CUSTOMER]
    assert [m.transcribed for m in customer] == [True]


async def test_cpf_falado_chega_mascarado(chat: EvalChat) -> None:
    turn = await chat.speak("900002", f"Meu CPF é {CPF}, quero saber do meu pedido")
    assert turn.requests, "a transcrição deveria ter ido para a recepção"
    assert CPF not in turn.received() and "52998224725" not in turn.received()
    assert "[CPF_1]" in turn.received(ROUTER)


async def test_audio_longo_demais_nao_e_transcrito(chat: EvalChat) -> None:
    turn = await chat.speak("900003", "isto não deveria ser ouvido", seconds=200)
    assert chat.llm.heard == [] and turn.requests == ()
    assert AUDIO_REPLIES[AudioProblem.TOO_LONG] in turn.text


async def test_falha_na_transcricao_pede_texto_sem_chamar_o_agente(chat: EvalChat) -> None:
    chat.llm.failing["gpt-transcribe"] = "timeout"  # o reserva (Gemini) não tem chave nesta empresa
    turn = await chat.speak("900004", "Quero trocar o tamanho")
    assert turn.requests == ()
    assert AUDIO_REPLIES[AudioProblem.FAILED] in turn.text
