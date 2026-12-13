"""Agentes: rascunho e publicação, e o grafo de verdade (LangGraph) com um modelo falso.

Cobre: um e vários assuntos, confiança mínima, pergunta de esclarecimento, transbordo depois de N
mal-entendidos, pedido de pessoa pela intenção (e "frete para João Pessoa" não é pedido), falta de
resposta, falha do modelo e a garantia de que o modelo nunca recebe dado pessoal.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from assessoria.modules.agents.adapters.outbound.langgraph_runtime import LangGraphOrchestrator
from assessoria.modules.agents.application.playbook import ASK_PREFIX, Playbook, is_pure_social, misses_in_a_row
from assessoria.modules.agents.application.ports import Turn, TurnLine
from assessoria.modules.agents.application.service import AgentsService, SimulatorVersion
from assessoria.modules.agents.domain.models import (
    Fallback,
    HandoffKind,
    HandoffRules,
    Outcome,
    PublishState,
    SpecialistDraft,
)
from assessoria.modules.identity.domain.models import Actor, Company, User
from assessoria.scripts.seed import AURORA_ROUTER, ENTREGAS, VENDAS, seed_agents
from assessoria.shared.domain.errors import Conflict, Forbidden, InvalidInput, NotFound
from assessoria.shared.domain.llm import Stage
from assessoria.shared.domain.permissions import Role
from assessoria.shared.infrastructure.privacy.redactor import RegexPiiRedactor
from tests.fakes import AgentsStore, FixedClock, MemoryAgentsUnitOfWork, ScriptedModel

AURORA = Company("c_aurora", "Aurora Calçados", "varejo", "America/Sao_Paulo")
OTHER = Company("c_outra", "Outra", "varejo", "America/Sao_Paulo")
CPF = "529.982.247-25"


def actor(role: Role = Role.MANAGER, company: Company = AURORA) -> Actor:
    created = datetime(2026, 1, 1, tzinfo=UTC)
    user = User("u_1", company.id, "Marina Souza", "m@x.com", role, "h", False, True, created)
    return Actor.of(user, company)


class Env:
    def __init__(self) -> None:
        self.store = AgentsStore()
        self.clock = FixedClock()
        self.model = ScriptedModel()
        orchestrator = LangGraphOrchestrator(Playbook(self.model))
        self.service = AgentsService(self.uow, orchestrator, RegexPiiRedactor(), self.clock)

    def uow(self) -> MemoryAgentsUnitOfWork:
        return MemoryAgentsUnitOfWork(self.store)

    async def seeded(self) -> Env:
        await seed_agents(self.uow, self.clock.now())
        return self

    async def router(self, **changes: object) -> None:
        await self.service.save_router(actor(), replace(AURORA_ROUTER, **changes))  # type: ignore[arg-type]

    async def ask(
        self, text: str, history: tuple[TurnLine, ...] = (), version: SimulatorVersion = SimulatorVersion.DRAFT
    ):
        return (await self.service.test(actor(Role.AGENT), version, history, text)).result


@pytest.fixture
async def env() -> Env:
    return await Env().seeded()


# ---------- configuração e publicação ----------


async def test_configuracao_com_estado_de_cada_item(env: Env) -> None:
    view = await env.service.config(actor())
    assert view.router_state is PublishState.PUBLISHED
    states = {s.specialist.id: s.state for s in view.specialists}
    assert states == {
        "a_vendas": PublishState.PUBLISHED,
        "a_trocas": PublishState.CHANGED,
        "a_entregas": PublishState.NEW,
    }
    assert (view.published_version, view.published_by, view.pending_changes) == (1, "Marina Souza", 2)

    empty = await Env().service.config(actor())
    assert (empty.published_version, empty.published_at, empty.specialists) == (0, None, [])
    assert empty.router_state is PublishState.NEW


async def test_so_quem_gerencia_configura_mas_todos_testam(env: Env) -> None:
    with pytest.raises(Forbidden):
        await env.service.config(actor(Role.AGENT))
    with pytest.raises(Forbidden):
        await env.service.publish(actor(Role.AGENT))
    assert (await env.ask("Quanto custa o tênis?")).outcome is Outcome.ANSWERED


async def test_salvar_roteador_valida_e_muda_o_estado(env: Env) -> None:
    view = await env.service.save_router(actor(), replace(AURORA_ROUTER, guidelines="  Seja breve e gentil.  "))
    assert view.router.guidelines == "Seja breve e gentil." and view.router_state is PublishState.CHANGED
    rules = AURORA_ROUTER.handoff_rules
    for bad in (
        replace(AURORA_ROUTER, guidelines="curta"),
        replace(AURORA_ROUTER, guidelines="x" * 6001),
        replace(AURORA_ROUTER, confidence_threshold=0.2),
        replace(AURORA_ROUTER, max_intents_per_message=4),
        replace(AURORA_ROUTER, handoff_rules=replace(rules, misunderstandings=6)),
    ):
        with pytest.raises(InvalidInput):
            await env.service.save_router(actor(), bad)


async def test_criar_e_salvar_especialista(env: Env) -> None:
    draft = SpecialistDraft(
        "  Pós-venda ",
        "Dúvidas depois da compra, como nota fiscal e garantia.",
        (" Cadê minha nota? ", "", "Tem garantia?"),
        "Explique como pedir a nota fiscal e a garantia, sem inventar prazos.",
        ("b_manual", "b_manual"),
        True,
        True,
    )
    created = await env.service.create_specialist(actor(), draft)
    assert created.state is PublishState.NEW
    saved = created.specialist.draft
    assert saved.name == "Pós-venda" and saved.examples == ("Cadê minha nota?", "Tem garantia?")
    assert saved.base_ids == ("b_manual",)

    with pytest.raises(Conflict) as exists:
        await env.service.create_specialist(actor(), replace(draft, name="VENDAS"))
    assert exists.value.code == "agent_exists"
    with pytest.raises(Conflict):
        await env.service.save_specialist(actor(), created.specialist.id, replace(draft, name="entregas"))

    for bad in (
        replace(draft, name="x"),
        replace(draft, intent="curta"),
        replace(draft, intent="x" * 301),
        replace(draft, instructions="curta"),
        replace(draft, instructions="x" * 4001),
        replace(draft, examples=tuple(f"frase {i}" for i in range(21))),
        replace(draft, base_ids=tuple(f"b_{i}" for i in range(21))),
    ):
        with pytest.raises(InvalidInput):
            await env.service.create_specialist(actor(), bad)

    # Voltar o rascunho de Trocas para o que está no ar deixa o item como publicado.
    view = await env.service.config(actor())
    trocas = next(s for s in view.specialists if s.specialist.id == "a_trocas")
    original = replace(trocas.specialist.draft, instructions=trocas.specialist.draft.instructions.split(" Seja")[0])
    assert (await env.service.save_specialist(actor(), "a_trocas", original)).state is PublishState.PUBLISHED

    with pytest.raises(NotFound):
        await env.service.save_specialist(actor(), "a_nada", draft)
    with pytest.raises(NotFound):
        await env.service.save_specialist(actor(company=OTHER), "a_vendas", draft)


async def test_publicar_coloca_tudo_no_ar_numa_versao_nova(env: Env) -> None:
    view = await env.service.publish(actor())
    assert view.published_version == 2 and view.pending_changes == 0
    assert view.published_at == env.clock.now()
    assert all(s.state is PublishState.PUBLISHED for s in view.specialists)

    alone = Env()
    await alone.service.create_specialist(actor(), replace(VENDAS, active=False))
    with pytest.raises(InvalidInput) as none_active:
        await alone.service.publish(actor())
    assert none_active.value.code == "no_active_agents"


# ---------- o grafo ----------


async def test_um_assunto(env: Env) -> None:
    result = await env.ask("Quanto custa o tênis Trilha Pro?")
    assert result.outcome is Outcome.ANSWERED and result.handoff is None
    [part] = result.parts
    assert (part.agent_id, part.agent_name, part.text) == (
        "a_vendas",
        "Vendas",
        "O Tênis Trilha Pro sai por R$ 349,90.",
    )
    vendas = next(i for i in result.intents if i.agent_id == "a_vendas")
    assert vendas.selected and vendas.confidence >= 0.6
    # Recepção, resposta de Vendas e a revisão das regras de conduta (ligada por padrão).
    assert [ctx.stage for ctx, _ in env.model.calls] == [Stage.ROUTER, Stage.SPECIALISTS, Stage.SPECIALISTS]
    assert env.model.calls[1][0].agent_id == "a_vendas"
    assert result.steps == 4


async def test_varios_assuntos_na_mesma_mensagem_e_limite(env: Env) -> None:
    text = "Quanto custa o tênis? E quero trocar o tamanho do outro"
    result = await env.ask(text)
    # Uma resposta só, assinada pelos dois, com o que cada um levantou.
    assert [p.agent_name for p in result.parts] == ["Vendas + Trocas e devoluções"]
    assert result.parts[0].agent_id is None
    assert "Sobre vendas:" in result.parts[0].text and "Sobre trocas e devoluções:" in result.parts[0].text
    assert {i.agent_id for i in result.intents if i.selected} == {"a_vendas", "a_trocas"}
    # Recepção, 2 levantamentos, a junta e uma revisão só (na resposta final), mais o guard.
    assert result.steps == 6 and result.outcome is Outcome.ANSWERED

    await env.router(max_intents_per_message=1)
    assert len((await env.ask(text)).parts) == 1


async def test_frete_para_joao_pessoa_nao_e_pedido_de_pessoa(env: Env) -> None:
    draft = await env.ask("Qual o frete para João Pessoa?")
    assert draft.outcome is Outcome.ANSWERED and draft.parts[0].agent_name == "Entregas"
    # No publicado, Entregas ainda não está no ar: a Recepção pergunta o assunto.
    published = await env.ask("Qual o frete para João Pessoa?", version=SimulatorVersion.PUBLISHED)
    assert published.outcome is Outcome.ASKED and published.parts[0].agent_name == "Recepção"


async def test_pergunta_e_depois_transfere_por_nao_entender(env: Env) -> None:
    first = await env.ask("Blá blá blá")
    assert first.outcome is Outcome.ASKED and first.parts[0].text.startswith(ASK_PREFIX)
    assert "vendas, trocas e devoluções, entregas" in first.parts[0].text
    history = (TurnLine("customer", "Blá blá blá"), TurnLine("assistant", first.parts[0].text))
    second = await env.ask("Hmm, outra coisa", history)
    assert second.outcome is Outcome.HANDOFF and second.handoff is HandoffKind.MISUNDERSTOOD
    assert second.handoff_label == "Não entendeu 2 vezes seguidas"

    await env.router(handoff_rules=replace(AURORA_ROUTER.handoff_rules, misunderstandings=0))
    assert (await env.ask("Hmm, outra coisa", history)).outcome is Outcome.ASKED

    await env.router(fallback=Fallback.HANDOFF)
    unclear = await env.ask("Blá blá blá")
    assert (unclear.handoff, unclear.handoff_label) == (HandoffKind.UNCLEAR, "Assunto não identificado")


def test_conta_as_perguntas_seguidas() -> None:
    ask = TurnLine("assistant", f"{ASK_PREFIX} Sobre qual assunto é?")
    other = TurnLine("assistant", "Temos o 42.")
    customer = TurnLine("customer", "hein?")
    assert misses_in_a_row(Turn((ask, customer, ask, customer), "x")) == 2
    assert misses_in_a_row(Turn((ask, customer, other, customer, ask, customer), "x")) == 1
    assert misses_in_a_row(Turn((), "x")) == 0


async def test_cliente_pede_uma_pessoa(env: Env) -> None:
    result = await env.ask("Quero falar com um atendente, por favor")
    assert (result.outcome, result.handoff) == (Outcome.HANDOFF, HandoffKind.CUSTOMER_ASKED)
    assert result.handoff_label == "Cliente pediu uma pessoa"
    assert [ctx.stage for ctx, _ in env.model.calls] == [Stage.ROUTER]  # nenhum especialista chamado

    await env.router(handoff_rules=replace(AURORA_ROUTER.handoff_rules, customer_asks=False))
    assert (await env.ask("Quero falar com um atendente")).handoff is not HandoffKind.CUSTOMER_ASKED


async def test_especialista_sem_resposta_ou_que_pede_a_equipe(env: Env) -> None:
    no_answer = await env.ask("Está em promoção?")
    assert (no_answer.handoff, no_answer.handoff_label) == (
        HandoffKind.NO_ANSWER,
        "Vendas não achou base para responder",
    )
    assert no_answer.parts[0].text == "Vou confirmar com a equipe."

    asked = await env.ask("Quero rastrear o pedido, quanto tempo demora para chegar?")
    assert (asked.handoff, asked.handoff_label) == (HandoffKind.SPECIALIST_ASKED, "Entregas pediu ajuda da equipe")

    # Sem permissão de transferir, o especialista só avisa que vai confirmar.
    await env.service.save_specialist(actor(), "a_vendas", replace(VENDAS, can_handoff=False))
    kept = await env.ask("Está em promoção?")
    assert kept.outcome is Outcome.ANSWERED and kept.handoff is None


async def test_falha_do_modelo(env: Env) -> None:
    env.model.unavailable = {Stage.ROUTER}
    result = await env.ask("Quanto custa?")
    assert (result.handoff, result.error) == (HandoffKind.TOOL_FAILURE, "model_unavailable")
    env.model.unavailable = {Stage.SPECIALISTS}
    assert (await env.ask("Quanto custa?")).handoff is HandoffKind.TOOL_FAILURE

    await env.router(handoff_rules=replace(AURORA_ROUTER.handoff_rules, tool_failure=False))
    retry = await env.ask("Quanto custa?")
    assert (retry.outcome, retry.handoff) == (Outcome.ASKED, None)
    assert "mandar de novo" in retry.parts[0].text


async def test_simulador_valida_a_entrada_e_exige_publicacao(env: Env) -> None:
    with pytest.raises(InvalidInput):
        await env.ask("   ")
    with pytest.raises(InvalidInput):
        await env.ask("x" * 4001)
    with pytest.raises(Conflict) as not_published:
        await Env().ask("Oi", version=SimulatorVersion.PUBLISHED)
    assert not_published.value.code == "not_published"
    # Rascunho sem nenhum especialista: a Recepção só pergunta, sem chamar o modelo.
    empty = Env()
    assert (await empty.ask("Oi")).outcome is Outcome.ASKED and empty.model.calls == []


async def test_modelo_nunca_recebe_dado_pessoal_e_a_resposta_volta_com_o_dado(env: Env) -> None:
    history = (TurnLine("customer", f"Meu CPF é {CPF} e meu e-mail ana@exemplo.com"),)
    result = await env.ask(f"Quanto custa? Confirma o CPF {CPF}", history)
    received = env.model.everything_received()
    assert CPF not in received and "ana@exemplo.com" not in received and "[CPF_1]" in received
    assert CPF in result.parts[0].text  # o marcador é desfeito dentro da API


async def test_cada_execucao_fica_registrada_sem_texto(env: Env) -> None:
    await env.ask(f"Quanto custa? Meu CPF é {CPF}")
    [run] = env.store.runs
    assert run.is_test and run.version is None and run.outcome is Outcome.ANSWERED
    assert run.intents[0].agent_id == "a_vendas" and run.steps == 4
    assert "custa" not in repr(run) and CPF not in repr(run)


async def test_resposta_do_atendimento_usa_a_versao_publicada(env: Env) -> None:
    answer = await env.service.answer("c_aurora", "c_1", [TurnLine("customer", "oi")], "Quanto custa o tênis?")
    assert answer.label == "Vendas v1" and answer.handoff is None
    assert answer.text == "O Tênis Trilha Pro sai por R$ 349,90."
    [run] = env.store.runs
    assert (run.conversation_id, run.version, run.is_test) == ("c_1", 1, False)
    assert env.model.calls[0][0].conversation_id == "c_1"

    asked = await env.service.answer("c_aurora", "c_1", [], "Blá blá")
    assert asked.label == "Recepção v1"

    nothing = await Env().service.answer("c_aurora", "c_1", [], "Oi")
    assert (nothing.handoff, nothing.handoff_label) == (HandoffKind.TOOL_FAILURE, "Nenhum agente no ar")


def test_regras_de_transbordo_padrao() -> None:
    assert ENTREGAS.can_handoff and HandoffRules(True, True, 2, True) == AURORA_ROUTER.handoff_rules


# ---------- cumprimento puro: sem busca nas bases ----------


@pytest.mark.parametrize(
    "text",
    [
        "Oi",
        "Bom dia!",
        "boa tarde, tudo bem?",
        "Olá, como vai você?",
        "e aí",
        "Muito obrigada!!",
        "valeu",
        "Tchau, até mais",
    ],
)
def test_cumprimento_puro(text: str) -> None:
    assert is_pure_social(text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "ok",
        "sim",
        "bom",  # sem nenhuma palavra de cumprimento
        "Oi, quanto custa o tênis?",
        "bom dia, meu pedido não chegou",
        "obrigado mas ainda não resolveu",
        "oi oi oi oi oi oi oi oi oi",  # comprido demais para ser só cumprimento
    ],
)
def test_nao_e_cumprimento_puro(text: str) -> None:
    assert not is_pure_social(text)
