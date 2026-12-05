"""Telemetria (Langfuse, decisão 0015): o que o gateway e o atendimento registram, o que o adaptador
exporta de verdade (com um exportador em memória, sem rede) e a garantia de que nada de texto sai."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from langfuse import Langfuse, is_langfuse_span
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from assessoria.config import Settings
from assessoria.container import Container, _telemetry
from assessoria.main import create_app
from assessoria.modules.agents.application.ports import RunContext, Turn
from assessoria.modules.agents.application.service import AgentsService, SimulatorVersion
from assessoria.modules.agents.domain.models import Outcome
from assessoria.modules.ai.application.gateway import ModelGateway
from assessoria.modules.ai.domain.models import ProviderId, ProviderKey
from assessoria.modules.identity.domain.models import Actor, Company, User
from assessoria.scripts.seed import seed_agents
from assessoria.shared.domain.llm import CallContext, LlmMessage, LlmRequest, ModelUnavailable, Stage
from assessoria.shared.domain.permissions import Role
from assessoria.shared.domain.telemetry import (
    CallOutcome,
    CallStart,
    NoTelemetry,
    RunOutcome,
    RunStart,
)
from assessoria.shared.infrastructure.observability.langfuse import LangfuseTelemetry, metadata_only
from assessoria.shared.infrastructure.privacy.redactor import RegexPiiRedactor
from tests.fakes import (
    AgentsStore,
    AiStore,
    FakeProvider,
    FixedClock,
    FixedRate,
    MemoryAgentsUnitOfWork,
    MemoryAiUnitOfWork,
    RecordingTelemetry,
    ScriptedModel,
)

CPF = "529.982.247-25"
REQUEST = LlmRequest("Você atende clientes.", (LlmMessage("user", f"Meu CPF é {CPF}, qual o prazo?"),))
CTX = CallContext("c_aurora", Stage.SPECIALISTS, conversation_id="c_1", run_id="r_1", agent_id="a_vendas")


# ---------- gateway ----------


def gateway(telemetry: RecordingTelemetry, *connected: ProviderId) -> tuple[ModelGateway, dict[ProviderId, Any]]:
    store = AiStore()
    clock = FixedClock()
    for p in connected:
        store.keys[("c_aurora", p)] = ProviderKey("c_aurora", p, f"key-{p.value}-1234567890", clock.now())
    providers = {p: FakeProvider() for p in ProviderId}
    models = ModelGateway(
        lambda: MemoryAiUnitOfWork(store), providers, clock, FixedRate(Decimal("5.50")), 20, telemetry
    )
    return models, providers


async def test_cada_tentativa_vira_uma_chamada_com_tokens_e_custo() -> None:
    telemetry = RecordingTelemetry()
    models, providers = gateway(telemetry, ProviderId.ANTHROPIC, ProviderId.OPENAI)
    providers[ProviderId.ANTHROPIC].failing["claude-haiku-5-5"] = "timeout"
    await models.generate(CTX, REQUEST)

    (first, failed), (second, ok) = telemetry.calls
    assert (first.provider, first.model_id, first.is_fallback, first.context) == (
        "anthropic",
        "claude-haiku-5-5",
        False,
        CTX,
    )
    assert failed is not None and (failed.error, failed.input_tokens, failed.cost_usd) == ("timeout", 0, Decimal(0))
    assert (second.model_id, second.is_fallback) == ("gpt-5.4-mini", True)
    assert ok is not None and ok.error is None and ok.input_tokens > 0 and ok.region == "us"
    # O mesmo custo do llm_usage: em dólar, em reais e a cotação.
    assert ok.cost_brl == (ok.cost_usd * ok.usd_brl).quantize(Decimal("0.000001"))
    # Nada do texto enviado ao modelo.
    assert CPF not in repr(telemetry.calls) and "prazo" not in repr(telemetry.calls)


async def test_provedor_sem_chave_tambem_aparece() -> None:
    telemetry = RecordingTelemetry()
    models, _ = gateway(telemetry)
    with pytest.raises(ModelUnavailable):
        await models.embed(CallContext("c_aurora", Stage.EMBEDDINGS), ["texto"])
    assert telemetry.calls
    assert all(outcome is not None and outcome.error == "provider_not_connected" for _, outcome in telemetry.calls)


# ---------- atendimento ----------

AURORA = Company("c_aurora", "Aurora Calçados", "varejo", "America/Sao_Paulo")


def agent_actor() -> Actor:
    user = User("u_1", "c_aurora", "Carlos", "c@x.com", Role.AGENT, "h", False, True, FixedClock().now())
    return Actor.of(user, AURORA)


async def test_atendimento_abre_e_fecha_com_o_resultado_sem_texto() -> None:
    from assessoria.modules.agents.adapters.outbound.langgraph_runtime import LangGraphOrchestrator
    from assessoria.modules.agents.application.playbook import Playbook

    store, clock, telemetry = AgentsStore(), FixedClock(), RecordingTelemetry()
    service = AgentsService(
        lambda: MemoryAgentsUnitOfWork(store),
        LangGraphOrchestrator(Playbook(ScriptedModel())),
        RegexPiiRedactor(),
        clock,
        telemetry=telemetry,
    )
    await seed_agents(lambda: MemoryAgentsUnitOfWork(store), clock.now())
    reply = await service.test(agent_actor(), SimulatorVersion.DRAFT, (), f"Quanto custa o Trilha Pro? CPF {CPF}")
    assert reply.result.outcome is Outcome.ANSWERED

    [(start, outcome)] = telemetry.runs
    assert (start.company_id, start.is_test, start.version) == ("c_aurora", True, None)
    assert start.run_id == store.runs[-1].id
    assert outcome is not None
    assert (outcome.outcome, outcome.handoff, outcome.error) == ("answered", None, None)
    assert [agent for agent, _ in outcome.intents] == ["a_vendas"]
    assert outcome.steps == reply.result.steps and outcome.latency_ms >= 0
    assert CPF not in repr(telemetry.runs) and "Trilha" not in repr(telemetry.runs)


class _Broken:
    async def run(self, team: Any, turn: Turn, ctx: RunContext) -> Any:
        raise RuntimeError("falhou")


async def test_atendimento_que_quebra_fecha_com_erro_e_segue_o_erro() -> None:
    store, clock, telemetry = AgentsStore(), FixedClock(), RecordingTelemetry()
    service = AgentsService(
        lambda: MemoryAgentsUnitOfWork(store), _Broken(), RegexPiiRedactor(), clock, telemetry=telemetry
    )
    await seed_agents(lambda: MemoryAgentsUnitOfWork(store), clock.now())
    with pytest.raises(RuntimeError):
        await service.test(agent_actor(), SimulatorVersion.DRAFT, (), "oi")
    [(_, outcome)] = telemetry.runs
    assert outcome is not None and (outcome.outcome, outcome.error) == ("error", "unexpected")


# ---------- adaptador do Langfuse, de verdade (exportador em memória, sem rede) ----------


@pytest.fixture
def exported() -> Iterator[tuple[LangfuseTelemetry, InMemorySpanExporter, Langfuse]]:
    exporter = InMemorySpanExporter()
    client = Langfuse(
        public_key=f"pk-test-{id(exporter)}",
        secret_key="sk-test",
        base_url="http://127.0.0.1:9",
        span_exporter=exporter,
        mask=metadata_only,
        should_export_span=is_langfuse_span,
        tracer_provider=TracerProvider(),
    )
    yield LangfuseTelemetry(client), exporter, client
    client.shutdown()


def spans(client: Langfuse, exporter: InMemorySpanExporter) -> dict[str, ReadableSpan]:
    client.flush()
    return {span.name: span for span in exporter.get_finished_spans()}


def call_outcome(**changes: Any) -> CallOutcome:
    fields: dict[str, Any] = {
        "input_tokens": 120,
        "output_tokens": 30,
        "cost_usd": Decimal("0.0012"),
        "cost_brl": Decimal("0.0066"),
        "usd_brl": Decimal("5.5"),
        "region": "us",
        "latency_ms": 300,
    } | changes
    return CallOutcome(**fields)


def test_atendimento_com_as_chamadas_dentro_no_mesmo_trace(
    exported: tuple[LangfuseTelemetry, InMemorySpanExporter, Langfuse],
) -> None:
    telemetry, exporter, client = exported
    run = telemetry.start_run(RunStart("r_1", "c_aurora", "conv_1", 3, False))
    ctx = CallContext("c_aurora", Stage.ROUTER, "conv_1", "r_1")
    telemetry.start_call(CallStart(ctx, "openai", "gpt-6.2-sol", False)).end(call_outcome())
    run.end(RunOutcome("handoff", "customer_asked", (("a_vendas", 0.823), ("a_trocas", 0.6)), 4, 900))

    found = spans(client, exporter)
    root, call = found["atendimento"], found["recepcao"]
    assert call.context.trace_id == root.context.trace_id
    assert call.parent is not None and call.parent.span_id == root.context.span_id
    assert root.context.trace_id == int(Langfuse.create_trace_id(seed="r_1"), 16)

    a = dict(call.attributes or {})
    assert (a["user.id"], a["session.id"]) == ("c_aurora", "conv_1")
    assert a["langfuse.observation.type"] == "generation"
    assert a["langfuse.observation.model.name"] == "gpt-6.2-sol"
    assert a["langfuse.observation.usage_details"] == '{"input": 120, "output": 30}'
    assert a["langfuse.observation.cost_details"] == '{"total": 0.0012}'
    assert a["langfuse.observation.metadata.region"] == '"us"'

    r = dict(root.attributes or {})
    assert r["langfuse.trace.name"] == "atendimento"
    assert r["langfuse.observation.metadata.intents"] == '"a_vendas:0.82,a_trocas:0.60"'
    assert (r["langfuse.observation.level"], r["langfuse.observation.status_message"]) == ("WARNING", "customer_asked")
    # Nunca input nem output: o Langfuse só recebe metadados.
    for span in found.values():
        assert not any(".input" in key or ".output" in key for key in (span.attributes or {}))


def test_chamada_sem_atendimento_e_um_trace_proprio(
    exported: tuple[LangfuseTelemetry, InMemorySpanExporter, Langfuse],
) -> None:
    telemetry, exporter, client = exported
    telemetry.start_call(CallStart(CallContext("c_aurora", Stage.EMBEDDINGS), "gemini", "emb", False)).end(
        call_outcome(error="timeout", input_tokens=0, output_tokens=0)
    )
    # Com run_id mas sem o atendimento aberto aqui (outra réplica): entra no trace do atendimento pelo id.
    telemetry.start_call(CallStart(CallContext("c_aurora", Stage.OCR, run_id="r_9"), "gemini", "ocr", False)).end(
        call_outcome()
    )
    found = spans(client, exporter)
    vectors = dict(found["vetores"].attributes or {})
    assert vectors["langfuse.trace.name"] == "vetores"
    assert vectors["langfuse.observation.type"] == "embedding"
    assert (vectors["langfuse.observation.level"], vectors["langfuse.observation.status_message"]) == (
        "ERROR",
        "timeout",
    )
    assert found["leitura-de-documento"].context.trace_id == int(Langfuse.create_trace_id(seed="r_9"), 16)


def test_langfuse_nao_vira_o_provedor_global(
    exported: tuple[LangfuseTelemetry, InMemorySpanExporter, Langfuse],
) -> None:
    # Senão o FastAPI e outras bibliotecas passariam a criar spans que poderiam acabar no Langfuse.
    assert isinstance(trace.get_tracer_provider(), trace.ProxyTracerProvider)


def test_mascaramento_so_deixa_metadado_conhecido_e_curto() -> None:
    assert metadata_only(data=f"Meu CPF é {CPF}") is None
    assert metadata_only(data=[CPF]) is None
    assert metadata_only(
        data={
            "stage": "router",
            "latency_ms": 10,
            "is_test": False,
            "error": None,
            "mensagem": CPF,
            "outcome": "x" * 500,
        }
    ) == {"stage": "router", "latency_ms": 10, "is_test": False, "error": None}


class _Exploding:
    def start_observation(self, **_: Any) -> Any:
        raise RuntimeError(f"falhou com {CPF}")

    def shutdown(self) -> None:
        raise RuntimeError(f"falhou com {CPF}")


class _BadSpan:
    id = "0" * 16
    trace_id = "0" * 32

    def update(self, **_: Any) -> Any:
        raise RuntimeError(f"falhou com {CPF}")

    def end(self) -> Any:
        return None


def test_falha_no_langfuse_nao_derruba_e_nao_loga_o_conteudo(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    telemetry = LangfuseTelemetry(_Exploding())  # type: ignore[arg-type]
    telemetry.start_run(RunStart("r_1", "c_aurora", None, 1, False)).end(RunOutcome("answered", None, (), 1, 1))
    telemetry.start_call(CallStart(CTX, "openai", "m", False)).end(call_outcome())
    telemetry.shutdown()

    class _Client:
        def start_observation(self, **_: Any) -> Any:
            return _BadSpan()

    working = LangfuseTelemetry(_Client())  # type: ignore[arg-type]
    working.start_run(RunStart("r_2", "c_aurora", None, 1, False)).end(RunOutcome("answered", None, (), 1, 1))
    working.start_call(CallStart(CTX, "openai", "m", False)).end(call_outcome())

    assert len(caplog.records) == 5
    assert all("RuntimeError" in r.getMessage() for r in caplog.records)
    assert CPF not in caplog.text


# ---------- ligação ----------


def test_sem_as_tres_variaveis_nada_e_enviado() -> None:
    # Sem ler o .env de quem desenvolve, que pode ter o Langfuse ligado.
    base = {"environment": "test", "telegram_polling": False, "_env_file": None}
    assert isinstance(_telemetry(Settings(**base, langfuse_host=None)), NoTelemetry)  # type: ignore[arg-type]
    partial = Settings(**base, langfuse_host="http://localhost:3001", langfuse_public_key="pk")  # type: ignore[arg-type]
    assert isinstance(_telemetry(partial), NoTelemetry)

    full = Settings(
        **base,  # type: ignore[arg-type]
        langfuse_host="http://127.0.0.1:9",
        langfuse_public_key="pk-test-ligacao",
        langfuse_secret_key="sk",  # type: ignore[arg-type]
    )
    telemetry = _telemetry(full)
    assert isinstance(telemetry, LangfuseTelemetry)
    telemetry.shutdown()


async def test_desligar_a_api_envia_o_ultimo_lote(container: Container, telemetry: RecordingTelemetry) -> None:
    await container.close()
    assert telemetry.shut_down


def test_telemetria_nativa_do_fastapi_desligada(container: Container) -> None:
    # Ela pode gravar o corpo das requisições: a única telemetria é a do Langfuse, sem texto.
    app = create_app(container, container.settings)
    config = app._telemetry
    assert not any(config[k] for k in ("tracing", "metrics", "logs", "operation_spans", "auto_configure"))
