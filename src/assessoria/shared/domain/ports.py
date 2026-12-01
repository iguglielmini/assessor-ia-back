"""Portas comuns a todos os módulos."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Protocol


class Clock(Protocol):
    """Fonte de tempo. Nos testes, um relógio fixo deixa as regras de expiração previsíveis."""

    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class TokenGenerator(Protocol):
    """Gera tokens de sessão (login e widget) e o hash guardado no banco."""

    def new_token(self) -> str: ...
    def hash(self, token: str) -> str: ...
