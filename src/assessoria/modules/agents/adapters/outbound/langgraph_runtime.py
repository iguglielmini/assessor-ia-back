"""O grafo do atendimento no LangGraph.

    START → router ─┬─ Send("specialist", …) × N (em paralelo) ─┐
                    └──────────────────────────────────────────┴→ guard → END

- `router`: confiança de cada especialista ativo (saída estruturada).
- `specialist`: um nó por intenção escolhida, rodando em paralelo (`Send`). As respostas se juntam
  na lista `answers` pelo redutor `operator.add`.
- `guard`: junta as partes (compose) e aplica as regras de transbordo.

O que cada nó faz está no `Playbook` (camada de aplicação); aqui só fica a ligação.
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from assessoria.modules.agents.application.playbook import Answer, Playbook, Route, decide
from assessoria.modules.agents.application.ports import RunContext, RunResult, Team, Turn


class _State(TypedDict, total=False):
    team: Team
    turn: Turn
    ctx: RunContext
    route: Route
    answers: Annotated[list[Answer], operator.add]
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
            return {"route": await playbook.route(state["team"], state["turn"], state["ctx"])}

        def fan_out(state: _State) -> list[Send] | str:
            route = state["route"]
            if route.failed or (route.customer_wants_human and state["team"].router.handoff_rules.customer_asks):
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
            return {"answers": [answer]}

        async def guard(state: _State) -> dict[str, Any]:
            # A ordem das respostas segue a confiança do roteador, não a ordem em que terminaram.
            order = {i.agent_id: n for n, i in enumerate(state["route"].intents)}
            answers = sorted(state.get("answers", []), key=lambda a: order.get(a.member.id, 0))
            return {"result": decide(state["team"], state["turn"], state["route"], answers)}

        graph = StateGraph(_State)
        graph.add_node("router", router)
        # O nó recebe a tarefa do `Send`, não o estado inteiro.
        graph.add_node("specialist", cast(Any, specialist))
        graph.add_node("guard", guard)
        graph.add_edge(START, "router")
        graph.add_conditional_edges("router", fan_out, ["specialist", "guard"])
        graph.add_edge("specialist", "guard")
        graph.add_edge("guard", END)
        return graph.compile()
