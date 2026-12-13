"""Avaliação (`make eval`): casos de memória da conversa e de intenção, pelo atendimento inteiro.

Linha de base em `baseline.json`: os casos que **ainda** falham (o que falta da fatia 2.1). Eles rodam
como falha esperada. O que importa a cada mudança:
- caso que passava e passou a falhar: **piorou**, e o `make eval` falha;
- caso da linha de base que passou a passar: **melhorou**, tire-o da linha de base
  (`EVAL_UPDATE_BASELINE=1 make eval` tira do arquivo só o que melhorou).
Falha nova nunca entra sozinha na linha de base: um "PIOROU" se corrige, não se silencia. Se a falha
for esperada (caso novo que depende de um passo futuro), ela entra à mão, com o motivo.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from assessoria.container import Container
from assessoria.modules.ai.domain.models import ProviderId, ProviderKey
from tests.fakes import AgentsStore, AiStore, ConversationStore, FakeProvider, FakeTelegram, FixedClock, MemoryStore

from .harness import EvalChat

BASELINE = Path(__file__).with_name("baseline.json")


def _known_failures() -> dict[str, str]:
    return json.loads(BASELINE.read_text(encoding="utf-8"))["known_failures"] if BASELINE.exists() else {}


def _case(nodeid: str) -> str:
    """`tests/evals/test_memoria.py::test_x` → `test_memoria.py::test_x` (independe de onde roda)."""
    return nodeid.split("tests/evals/", 1)[-1]


# ---------- fixtures ----------


@pytest.fixture
def agent() -> None:
    """Sem agente falso: as conversas são respondidas pelos agentes publicados, no LangGraph."""
    return None


@pytest.fixture
async def chat(
    container: Container,
    store: MemoryStore,
    chats: ConversationStore,
    llm: FakeProvider,
    clock: FixedClock,
    ai_store: AiStore,
    telegram: FakeTelegram,
    agents_store: AgentsStore,
) -> EvalChat:
    for provider in (ProviderId.ANTHROPIC, ProviderId.OPENAI):
        ai_store.keys[("c_aurora", provider)] = ProviderKey("c_aurora", provider, "sk-x", clock.now())
    await container.start()
    await container.knowledge_queue.drain()
    env = EvalChat(container, store, chats, llm, clock, telegram, agents_store)
    await container.agents.publish(env.manager())  # Vendas, Trocas e Entregas no ar
    return env


# ---------- linha de base e relatório ----------

_results: dict[str, str] = {}


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    known = _known_failures()
    for item in items:
        reason = known.get(_case(item.nodeid))
        if reason:
            item.add_marker(pytest.mark.xfail(reason=reason, strict=False))


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if report.when == "call" or (report.when == "setup" and report.outcome != "passed"):
        case = _case(report.nodeid)
        if hasattr(report, "wasxfail"):
            _results[case] = "melhorou" if report.outcome == "passed" else "falha conhecida"
        else:
            _results[case] = "passa" if report.outcome == "passed" else "PIOROU"


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    if not _results:
        return
    write = terminalreporter.write_line
    terminalreporter.section("avaliação (make eval)")
    width = max(len(c) for c in _results)
    for case, result in sorted(_results.items()):
        write(f"{case.ljust(width)}  {result}")
    kinds = ("passa", "falha conhecida", "melhorou", "PIOROU")
    counts = {r: sum(1 for v in _results.values() if v == r) for r in kinds}
    write(", ".join(f"{n} {r}" for r, n in counts.items()))
    if counts["melhorou"]:
        write("Tire da linha de base o que melhorou: EVAL_UPDATE_BASELINE=1 make eval")
    if os.environ.get("EVAL_UPDATE_BASELINE") == "1":
        known = _known_failures()
        kept = {case: reason for case, reason in known.items() if _results.get(case) != "melhorou"}
        BASELINE.write_text(json.dumps({"known_failures": kept}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        write(f"Linha de base regravada: {len(known) - len(kept)} caso(s) saíram, {len(kept)} continuam.")
        if counts["PIOROU"]:
            write("Os casos que PIORARAM não entram na linha de base: corrija o código.")
