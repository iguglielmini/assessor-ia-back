"""Cotação do dólar do dia: PTAX do Banco Central, guardada por dia, com reserva quando falha.

Nenhum teste sai para a rede: o Banco Central é um fake ou um `httpx.MockTransport`.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import pytest

from assessoria.modules.ai.adapters.outbound.bcb_ptax import SOURCE, BcbPtaxRates
from assessoria.modules.ai.application.ports import RateUnavailable
from assessoria.modules.ai.application.rates import DailyRate
from assessoria.modules.ai.domain.models import ExchangeRate
from tests.fakes import AiStore, FakeRateSource, FixedClock, MemoryAiUnitOfWork

FALLBACK = Decimal("5.50")
# 2026-12-01 é terça. 12:00 UTC são 9h em Brasília, antes de sair a PTAX do dia.
MORNING = datetime(2026, 12, 1, 12, tzinfo=UTC)
MONDAY = ExchangeRate(date(2026, 11, 30), Decimal("5.55010"), SOURCE)
TUESDAY = ExchangeRate(date(2026, 12, 1), Decimal("5.56860"), SOURCE)


class Env:
    def __init__(self, at: datetime = MORNING) -> None:
        self.store = AiStore()
        self.clock = FixedClock(at)
        self.source = FakeRateSource()
        self.rate = DailyRate(lambda: MemoryAiUnitOfWork(self.store), self.source, self.clock, FALLBACK, 0.05)


async def test_busca_guarda_e_reaproveita_a_cotacao_do_dia() -> None:
    env = Env(datetime(2026, 12, 1, 17, tzinfo=UTC))  # 14h em Brasília
    env.source.rate = TUESDAY
    assert await env.rate.current() == Decimal("5.56860")
    assert env.store.rates == {TUESDAY.day: TUESDAY}
    for _ in range(3):
        assert await env.rate.current() == Decimal("5.56860")
    assert env.source.calls == [date(2026, 12, 1)]  # uma busca só


async def test_outra_replica_usa_a_que_ja_esta_no_banco() -> None:
    env = Env()
    env.store.rates[TUESDAY.day] = TUESDAY
    assert await env.rate.current() == TUESDAY.usd_brl
    assert env.source.calls == []


async def test_antes_da_ptax_do_dia_vale_a_do_ultimo_dia_util_e_tenta_de_hora_em_hora() -> None:
    env = Env()
    env.store.rates[MONDAY.day] = MONDAY
    env.source.rate = MONDAY  # o Banco Central ainda não publicou a de hoje
    assert await env.rate.current() == MONDAY.usd_brl
    env.clock.advance(minutes=30)
    assert await env.rate.current() == MONDAY.usd_brl
    assert len(env.source.calls) == 1  # não insiste antes de uma hora

    env.clock.advance(hours=4)  # 13h30 em Brasília: saiu a de hoje
    env.source.rate = TUESDAY
    assert await env.rate.current() == TUESDAY.usd_brl
    assert len(env.source.calls) == 2 and TUESDAY.day in env.store.rates


async def test_fim_de_semana_usa_a_de_sexta() -> None:
    friday = ExchangeRate(date(2026, 11, 27), Decimal("5.54300"), SOURCE)
    env = Env(datetime(2026, 11, 29, 15, tzinfo=UTC))  # domingo
    env.source.rate = friday
    assert await env.rate.current() == friday.usd_brl
    assert env.store.rates == {friday.day: friday}


async def test_falha_ou_demora_do_banco_central_usa_a_ultima_guardada() -> None:
    env = Env()
    env.store.rates[MONDAY.day] = MONDAY
    env.source.fail = True
    assert await env.rate.current() == MONDAY.usd_brl

    slow = Env()
    slow.store.rates[MONDAY.day] = MONDAY
    slow.source.rate = TUESDAY
    slow.source.delay = 1  # passa do limite de 0,05 s do teste
    assert await slow.rate.current() == MONDAY.usd_brl
    assert TUESDAY.day not in slow.store.rates


async def test_sem_nada_guardado_usa_a_da_configuracao() -> None:
    env = Env()
    env.source.fail = True
    assert await env.rate.current() == FALLBACK
    nothing = Env()
    assert await nothing.rate.current() == FALLBACK  # a fonte não tinha nada na janela


# ---------- adaptador do Banco Central ----------


def _ptax(rows: list[dict[str, object]], status: int = 200) -> tuple[BcbPtaxRates, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, text=json.dumps({"value": rows}))

    return BcbPtaxRates(lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle))), seen


async def test_ptax_pega_a_mais_recente_da_janela() -> None:
    rows = [
        {"cotacaoVenda": 5.5501, "dataHoraCotacao": "2026-11-30 13:07:36.316876"},
        {"cotacaoVenda": 5.5686, "dataHoraCotacao": "2026-12-01 13:08:23.32688"},
        {"cotacaoVenda": 5.543, "dataHoraCotacao": "2026-11-27 13:21:50.538969"},
    ]
    ptax, seen = _ptax(rows)
    assert await ptax.fetch(date(2026, 12, 1)) == ExchangeRate(date(2026, 12, 1), Decimal("5.5686"), SOURCE)
    params = seen[0].url.params
    assert params["@dataInicial"] == "'11-21-2026'" and params["@dataFinalCotacao"] == "'12-01-2026'"
    assert "olinda.bcb.gov.br" in str(seen[0].url)

    empty, _ = _ptax([])
    assert await empty.fetch(date(2026, 12, 1)) is None


@pytest.mark.parametrize(
    ("rows", "status"),
    [
        ([{"cotacaoVenda": 5.5, "dataHoraCotacao": "2026-12-01"}], 503),
        ([{"dataHoraCotacao": "2026-12-01 13:00"}], 200),
        ([{"cotacaoVenda": "abc", "dataHoraCotacao": "2026-12-01 13:00"}], 200),
        ([{"cotacaoVenda": 0, "dataHoraCotacao": "2026-12-01 13:00"}], 200),
        ([{"cotacaoVenda": 5.5, "dataHoraCotacao": "ontem"}], 200),
    ],
)
async def test_ptax_resposta_ruim_vira_indisponivel(rows: list[dict[str, object]], status: int) -> None:
    ptax, _ = _ptax(rows, status)
    with pytest.raises(RateUnavailable):
        await ptax.fetch(date(2026, 12, 1))


async def test_ptax_sem_rede_vira_indisponivel() -> None:
    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("sem rede", request=request)

    ptax = BcbPtaxRates(lambda: httpx.AsyncClient(transport=httpx.MockTransport(offline)))
    with pytest.raises(RateUnavailable):
        await ptax.fetch(date(2026, 12, 1))
