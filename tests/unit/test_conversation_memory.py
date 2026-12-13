"""Memória da conversa (fatia 2.1, passo 3): estado estruturado e regras de encaminhamento.

Cobre as regras do estado (o valor novo substitui o antigo e a correção fica registrada; promessas sem
repetir; pedido por regra), a gravação pelo chat (cifra no banco é do adaptador; aqui, o que é
guardado e o que vai ao agente: pedido só como marcador), o estado nos prompts e as regras de
encaminhamento da Recepção (transfere sem chamar assistente).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from assessoria.modules.agents.application.playbook import (
    CONTEXT_HEADER,
    RULE_MATCH_TEXT,
    STATE_HEADER,
    Answer,
    Route,
    compose_request,
    decide,
    parse_route,
    review_request,
    router_request,
    search_query_request,
    specialist_request,
    state_text,
)
from assessoria.modules.agents.application.ports import Team, TeamMember, Turn, TurnLine
from assessoria.modules.agents.application.service import SimulatorVersion
from assessoria.modules.agents.domain.models import HandoffKind, Outcome
from assessoria.modules.conversations.adapters.outbound.agents_runtime import PublishedAgentsRuntime
from assessoria.modules.conversations.adapters.outbound.persistence.sqlalchemy import state_from_json, state_to_json
from assessoria.modules.conversations.application.customer_chat import CustomerChatService
from assessoria.modules.conversations.application.ports import AgentInput, AgentReply
from assessoria.modules.conversations.domain.models import ChatSettings, HandoffReason
from assessoria.scripts.seed import AURORA_ROUTER, VENDAS
from assessoria.shared.domain.errors import InvalidInput
from assessoria.shared.domain.llm import LlmRequest, LlmResult
from assessoria.shared.domain.memory import (
    EMPTY_STATE,
    MAX_COMMITMENTS,
    CartItem,
    Commitment,
    CommitmentKind,
    ConversationState,
    Correction,
    Product,
    StateUpdate,
    Topic,
    apply,
    masked,
    record_done,
    with_order,
)
from assessoria.shared.infrastructure.privacy.redactor import RegexPiiRedactor
from tests.fakes import (
    ConversationStore,
    FixedClock,
    MemoryConversationUnitOfWork,
    ScriptedAgent,
    SequentialTokens,
    brain,
)

from .test_agents import Env, actor

AT = datetime(2026, 12, 5, 12, tzinfo=UTC)
LATER = AT + timedelta(minutes=5)
TRILHA = Product("Trilha Pro", (("cor", "grafite"), ("tamanho", "42")))
RULES = ("O cliente menciona Procon, advogado ou processo na justiça", "Problema de saúde como alergia")


# ---------- regras do estado ----------


def test_produto_e_variacoes_entram_e_a_troca_vira_correcao() -> None:
    state = apply(None, StateUpdate(topic=Topic("a_vendas", "Vendas"), product=TRILHA), AT)
    assert (state.topic, state.product, state.updated_at) == (Topic("a_vendas", "Vendas"), TRILHA, AT)

    # Mesmo produto (sem diferença de maiúsculas): a variação nova substitui e a troca fica registrada.
    state = apply(state, StateUpdate(product=Product("trilha pro", (("Tamanho", "41"),))), LATER)
    assert state.product == Product("Trilha Pro", (("cor", "grafite"), ("tamanho", "41")))
    assert state.corrections == (Correction("tamanho", "42", "41", LATER),)
    assert state.topic == Topic("a_vendas", "Vendas")  # sem assunto novo, fica o de antes

    # Produto diferente substitui o anterior inteiro.
    state = apply(state, StateUpdate(product=Product("Bota Serra")), LATER)
    assert state.product == Product("Bota Serra")


def test_correcao_explicita_troca_o_valor_sem_registrar_duas_vezes() -> None:
    state = apply(None, StateUpdate(product=TRILHA), AT)
    # A Recepção pode mandar a variação nova e a correção juntas: entra uma correção só.
    both = StateUpdate(product=Product("Trilha Pro", (("tamanho", "41"),)), corrections=(("tamanho", "41"),))
    state = apply(state, both, LATER)
    assert [(c.field, c.old, c.new) for c in state.corrections] == [("tamanho", "42", "41")]

    state = apply(state, StateUpdate(corrections=(("cor", "azul"), ("produto", "Trilha Lite"), (" ", "x"))), LATER)
    assert state.product == Product("Trilha Lite", (("cor", "azul"), ("tamanho", "41")))
    assert [(c.field, c.old, c.new) for c in state.corrections][1:] == [
        ("cor", "grafite", "azul"),
        ("produto", "Trilha Pro", "Trilha Lite"),
    ]


def test_correcao_sem_produto_fica_registrada() -> None:
    state = apply(None, StateUpdate(corrections=(("endereço", "Rua B"), ("produto", "Bota Serra"))), AT)
    assert state.product == Product("Bota Serra")
    assert [(c.field, c.old, c.new) for c in state.corrections] == [
        ("endereço", "", "Rua B"),
        ("produto", "", "Bota Serra"),
    ]
    # Variação nova de um produto que já existe não é correção (não tinha valor antes).
    state = apply(state, StateUpdate(corrections=(("tamanho", "40"),)), LATER)
    assert state.product == Product("Bota Serra", (("tamanho", "40"),))
    assert state.corrections[-1] == Correction("tamanho", "", "40", LATER)


def test_produto_sem_nome_e_variacao_vazia_nao_entram() -> None:
    assert apply(None, StateUpdate(product=Product("  ", (("cor", "azul"),))), AT) == EMPTY_STATE
    state = apply(None, StateUpdate(product=Product("Trilha Pro", (("cor", " "), ("", "x"), ("tamanho", "42")))), AT)
    assert state.product == Product("Trilha Pro", (("tamanho", "42"),))


def test_promessas_sem_repetir_e_com_limite() -> None:
    update = StateUpdate(promises=("Confirmar o prazo", "confirmar o prazo", " "), by="Entregas")
    state = apply(None, update, AT)
    assert state.commitments == (Commitment(CommitmentKind.PROMISED, "Confirmar o prazo", "Entregas", AT),)
    many = StateUpdate(promises=tuple(f"promessa {n}" for n in range(MAX_COMMITMENTS + 5)), by="Vendas")
    state = apply(state, many, LATER)
    assert len(state.commitments) == MAX_COMMITMENTS and state.commitments[-1].what == f"promessa {MAX_COMMITMENTS + 4}"


def test_nada_novo_nao_muda_a_hora() -> None:
    state = apply(None, StateUpdate(product=TRILHA), AT)
    assert apply(state, StateUpdate(), LATER) is not None
    assert apply(state, StateUpdate(), LATER).updated_at == AT
    assert apply(state, StateUpdate(product=TRILHA), LATER).updated_at == AT


def test_feito_pelo_sistema_e_pedido_entram_por_regra() -> None:
    state = record_done(None, "passou a conversa para a equipe", AT)
    assert state.commitments == (Commitment(CommitmentKind.DONE, "passou a conversa para a equipe", "sistema", AT),)

    state = with_order(state, "784512", AT)
    assert state.order == "784512" and not state.corrections
    assert with_order(state, "784512", LATER) is state
    # Pedido novo substitui; a correção registra só o mascarado (o número fica no campo).
    state = with_order(state, "990011", LATER)
    assert state.order == "990011"
    assert state.corrections == (Correction("pedido", "•••512", "•••011", LATER),)
    assert masked("784512") == "•••512"


def test_textos_para_redigir_e_restaurar() -> None:
    state = ConversationState(
        product=TRILHA,
        order="784512",
        commitments=(Commitment(CommitmentKind.PROMISED, "ligar", "Vendas", AT),),
        corrections=(Correction("tamanho", "42", "41", AT),),
        summary="resumo",
    )
    assert state.texts() == ("Trilha Pro", "grafite", "42", "ligar", "42", "41", "resumo")
    upper = state.with_texts([t.upper() for t in state.texts()])
    assert upper.product == Product("TRILHA PRO", (("cor", "GRAFITE"), ("tamanho", "42")))
    assert (upper.commitments[0].what, upper.corrections[0].new, upper.summary, upper.order) == (
        "LIGAR",
        "41",
        "RESUMO",
        "784512",
    )
    update = StateUpdate(product=TRILHA, corrections=(("tamanho", "41"),), promises=("ligar",))
    assert update.texts() == ("Trilha Pro", "grafite", "42", "41", "ligar")
    assert update.map(str.upper) == StateUpdate(
        product=Product("TRILHA PRO", (("cor", "GRAFITE"), ("tamanho", "42"))),
        corrections=(("tamanho", "41"),),
        promises=("LIGAR",),
    )
    assert EMPTY_STATE.empty and not state.empty


def test_estado_vai_e_volta_do_json_do_banco() -> None:
    state = ConversationState(
        topic=Topic("a_vendas", "Vendas"),
        product=TRILHA,
        order="784512",
        cart=(CartItem("Trilha Pro", (("tamanho", "41"),), 1),),
        commitments=(Commitment(CommitmentKind.DONE, "transferiu", "sistema", AT),),
        corrections=(Correction("tamanho", "42", "41", AT),),
        summary="resumo",
        summarized_until="m_1",
        updated_at=AT,
    )
    assert state_from_json(state_to_json(state)) == state
    assert state_from_json(state_to_json(EMPTY_STATE)) == EMPTY_STATE


# ---------- estado nos prompts ----------


def test_estado_no_prompt_depois_do_historico() -> None:
    state = ConversationState(
        topic=Topic("a_vendas", "Vendas"),
        product=TRILHA,
        order="[PEDIDO_1]",
        cart=(CartItem("Trilha Pro", (("tamanho", "41"),), 2), CartItem("Meia", (), 1)),
        commitments=(
            Commitment(CommitmentKind.PROMISED, "confirmar o prazo", "Entregas", AT),
            Commitment(CommitmentKind.DONE, "passou para a equipe", "sistema", AT),
        ),
        corrections=(Correction("cor", "", "azul", AT),),
        summary="o cliente quer trocar",
    )
    text = state_text(state)
    assert text.splitlines() == [
        STATE_HEADER,
        "- assunto atual: Vendas",
        "- produto: Trilha Pro (cor: grafite; tamanho: 42)",
        "- pedido do cliente: [PEDIDO_1]",
        "- carrinho: 2x Trilha Pro (tamanho: 41); 1x Meia",
        "- prometido (Entregas): confirmar o prazo",
        "- feito (sistema): passou para a equipe",
        "- o cliente corrigiu cor: (não tinha) → azul",
        "- resumo do começo da conversa: o cliente quer trocar",
    ]
    assert state_text(None) == "" and state_text(EMPTY_STATE) == ""
    assert "- carrinho: vazio" in state_text(ConversationState(product=TRILHA))

    team = Team(AURORA_ROUTER, (TeamMember("a_vendas", VENDAS),), 1)
    turn = Turn((TurnLine("customer", "oi"), TurnLine("assistant", "Olá")), "Quanto custa?", state)
    request = specialist_request(team, team.members[0], turn, [])
    # Ordem (regra 5): instruções fixas no system (com cache), histórico, estado no começo da mensagem de
    # contexto, depois os trechos, e a mensagem nova por último.
    assert STATE_HEADER not in request.system and request.cache_system == len(request.system)
    assert request.cache_messages == 2
    texts = [m.text for m in request.messages]
    assert texts[:2] == ["oi", "Olá"] and texts[-1] == "Quanto custa?"
    no_passages = "Nenhum trecho dos documentos da empresa foi encontrado para esta pergunta."
    assert texts[2] == f"{CONTEXT_HEADER}\n\n{text}\n\n{no_passages}"
    # A Recepção, a busca, a junta e a revisão seguem a mesma ordem, qualquer que seja o provedor.
    answer = Answer(team.members[0], "R$ 349,90.", answered=True, needs_human=False)
    for other in (
        router_request(team, turn),
        search_query_request(team, turn),
        compose_request(team, turn, [answer, answer]),
        review_request(team, turn, answer),
    ):
        assert STATE_HEADER not in other.system and other.cache_system == len(other.system)
        assert other.cache_messages == 2
        assert other.messages[2].text.startswith(f"{CONTEXT_HEADER}\n\n{STATE_HEADER}")


def test_prefixo_do_historico_nao_muda_quando_o_estado_muda() -> None:
    """Duas mensagens seguidas, com o estado mudando entre elas (produto, correção, promessa): o começo
    do pedido até o fim do histórico é idêntico, e é ele que os provedores reaproveitam do cache."""
    team = Team(AURORA_ROUTER, (TeamMember("a_vendas", VENDAS),), 1)
    history = (TurnLine("customer", "Quanto custa o Trilha Pro?"), TurnLine("assistant", "R$ 349,90."))
    before = ConversationState(product=TRILHA)
    after = apply(
        before,
        StateUpdate(corrections=(("tamanho", "41"),), promises=("confirmar o estoque",), by="Vendas"),
        AT,
    )
    assert state_text(before) != state_text(after)
    first = Turn(history, "Tem no 42?", before)
    second = Turn((*history, TurnLine("customer", "Tem no 42?"), TurnLine("assistant", "Tem sim.")), "No 41.", after)

    def prefix(request: LlmRequest) -> tuple[str, tuple[str, ...]]:
        return request.system[: request.cache_system], tuple(m.text for m in request.messages[: request.cache_messages])

    for build in (
        lambda t: router_request(team, t),
        lambda t: search_query_request(team, t),
        lambda t: specialist_request(team, team.members[0], t, []),
    ):
        one, two = build(first), build(second)
        system_one, history_one = prefix(one)
        system_two, history_two = prefix(two)
        # O system é o mesmo e o histórico da primeira é o começo do histórico da segunda.
        assert system_one == system_two == one.system == two.system
        assert history_two[: len(history_one)] == history_one
        assert all(STATE_HEADER not in text for text in history_two)


# ---------- regras de encaminhamento ----------


def test_regras_de_encaminhamento_validadas_no_dominio() -> None:
    def rules(*items: str) -> object:
        return replace(AURORA_ROUTER, handoff_rules=replace(AURORA_ROUTER.handoff_rules, always_human=items))

    ok = rules("  Menciona   Procon ", "", "Saúde").validated()  # type: ignore[attr-defined]
    assert ok.handoff_rules.always_human == ("Menciona Procon", "Saúde")
    for bad in (tuple(f"regra {n}" for n in range(11)), ("x" * 121,), ("Saúde", "SAÚDE")):
        with pytest.raises(InvalidInput):
            rules(*bad).validated()  # type: ignore[attr-defined]


def test_recepcao_so_recebe_a_lista_quando_ha_regras() -> None:
    team = Team(AURORA_ROUTER, (TeamMember("a_vendas", VENDAS),), 1)
    plain = router_request(team, Turn((), "oi"))
    assert "handoffRule" not in plain.schema["properties"] and "encaminhamento" not in plain.system  # type: ignore[index]
    with_rules = replace(AURORA_ROUTER, handoff_rules=replace(AURORA_ROUTER.handoff_rules, always_human=RULES))
    request = router_request(replace(team, router=with_rules), Turn((), "oi"))
    assert "1. O cliente menciona Procon" in request.system and "2. Problema de saúde" in request.system
    assert request.schema["properties"]["handoffRule"] == {"type": "integer"}  # type: ignore[index]
    # Regras de conduta não vão para a Recepção: elas ficam com os assistentes, a junta e a revisão.
    assert AURORA_ROUTER.guidelines not in request.system


@pytest.mark.parametrize(("number", "rule"), [(1, RULES[0]), (2, RULES[1]), (0, None), (3, None), (True, None)])
def test_le_a_regra_que_bateu(number: object, rule: str | None) -> None:
    router = replace(AURORA_ROUTER, handoff_rules=replace(AURORA_ROUTER.handoff_rules, always_human=RULES))
    team = Team(router, (TeamMember("a_vendas", VENDAS),), 1)
    route = parse_route(team, {"intents": [], "handoffRule": number, "product": {"name": "Trilha Pro", "variants": []}})
    assert route.rule == rule
    assert route.memory.product == Product("Trilha Pro")


def test_regra_que_bate_transfere_pela_recepcao() -> None:
    team = Team(AURORA_ROUTER, (TeamMember("a_vendas", VENDAS),), 1)
    result = decide(team, Turn((), "vou no Procon"), Route((), customer_wants_human=True, rule=RULES[0]), [])
    assert (result.outcome, result.handoff) == (Outcome.HANDOFF, HandoffKind.RULE_MATCH)
    assert result.handoff_label == f"Regra de encaminhamento: {RULES[0]}"
    assert [p.text for p in result.parts] == [RULE_MATCH_TEXT]


async def test_no_grafo_a_regra_nao_chama_assistente_e_vira_transbordo_na_conversa() -> None:
    env = await Env().seeded()
    router = replace(AURORA_ROUTER, handoff_rules=replace(AURORA_ROUTER.handoff_rules, always_human=RULES))
    await env.service.save_router(actor(), router)
    result = await env.ask("Vou acionar o Procon amanhã")
    assert result.handoff is HandoffKind.RULE_MATCH
    assert [ctx.stage.value for ctx, _ in env.model.calls] == ["router"]  # sem busca nas bases: o seed não tem

    await env.service.publish(actor())
    runtime = PublishedAgentsRuntime(env.service)
    reply = await runtime.reply(AgentInput("c_aurora", "c_1", (), "Vou acionar o Procon amanhã", EMPTY_STATE))
    assert reply.handoff_reason is HandoffReason.RULE
    assert reply.handoff_note == f"Regra de encaminhamento: {RULES[0]}"
    # A resposta aponta para o atendimento gravado, para o raio-x da conversa (decisão 0023).
    assert reply.run_id == env.store.runs[-1].id and env.store.runs[-1].conversation_id == "c_1"


async def test_salvar_sem_a_lista_mantem_as_regras_salvas() -> None:
    env = await Env().seeded()
    router = replace(AURORA_ROUTER, handoff_rules=replace(AURORA_ROUTER.handoff_rules, always_human=RULES))
    await env.service.save_router(actor(), router)
    view = await env.service.save_router(
        actor(), replace(AURORA_ROUTER, max_intents_per_message=1), keep_always_human=True
    )
    assert view.router.handoff_rules.always_human == RULES and view.router.max_intents_per_message == 1


# ---------- o que a execução aprende ----------


async def test_execucao_devolve_produto_assunto_e_promessas() -> None:
    def promising(model_id: str, request: LlmRequest) -> LlmResult:
        result = brain(model_id, request)
        if result.data is not None and "promises" in result.data and result.data.get("answered"):
            data = {**result.data, "promises": ["avisar quando chegar o 41"]}
            return replace(result, data=data)
        return result

    env = await Env().seeded()
    env.model.respond = promising
    result = await env.ask("Quanto custa o tênis Trilha Pro na cor azul?")
    memory = result.memory
    assert memory.topic is not None and memory.topic.label == "Vendas"
    assert memory.product == Product("Trilha Pro", (("cor", "azul"),))
    assert (memory.promises, memory.by) == (("avisar quando chegar o 41",), "Vendas")

    # Resposta que não foi enviada (não achou nada) não promete nada para o estado.
    env.model.respond = brain
    missed = await env.ask("Vocês vendem guarda-chuva?", version=SimulatorVersion.DRAFT)
    assert missed.memory.promises == ()


@pytest.mark.parametrize(
    ("review", "promises"),
    [
        # A revisão reescreveu e devolveu as promessas da resposta nova: valem essas.
        (
            {"verdict": "rewrite", "answer": "Sai por R$ 349,90.", "reason": "", "promises": ["ver o frete"]},
            ("ver o frete",),
        ),
        # Reescreveu e não devolveu promessas: as da resposta original são descartadas.
        ({"verdict": "rewrite", "answer": "Sai por R$ 349,90.", "reason": ""}, ()),
        # Não reescreveu: a resposta é a mesma, com as promessas dela.
        ({"verdict": "ok", "answer": "", "reason": ""}, ("avisar quando chegar o 41",)),
    ],
)
async def test_revisao_que_reescreve_atualiza_as_promessas(
    review: dict[str, object], promises: tuple[str, ...]
) -> None:
    def respond(model_id: str, request: LlmRequest) -> LlmResult:
        if "verdict" in (request.schema or {}).get("properties", {}):
            return LlmResult("{}", 1, 1, data=review)
        result = brain(model_id, request)
        if result.data is not None and "promises" in result.data and result.data.get("answered"):
            return replace(result, data={**result.data, "promises": ["avisar quando chegar o 41"]})
        return result

    env = await Env().seeded()
    env.model.respond = respond
    result = await env.ask("Quanto custa o tênis Trilha Pro?")
    assert result.memory.promises == promises


# ---------- gravação pelo chat ----------


def chat_service(agent: ScriptedAgent, chats: ConversationStore, clock: FixedClock) -> CustomerChatService:
    chats.chat_settings["c_aurora"] = ChatSettings("c_aurora", "Bidu", None, "wk", ())
    return CustomerChatService(
        lambda: MemoryConversationUnitOfWork(chats), agent, RegexPiiRedactor(), SequentialTokens(), clock, timedelta(1)
    )


async def test_chat_guarda_o_estado_com_valores_reais_e_manda_so_marcador() -> None:
    chats, clock = ConversationStore(), FixedClock()
    update = StateUpdate(
        topic=Topic("a_entregas", "Entregas"),
        product=Product("Trilha Pro", (("tamanho", "41"),)),
        promises=("conferir a entrega do pedido [PEDIDO_1]",),
        by="Entregas",
    )
    agent = ScriptedAgent(AgentReply("Vou conferir o pedido [PEDIDO_1].", "Entregas v1", state_update=update))
    service = chat_service(agent, chats, clock)
    token = (await service.start_widget("wk", "Ana")).token

    created = await service.widget_message("wk", token, "Meu pedido é o 784512, cadê?")
    assert created[-1].text == "Vou conferir o pedido 784512."
    first = agent.inputs[0]
    assert first.text == "Meu pedido é o [PEDIDO_1], cadê?"
    assert first.state is not None and first.state.order == "[PEDIDO_1]"

    [state] = chats.states.values()
    assert state.order == "784512"
    assert state.product == Product("Trilha Pro", (("tamanho", "41"),))
    assert state.commitments[0].what == "conferir a entrega do pedido 784512"

    # Na próxima mensagem, o estado vai redigido com o mesmo mapa do histórico: nada do número.
    await service.widget_message("wk", token, "E aí?")
    second = agent.inputs[1]
    assert second.state is not None and second.state.order == "[PEDIDO_1]"
    assert second.state.commitments[0].what == "conferir a entrega do pedido [PEDIDO_1]"
    received = "\n".join([second.text, *(m.text for m in second.history), *second.state.texts()])
    assert "784512" not in received


async def test_transbordo_entra_no_estado_como_acao_feita() -> None:
    chats, clock = ConversationStore(), FixedClock()
    reply = AgentReply(
        "Vou te passar para a equipe.",
        "Recepção v1",
        handoff_reason=HandoffReason.OTHER,
        handoff_note="Regra de encaminhamento: Procon",
    )
    service = chat_service(ScriptedAgent(reply), chats, clock)
    token = (await service.start_widget("wk", "Ana")).token
    await service.widget_message("wk", token, "Vou no Procon")
    [state] = chats.states.values()
    assert [(c.kind, c.what, c.by) for c in state.commitments] == [
        (CommitmentKind.DONE, "passou a conversa para a equipe (Regra de encaminhamento: Procon)", "sistema")
    ]


async def test_sem_nada_novo_o_chat_nao_grava_estado() -> None:
    chats, clock = ConversationStore(), FixedClock()
    service = chat_service(ScriptedAgent(AgentReply("Oi!", "Recepção v1")), chats, clock)
    token = (await service.start_widget("wk", "Ana")).token
    await service.widget_message("wk", token, "oi")
    assert chats.states == {}
