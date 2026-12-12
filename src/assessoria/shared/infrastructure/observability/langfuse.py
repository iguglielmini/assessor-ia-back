"""Telemetria no Langfuse hospedado por nós (decisão 0015), só com metadados.

Como fica no Langfuse:
- **trace** = um atendimento (`run_id`), com o span "atendimento" (ou "simulador") e, dentro dele,
  uma observação por tentativa de chamada de modelo (Recepção, assistentes, revisão, vetores);
- **session** = a conversa (`conversation_id`), para ver os atendimentos dela em sequência;
- **user** = a empresa (`company_id`), para comparar custo por empresa. Nunca o cliente final.
Chamada sem atendimento (ler documento, gerar vetores, sugerir intenção) vira um trace próprio.

Privacidade (CLAUDE.md, regras 2 e 3), em três barreiras:
1. a porta (`shared/domain/telemetry.py`) não tem campo para texto;
2. este adaptador só monta metadados de `ALLOWED_METADATA`, e nunca `input`/`output`;
3. a função de mascaramento do SDK (`metadata_only`) descarta o que não for metadado conhecido com
   valor curto, e só os spans do próprio Langfuse são exportados (nada do LangGraph ou de outra
   biblioteca instrumentada).
Falha aqui nunca derruba o atendimento: vira um aviso no log, só com o tipo do erro.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Protocol

from langfuse import Langfuse, is_langfuse_span, propagate_attributes
from langfuse.types import TraceContext
from opentelemetry.sdk.trace import TracerProvider

from assessoria.shared.domain.llm import Stage
from assessoria.shared.domain.telemetry import CallOutcome, CallSpan, CallStart, RunOutcome, RunSpan, RunStart

log = logging.getLogger(__name__)

#: Os únicos metadados que saem da API. Valores: número, booleano, None ou texto curto (ids e códigos).
ALLOWED_METADATA = frozenset(
    {
        "stage",
        "provider",
        "region",
        "is_fallback",
        "agent_id",
        "run_id",
        "conversation_id",
        "company_id",
        "latency_ms",
        "cost_brl",
        "usd_brl",
        "error",
        "version",
        "is_test",
        "outcome",
        "handoff",
        "intents",
        "steps",
    }
)
_MAX_VALUE_LENGTH = 120

#: Nome de cada etapa na linha do tempo.
STAGE_NAMES = {
    Stage.ROUTER: "recepcao",
    Stage.SPECIALISTS: "assistentes",
    Stage.EMBEDDINGS: "vetores",
    Stage.OCR: "leitura-de-documento",
    Stage.AUDIO: "transcricao-de-audio",
}


def metadata_only(*, data: Any, **_: Any) -> Any:
    """Função de mascaramento do SDK: vale para `input`, `output` e `metadata`, que nós nunca preenchemos
    com texto. Só passa um dicionário com chaves de `ALLOWED_METADATA` e valores simples; o resto some."""
    if not isinstance(data, Mapping):
        return None
    return {key: value for key, value in data.items() if key in ALLOWED_METADATA and _simple(value)}


def _simple(value: Any) -> bool:
    if value is None or isinstance(value, bool | int | float):
        return True
    return isinstance(value, str) and len(value) <= _MAX_VALUE_LENGTH


class _Observation(Protocol):
    """O pedaço do span do SDK que usamos."""

    id: str
    trace_id: str

    def update(self, **kwargs: Any) -> Any: ...
    def end(self) -> Any: ...


class LangfuseTelemetry:
    def __init__(self, client: Langfuse) -> None:
        self._client = client
        #: Atendimentos em andamento: as chamadas de modelo deles entram como filhas do span.
        self._runs: dict[str, _Observation] = {}

    @classmethod
    def connect(cls, *, host: str, public_key: str, secret_key: str, environment: str) -> LangfuseTelemetry:
        return cls(
            Langfuse(
                public_key=public_key,
                secret_key=secret_key,
                base_url=host,
                environment=environment,
                mask=metadata_only,
                should_export_span=is_langfuse_span,
                # Provedor próprio: o Langfuse não vira o provedor global do OpenTelemetry, então nada
                # mais na API (FastAPI, SDKs) gera spans que possam acabar aqui.
                tracer_provider=TracerProvider(),
            )
        )

    # ---------- atendimento ----------

    def start_run(self, run: RunStart) -> RunSpan:
        try:
            trace_id = Langfuse.create_trace_id(seed=run.run_id)
            with propagate_attributes(
                user_id=run.company_id,
                session_id=run.conversation_id,
                trace_name="simulador" if run.is_test else "atendimento",
                tags=["simulador" if run.is_test else "atendimento"],
            ):
                span: _Observation = self._client.start_observation(
                    trace_context=TraceContext(trace_id=trace_id),
                    name="simulador" if run.is_test else "atendimento",
                    as_type="agent",
                    metadata={
                        "run_id": run.run_id,
                        "company_id": run.company_id,
                        "conversation_id": run.conversation_id,
                        "version": run.version,
                        "is_test": run.is_test,
                    },
                )
            self._runs[run.run_id] = span
            return _RunSpan(self, run.run_id, span)
        except Exception as exc:
            _warn("abrir o atendimento", exc)
            return _Ignored()

    def _finish_run(self, run_id: str, span: _Observation, outcome: RunOutcome) -> None:
        self._runs.pop(run_id, None)
        try:
            span.update(
                metadata={
                    "outcome": outcome.outcome,
                    "handoff": outcome.handoff,
                    # "a_vendas:0.82,a_trocas:0.64": ids dos assistentes escolhidos, nunca o texto.
                    "intents": ",".join(f"{agent}:{confidence:.2f}" for agent, confidence in outcome.intents)[
                        :_MAX_VALUE_LENGTH
                    ],
                    "steps": outcome.steps,
                    "latency_ms": outcome.latency_ms,
                    "error": outcome.error,
                },
                level="ERROR" if outcome.error else ("WARNING" if outcome.handoff else "DEFAULT"),
                status_message=outcome.error or outcome.handoff,
            )
            span.end()
        except Exception as exc:
            _warn("fechar o atendimento", exc)

    # ---------- chamada de modelo ----------

    def start_call(self, call: CallStart) -> CallSpan:
        ctx = call.context
        try:
            parent = self._runs.get(ctx.run_id) if ctx.run_id else None
            trace_context: TraceContext | None = None
            if parent is not None:
                trace_context = TraceContext(trace_id=parent.trace_id, parent_span_id=parent.id)
            elif ctx.run_id:
                trace_context = TraceContext(trace_id=Langfuse.create_trace_id(seed=ctx.run_id))
            name = STAGE_NAMES.get(ctx.stage, ctx.stage.value)
            with propagate_attributes(
                user_id=ctx.company_id,
                session_id=ctx.conversation_id,
                # Sem atendimento, a chamada é um trace sozinho e precisa de nome.
                trace_name=None if trace_context else name,
            ):
                observation: _Observation = self._client.start_observation(
                    trace_context=trace_context,
                    name=name,
                    as_type="embedding" if ctx.stage is Stage.EMBEDDINGS else "generation",
                    model=call.model_id,
                    metadata=self._call_metadata(call),
                )
            return _CallSpan(call, observation)
        except Exception as exc:
            _warn("abrir a chamada de modelo", exc)
            return _Ignored()

    @staticmethod
    def _call_metadata(call: CallStart) -> dict[str, Any]:
        ctx = call.context
        return {
            "stage": ctx.stage.value,
            "prompt": ctx.prompt or None,
            "provider": call.provider,
            "is_fallback": call.is_fallback,
            "agent_id": ctx.agent_id,
            "run_id": ctx.run_id,
            "conversation_id": ctx.conversation_id,
            "company_id": ctx.company_id,
        }

    def shutdown(self) -> None:
        try:
            self._client.shutdown()
        except Exception as exc:
            _warn("enviar o último lote", exc)


class _RunSpan:
    def __init__(self, telemetry: LangfuseTelemetry, run_id: str, span: _Observation) -> None:
        self._telemetry = telemetry
        self._run_id = run_id
        self._span = span

    def end(self, outcome: RunOutcome) -> None:
        self._telemetry._finish_run(self._run_id, self._span, outcome)


def _usage(outcome: CallOutcome) -> dict[str, int]:
    """Tokens da chamada; o cache só aparece quando houve (lido ou gravado)."""
    usage = {"input": outcome.input_tokens, "output": outcome.output_tokens}
    if outcome.cache_read_tokens:
        usage["cache_read_input_tokens"] = outcome.cache_read_tokens
    if outcome.cache_write_tokens:
        usage["cache_creation_input_tokens"] = outcome.cache_write_tokens
    return usage


class _CallSpan:
    def __init__(self, call: CallStart, observation: _Observation) -> None:
        self._call = call
        self._observation = observation

    def end(self, outcome: CallOutcome) -> None:
        try:
            self._observation.update(
                usage_details=_usage(outcome),
                # O mesmo custo da tela de IA (catálogo versionado), em dólar como o Langfuse espera;
                # em reais e a cotação usada vão nos metadados.
                cost_details={"total": float(outcome.cost_usd)},
                metadata={
                    **LangfuseTelemetry._call_metadata(self._call),
                    "region": outcome.region,
                    "latency_ms": outcome.latency_ms,
                    "cost_brl": float(outcome.cost_brl),
                    "usd_brl": float(outcome.usd_brl),
                    "error": outcome.error,
                },
                level="ERROR" if outcome.error else "DEFAULT",
                status_message=outcome.error,
            )
            self._observation.end()
        except Exception as exc:
            _warn("fechar a chamada de modelo", exc)


class _Ignored:
    def end(self, outcome: object) -> None:
        return None


def _warn(action: str, exc: Exception) -> None:
    # Só o tipo do erro: a mensagem de uma exceção pode carregar dado (LGPD, regra 3).
    log.warning("telemetria: não foi possível %s (%s)", action, type(exc).__name__)
