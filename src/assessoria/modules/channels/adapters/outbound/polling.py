"""Leitura contínua do Telegram dentro da API, em segundo plano (asyncio).

Um supervisor confere de tempos em tempos quais empresas têm o Telegram conectado e mantém uma
tarefa de leitura para cada uma. A tarefa faz `getUpdates` com espera longa (o Telegram segura o
pedido até chegar mensagem ou passar o tempo) e para sozinha quando a empresa desconecta.

Com várias instâncias da API, só uma deve ler (o Telegram recusa dois leitores no mesmo bot). Para
produção com mais de uma instância, o caminho é o webhook (pendência registrada na decisão 0012).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from sqlalchemy.exc import SQLAlchemyError

from assessoria.modules.channels.application.ports import TelegramUnavailable
from assessoria.modules.channels.application.telegram import TelegramPoller

logger = logging.getLogger(__name__)


class TelegramPolling:
    def __init__(self, poller: TelegramPoller, *, wait_seconds: int = 25, scan_seconds: float = 5.0) -> None:
        self._poller = poller
        self._wait = wait_seconds
        self._scan = scan_seconds
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._supervisor: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._supervisor is None:
            self._supervisor = asyncio.create_task(self._supervise())

    async def close(self) -> None:
        tasks = [t for t in (self._supervisor, *self._tasks.values()) if t is not None]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks.clear()
        self._supervisor = None

    async def _supervise(self) -> None:
        while True:
            try:
                connected = set(await self._poller.connected())
            except (OSError, SQLAlchemyError):
                logger.warning("não foi possível listar os bots do Telegram conectados")
                connected = set(self._tasks)
            for company_id, task in list(self._tasks.items()):
                if task.done():
                    del self._tasks[company_id]
            for company_id in connected - set(self._tasks):
                self._tasks[company_id] = asyncio.create_task(self._read(company_id))
            await asyncio.sleep(self._scan)

    async def _read(self, company_id: str) -> None:
        backoff = 1.0
        while True:
            try:
                if not await self._poller.poll(company_id, self._wait):
                    return  # desconectou ou o token foi recusado
                backoff = 1.0
                await asyncio.sleep(0)  # cede a vez mesmo quando o Telegram responde na hora
            except TelegramUnavailable:
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60.0)
            except Exception:  # a leitura continua mesmo com um erro inesperado
                logger.exception("falha na leitura do Telegram (empresa %s)", company_id)
                await asyncio.sleep(5.0)
