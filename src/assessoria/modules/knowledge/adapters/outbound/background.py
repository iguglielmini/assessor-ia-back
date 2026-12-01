"""Processamento em segundo plano dentro da própria API.

Basta enquanto houver uma réplica: a etapa de cada documento fica gravada no banco e, ao subir, a
API retoma o que ficou no meio (`KnowledgeService.resume`). Com mais de uma réplica, troque por um
worker com fila (por exemplo, arq com Redis) implementando a mesma porta `ProcessingQueue`.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

log = logging.getLogger(__name__)


class InProcessQueue:
    def __init__(self, process: Callable[[str], Awaitable[None]], concurrency: int = 2) -> None:
        self._process = process
        self._slots = asyncio.Semaphore(concurrency)
        self._tasks: set[asyncio.Task[None]] = set()
        self._queued: set[str] = set()

    def submit(self, document_id: str) -> None:
        if document_id in self._queued:
            return
        self._queued.add(document_id)
        task = asyncio.get_running_loop().create_task(self._run(document_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(self, document_id: str) -> None:
        try:
            async with self._slots:
                await self._process(document_id)
        except Exception:
            log.exception("falha inesperada ao processar o documento %s", document_id)
        finally:
            self._queued.discard(document_id)

    async def drain(self) -> None:
        """Espera tudo o que está na fila (testes e desligamento)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks))

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
