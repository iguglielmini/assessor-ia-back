"""Versões dos agentes (decisão 0022): excluir, descartar o rascunho, histórico e restaurar.

Partida (seed): versão 1 no ar com Vendas e Trocas; no rascunho, Trocas alterado e Entregas novo.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from assessoria.modules.agents.application.service import SimulatorVersion
from assessoria.modules.agents.domain.models import PublishState
from assessoria.scripts.seed import TROCAS, VENDAS
from assessoria.shared.domain.errors import Conflict, Forbidden, InvalidInput, NotFound
from assessoria.shared.domain.permissions import Role

from .test_agents import OTHER, Env, actor


def states(view: object) -> dict[str, PublishState]:
    return {s.specialist.id: s.state for s in view.specialists}  # type: ignore[attr-defined]


@pytest.fixture
async def env() -> Env:
    return await Env().seeded()


# ---------- excluir ----------


async def test_excluir_nunca_publicado_some_na_hora(env: Env) -> None:
    view = await env.service.remove_specialist(actor(), "a_entregas")
    assert "a_entregas" not in states(view)
    assert "a_entregas" not in env.store.specialists


async def test_excluir_publicado_espera_a_proxima_publicacao(env: Env) -> None:
    view = await env.service.remove_specialist(actor(), "a_vendas")
    assert states(view)["a_vendas"] is PublishState.REMOVED
    assert view.pending_changes == 3  # Trocas alterado, Entregas novo e Vendas removido

    # Até publicar, o atendimento segue com Vendas; o rascunho do simulador já não tem.
    live = await env.service.answer("c_aurora", "conv", (), "Quanto custa o tênis?")
    assert live.label.startswith("Vendas")
    draft = await env.service.test(actor(Role.AGENT), SimulatorVersion.DRAFT, (), "Quanto custa o tênis?")
    assert all(p.agent_name != "Vendas" for p in draft.result.parts)

    # Marcado para remoção não se edita, e o nome fica livre para outro.
    with pytest.raises(Conflict) as removed:
        await env.service.save_specialist(actor(), "a_vendas", VENDAS)
    assert removed.value.code == "agent_removed"

    published = await env.service.publish(actor())
    assert "a_vendas" not in states(published)
    assert "a_vendas" not in env.store.specialists
    latest = env.store.publications[-1]
    assert latest.version == 2 and latest.specialist("a_vendas") is None
    # A versão 1 continua com ele: o histórico não muda.
    assert env.store.publications[0].specialist("a_vendas") == VENDAS


async def test_desfazer_a_remocao(env: Env) -> None:
    await env.service.remove_specialist(actor(), "a_vendas")
    view = await env.service.keep_specialist(actor(), "a_vendas")
    assert states(view)["a_vendas"] is PublishState.PUBLISHED

    # Outro assistente ocupou o nome enquanto Vendas estava marcado: desfazer avisa.
    await env.service.remove_specialist(actor(), "a_vendas")
    await env.service.create_specialist(actor(), replace(VENDAS, intent="Outro assistente de vendas, mais novo."))
    with pytest.raises(Conflict) as taken:
        await env.service.keep_specialist(actor(), "a_vendas")
    assert taken.value.code == "agent_exists"


async def test_nao_exclui_o_unico_ativo_nem_de_outra_empresa(env: Env) -> None:
    await env.service.remove_specialist(actor(), "a_entregas")
    await env.service.remove_specialist(actor(), "a_trocas")
    with pytest.raises(InvalidInput) as last:
        await env.service.remove_specialist(actor(), "a_vendas")
    assert last.value.code == "last_active_agent"
    with pytest.raises(NotFound):
        await env.service.remove_specialist(actor(company=OTHER), "a_vendas")
    with pytest.raises(Forbidden):
        await env.service.remove_specialist(actor(Role.AGENT), "a_vendas")


# ---------- descartar ----------


async def test_descartar_volta_tudo_ao_que_esta_no_ar(env: Env) -> None:
    await env.service.remove_specialist(actor(), "a_vendas")
    view = await env.service.discard_changes(actor())
    assert states(view) == {"a_vendas": PublishState.PUBLISHED, "a_trocas": PublishState.PUBLISHED}
    assert view.pending_changes == 0
    assert env.store.specialists["a_trocas"].draft == TROCAS

    with pytest.raises(Conflict) as never:
        await Env().service.discard_changes(actor())
    assert never.value.code == "not_published"


# ---------- histórico e restaurar ----------


async def test_historico_com_o_que_cada_versao_mudou(env: Env) -> None:
    env.clock.advance(minutes=5)
    await env.service.publish(actor())  # v2: Trocas alterado, Entregas novo
    await env.service.remove_specialist(actor(), "a_entregas")
    env.clock.advance(minutes=5)
    await env.service.publish(actor())  # v3: Entregas removido

    history = await env.service.versions(actor())
    assert [v.version for v in history] == [3, 2, 1]
    assert [v.current for v in history] == [True, False, False]
    v3, v2, v1 = (v.changes for v in history)
    assert (v3.added, v3.changed, v3.removed, v3.router_changed) == ((), (), ("Entregas",), False)
    assert (v2.added, v2.changed, v2.removed) == (("Entregas",), (TROCAS.name,), ())
    assert v1.added == (VENDAS.name, TROCAS.name) and v1.router_changed
    assert history[0].published_at > history[1].published_at

    one = await env.service.version(actor(), 1)
    assert [s.id for s in one.specialists] == ["a_vendas", "a_trocas"]
    with pytest.raises(NotFound) as missing:
        await env.service.version(actor(), 9)
    assert missing.value.code == "version_not_found"
    with pytest.raises(NotFound):
        await env.service.version(actor(company=OTHER), 1)


async def test_restaurar_carrega_no_rascunho_e_publicar_gera_versao_nova(env: Env) -> None:
    await env.service.publish(actor())  # v2 com Entregas e o Trocas novo
    await env.service.remove_specialist(actor(), "a_vendas")
    await env.service.publish(actor())  # v3 sem Vendas: a linha dele some

    view = await env.service.restore_version(actor(), 1)
    # Vendas volta (com o mesmo id), Trocas volta ao texto da v1, Entregas (no ar) fica marcado para sair.
    assert states(view) == {
        "a_trocas": PublishState.CHANGED,
        "a_entregas": PublishState.REMOVED,
        "a_vendas": PublishState.NEW,
    }
    assert env.store.specialists["a_trocas"].draft == TROCAS
    # Nada muda no atendimento antes de publicar.
    assert env.store.publications[-1].version == 3

    published = await env.service.publish(actor())
    assert published.published_version == 4
    v4 = env.store.publications[-1]
    assert {s.id: s.draft for s in v4.specialists} == {"a_vendas": VENDAS, "a_trocas": TROCAS}
    assert [p.version for p in env.store.publications] == [1, 2, 3, 4]  # o histórico nunca é reescrito


async def test_restaurar_apaga_rascunho_novo_que_nunca_foi_ao_ar(env: Env) -> None:
    created = await env.service.create_specialist(
        actor(), replace(VENDAS, name="Pós-venda", intent="Dúvidas depois da compra, nota e garantia.")
    )
    await env.service.restore_version(actor(), 1)
    assert created.specialist.id not in env.store.specialists
    assert "a_entregas" not in env.store.specialists


async def test_publicacao_simultanea_tem_erro_claro(env: Env) -> None:
    async with env.uow() as uow:
        latest = await uow.publications.latest("c_aurora")
        assert latest is not None
        clash = replace(latest, published_at=latest.published_at + timedelta(minutes=1))
        with pytest.raises(Conflict) as twice:
            await uow.publications.add(clash)
    assert twice.value.code == "publish_conflict"
