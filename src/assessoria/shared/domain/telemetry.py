"""Porta de observabilidade das chamadas de modelo e dos atendimentos (decisão 0015).

O `ModelGateway` abre um `CallSpan` por tentativa de chamada e o `AgentsService` um `RunSpan` por
atendimento. O adaptador (Langfuse) monta a linha do tempo: o atendimento com as chamadas dentro.

**Nada de texto passa por aqui**: só identificadores, etapa, modelo, tokens, custo, latência e
resultado. Os tipos abaixo não têm campo para prompt, resposta, mensagem ou nota, de propósito.
Falha na telemetria nunca derruba o atendimento: o adaptador engole o erro e registra só o tipo.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from .llm import CallContext


@dataclass(frozen=True, slots=True)
class CallStart:
    """Uma tentativa de chamada de modelo, no momento em que começa."""

    context: CallContext
    provider: str
    model_id: str
    is_fallback: bool


@dataclass(frozen=True, slots=True)
class CallOutcome:
    """Como a tentativa terminou. `error` é um código curto (`timeout`, `rate_limited`…), nunca o texto."""

    input_tokens: int
    output_tokens: int
    cost_usd: Decimal
    cost_brl: Decimal
    usd_brl: Decimal
    region: str | None
    latency_ms: int
    error: str | None = None
    #: Parte de `input_tokens` lida do cache do provedor e gravada nele.
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass(frozen=True, slots=True)
class RunStart:
    """Um atendimento (ou teste no simulador), no momento em que começa."""

    run_id: str
    company_id: str
    conversation_id: str | None
    #: Versão publicada usada; None no teste do rascunho.
    version: int | None
    is_test: bool


@dataclass(frozen=True, slots=True)
class RunOutcome:
    """Como o atendimento terminou: o caminho e os números, sem texto."""

    outcome: str
    handoff: str | None
    #: Intenções escolhidas pela Recepção, com a confiança (ids dos assistentes, não o texto).
    intents: tuple[tuple[str, float], ...]
    steps: int
    latency_ms: int
    error: str | None = None


class CallSpan(Protocol):
    def end(self, outcome: CallOutcome) -> None: ...


class RunSpan(Protocol):
    def end(self, outcome: RunOutcome) -> None: ...


class Telemetry(Protocol):
    def start_call(self, call: CallStart) -> CallSpan: ...
    def start_run(self, run: RunStart) -> RunSpan: ...
    def shutdown(self) -> None:
        """Envia o que ficou no lote antes de a API desligar."""
        ...


class _Nothing:
    def end(self, outcome: object) -> None:
        return None


class NoTelemetry:
    """Sem Langfuse configurado (e nos testes que não olham telemetria): não faz nada."""

    def start_call(self, call: CallStart) -> CallSpan:
        return _Nothing()

    def start_run(self, run: RunStart) -> RunSpan:
        return _Nothing()

    def shutdown(self) -> None:
        return None
