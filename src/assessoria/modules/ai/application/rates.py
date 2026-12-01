"""Cotação do dólar do dia, para converter o custo dos provedores (em dólar) para reais.

Fonte: PTAX de venda do Banco Central, publicada por volta das 13h nos dias úteis (horário de
Brasília). Regras:

- uma cotação por dia, guardada em `exchange_rates`;
- busca na primeira chamada de modelo do dia, sem agendador. Enquanto a do dia não sai (antes das
  13h, fim de semana, feriado), vale a do último dia útil, e a busca é tentada de novo a cada hora;
- o atendimento nunca espera pelo Banco Central: se a busca falha ou passa de alguns segundos, vale
  a última cotação guardada;
- sem nenhuma guardada (primeiro uso), vale `USD_BRL_RATE` da configuração.

Cada linha de `llm_usage` grava a cotação usada, então o custo de cada chamada fica pela cotação do
dia em que ela aconteceu.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from assessoria.shared.domain.ports import Clock

from ..domain.models import ExchangeRate
from .ports import AiUnitOfWorkFactory, RateSource, RateUnavailable

log = logging.getLogger(__name__)

#: O Banco Central publica a PTAX no horário de Brasília.
BRASILIA = ZoneInfo("America/Sao_Paulo")
RETRY_EVERY = timedelta(hours=1)


class DailyRate:
    def __init__(
        self,
        uow: AiUnitOfWorkFactory,
        source: RateSource,
        clock: Clock,
        fallback: Decimal,
        time_limit: float = 3.0,
    ) -> None:
        self._uow = uow
        self._source = source
        self._clock = clock
        self._fallback = fallback
        self._time_limit = time_limit
        self._known: ExchangeRate | None = None
        #: Última vez que conferiu o banco e o Banco Central (no máximo uma vez por hora até sair a do dia).
        self._checked_at: datetime | None = None
        self._lock = asyncio.Lock()

    async def current(self) -> Decimal:
        async with self._lock:
            now = self._clock.now()
            today = now.astimezone(BRASILIA).date()
            fresh = self._known is not None and self._known.day == today
            recently = self._checked_at is not None and now - self._checked_at < RETRY_EVERY
            if not fresh and not recently:
                self._checked_at = now
                await self._refresh(today)
        return self._known.usd_brl if self._known is not None else self._fallback

    async def _refresh(self, today: date) -> None:
        async with self._uow() as uow:
            stored = await uow.rates.latest(today)
        if stored is not None:
            self._known = stored
            if stored.day == today:
                return
        try:
            async with asyncio.timeout(self._time_limit):
                fetched = await self._source.fetch(today)
        except (RateUnavailable, TimeoutError):
            log.warning("cotação do dólar indisponível; usando a última guardada")
            return
        if fetched is None or (stored is not None and fetched.day <= stored.day):
            return
        async with self._uow() as uow:
            await uow.rates.save(fetched)
            await uow.commit()
        self._known = fetched
