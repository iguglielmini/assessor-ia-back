"""Cotação PTAX de venda do Banco Central (API pública Olinda, sem chave).

A consulta leva só um intervalo de datas: nenhum dado da empresa ou do cliente sai daqui.
Pede os últimos 10 dias e fica com a cotação mais recente, o que cobre fim de semana e feriado.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

import httpx

from assessoria.modules.ai.application.ports import RateUnavailable
from assessoria.modules.ai.domain.models import ExchangeRate

SOURCE = "bcb_ptax_venda"
URL = (
    "https://olinda.bcb.gov.br/olinda/servico/PTAX/versao/v1/odata/"
    "CotacaoDolarPeriodo(dataInicial=@dataInicial,dataFinalCotacao=@dataFinalCotacao)"
)
WINDOW_DAYS = 10


def _bcb_date(day: date) -> str:
    """O Banco Central usa MM-DD-AAAA entre aspas simples."""
    return f"'{day:%m-%d-%Y}'"


class BcbPtaxRates:
    def __init__(self, client: Callable[[], httpx.AsyncClient] | None = None) -> None:
        self._client = client or (lambda: httpx.AsyncClient(timeout=10.0))

    async def fetch(self, until: date) -> ExchangeRate | None:
        params = {
            "@dataInicial": _bcb_date(until - timedelta(days=WINDOW_DAYS)),
            "@dataFinalCotacao": _bcb_date(until),
            "$format": "json",
            "$select": "cotacaoVenda,dataHoraCotacao",
        }
        try:
            async with self._client() as client:
                response = await client.get(URL, params=params)
                response.raise_for_status()
                rows = response.json(parse_float=Decimal)["value"]
            latest = max(rows, key=lambda r: r["dataHoraCotacao"], default=None)
            if latest is None:
                return None
            day = datetime.strptime(latest["dataHoraCotacao"][:10], "%Y-%m-%d").date()
            value = Decimal(latest["cotacaoVenda"])
        except (httpx.HTTPError, ValueError, KeyError, TypeError, InvalidOperation):
            raise RateUnavailable() from None
        if value <= 0:
            raise RateUnavailable()
        return ExchangeRate(day, value, SOURCE)
