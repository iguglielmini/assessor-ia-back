"""Limite de requisições por chave (visitante ou IP), em janela deslizante, na memória do processo.

Basta para uma instância da API. Com mais de uma réplica, cada uma conta separado: troque por um
contador compartilhado (Redis) antes de escalar horizontalmente.
"""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import datetime, timedelta

from assessoria.shared.domain.ports import Clock

_MAX_KEYS = 10_000


class SlidingWindowLimiter:
    def __init__(self, limit: int, window: timedelta, clock: Clock) -> None:
        self._limit = limit
        self._window = window
        self._clock = clock
        self._hits: defaultdict[str, deque[datetime]] = defaultdict(deque)

    def allow(self, key: str, limit: int | None = None) -> bool:
        """`limit` troca o padrão para esta chave (ex.: o polling do widget aceita mais por minuto)."""
        now = self._clock.now()
        if len(self._hits) > _MAX_KEYS:
            self._prune(now)
        hits = self._hits[key]
        while hits and now - hits[0] >= self._window:
            hits.popleft()
        if len(hits) >= (limit or self._limit):
            return False
        hits.append(now)
        return True

    def _prune(self, now: datetime) -> None:
        """Esquece quem não aparece há uma janela inteira, para a memória não crescer sem fim."""
        for key in [k for k, hits in self._hits.items() if not hits or now - hits[-1] >= self._window]:
            del self._hits[key]
