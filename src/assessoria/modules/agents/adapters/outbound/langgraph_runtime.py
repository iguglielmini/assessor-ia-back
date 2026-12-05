"""O grafo do atendimento no LangGraph.

    START → router ─┬─ Send("specialist", …) × N (em paralelo) → combine ─┐
                    └────────────────────────────────────────────────────┴→ guard → END

- `router`: confiança de cada especialista ativo (saída estruturada), sabendo o trecho mais próximo
  da pergunta nas bases de cada um. Também extrai o que mudou no estado da conversa e confere as
  regras de encaminhamento; os nós seguintes já recebem o estado atualizado. Regra que bate vai
  direto para o `guard`, sem chamar especialista.
- `specialist`: um nó por intenção escolhida, rodando em paralelo (`Send`). Com um assunto só,
  responde ao cliente e, com a revisão ligada, revisa a resposta no mesmo nó. Com mais de um, faz
  só o levantamento nos documentos dele. As respostas se juntam em `answers` (`operator.add`).
- `combine`: com mais de um especialista, junta os levantamentos numa resposta única e revisa
  essa resposta (uma revisão só, em vez de uma por especialista).
- `guard`: monta as partes e aplica as regras de transbordo.

O que cada nó faz está no `Playbook` (camada de aplicação); aqui só fica a ligação.
"""

from __future__ import annotations

import operator
from dataclasses import replace
from typing import Annotated, Any, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from assessoria.modules.agents.application.playbook import Answer, Playbook, Route, decide
from assessoria.modules.agents.application.ports import RunContext, RunResult, Team, Turn
from assessoria.shared.domain.memory import apply


class _State(TypedDict, total=False):
    team: Team
    turn: Turn
    ctx: RunContext
    route: Route
    answers: Annotated[list[Answer], operator.add]
    combined: Answer | None
    result: RunResult


class _Task(TypedDict):
    team: Team
    turn: Turn
    ctx: RunContext
    route: Route
    agent_id: str


class LangGraphOrchestrator:
    def __init__(self, playbook: Playbook) -> None:
        self._playbook = playbook
        self._graph = self._build()

    async def run(self, team: Team, turn: Turn, ctx: RunContext) -> RunResult:
        state = await self._graph.ainvoke({"team": team, "turn": turn, "ctx": ctx, "answers": []})
        result: RunResult = state["result"]
        return result

    def _build(self) -> Any:
        playbook = self._playbook

        async def router(state: _State) -> dict[str, Any]:
            turn, ctx = state["turn"], state["ctx"]
            route = await playbook.route(state["team"], turn, ctx)
            if turn.state is not None and ctx.now is not None:
                # Quem responde já vê a correção desta mensagem ("na verdade é 41"). Quem grava é o
                # módulo de conversas, depois da resposta.
                turn = replace(turn, state=apply(turn.state, route.memory, ctx.now))
            return {"route": route, "turn": turn}

        def fan_out(state: _State) -> list[Send] | str:
            route = state["route"]
            if route.failed or route.rule is not None:
                return "guard"
            if route.customer_wants_human and state["team"].router.handoff_rules.customer_asks:
                return "guard"
            tasks = [
                Send(
                    "specialist",
                    _Task(team=state["team"], turn=state["turn"], ctx=state["ctx"], route=route, agent_id=i.agent_id),
                )
                for i in route.chosen
            ]
            return tasks or "guard"

        async def specialist(task: _Task) -> dict[str, Any]:
            member = task["team"].member(task["agent_id"])
            if member is None:  # pragma: no cover - o roteador só escolhe especialistas do time
                raise LookupError(task["agent_id"])
            answer = await playbook.answer(task["team"], member, task["turn"], task["ctx"], task["route"])
            if len(task["route"].chosen) == 1:  # com vários, quem revisa é a junta
                answer = await playbook.review(task["team"], task["turn"], task["ctx"], answer)
            return {"answers": [answer]}

        def ordered(state: _State) -> list[Answer]:
            # A ordem segue a confiança do roteador, não a ordem em que os especialistas terminaram.
            order = {i.agent_id: n for n, i in enumerate(state["route"].intents)}
            return sorted(state.get("answers", []), key=lambda a: order.get(a.member.id, 0))

        async def combine(state: _State) -> dict[str, Any]:
            answers = ordered(state)
            # Só junta quando há o que juntar: vários especialistas, nenhum falhou e algum achou algo.
            if len(answers) < 2 or any(a.failed for a in answers) or not any(a.answered for a in answers):
                return {"combined": None}
            team, turn, ctx = state["team"], state["turn"], state["ctx"]
            combined = await playbook.compose(team, turn, ctx, answers)
            return {"combined": await playbook.review(team, turn, ctx, combined)}

        async def guard(state: _State) -> dict[str, Any]:
            result = decide(state["team"], state["turn"], state["route"], ordered(state), state.get("combined"))
            return {"result": result}

        graph = StateGraph(_State)
        graph.add_node("router", router)
        # O nó recebe a tarefa do `Send`, não o estado inteiro.
        graph.add_node("specialist", cast(Any, specialist))
        graph.add_node("combine", combine)
        graph.add_node("guard", guard)
        graph.add_edge(START, "router")
        graph.add_conditional_edges("router", fan_out, ["specialist", "guard"])
        graph.add_edge("specialist", "combine")
        graph.add_edge("combine", "guard")
        graph.add_edge("guard", END)
        return graph.compile()
