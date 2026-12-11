"""Limite de tentativas de login: quantas senhas erradas cabem numa janela e quanto tempo se espera depois.

Duas contagens independentes, cada uma com a sua regra:
- por e-mail: protege uma conta contra quem testa muitas senhas nela, vindo de vários IPs;
- por IP: protege o sistema contra quem testa muitos e-mails a partir do mesmo endereço.

A chave guardada nunca é o e-mail nem o IP em claro: é um índice cego (HMAC) calculado fora daqui.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta


@dataclass(frozen=True, slots=True)
class LoginAttempts:
    """Senhas erradas seguidas de uma chave (e-mail ou IP) desde `first_failure_at`."""

    key: str
    failures: int
    first_failure_at: datetime
    locked_until: datetime | None = None


@dataclass(frozen=True, slots=True)
class ThrottlePolicy:
    """`max_failures` erros dentro de `window` bloqueiam por `base_lock`, dobrando a cada erro a mais até `max_lock`."""

    max_failures: int
    window: timedelta
    base_lock: timedelta
    max_lock: timedelta

    @property
    def enabled(self) -> bool:
        return self.max_failures > 0

    def wait(self, attempts: LoginAttempts | None, now: datetime) -> timedelta | None:
        """Quanto falta para poder tentar de novo, ou None se pode tentar agora."""
        if attempts is None or attempts.locked_until is None or attempts.locked_until <= now:
            return None
        return attempts.locked_until - now

    def after_failure(self, key: str, attempts: LoginAttempts | None, now: datetime) -> LoginAttempts:
        """Conta mais um erro. Erros mais antigos que a janela (e sem bloqueio ativo) recomeçam do zero."""
        expired = (
            attempts is not None and now - attempts.first_failure_at >= self.window and self.wait(attempts, now) is None
        )
        if attempts is None or expired:
            attempts = LoginAttempts(key=key, failures=0, first_failure_at=now)
        failures = attempts.failures + 1
        locked_until = attempts.locked_until
        if self.enabled and failures >= self.max_failures:
            locked_until = now + self.lock_for(failures)
        return replace(attempts, failures=failures, locked_until=locked_until)

    def lock_for(self, failures: int) -> timedelta:
        extra = max(failures - self.max_failures, 0)
        # Limita o expoente: a partir de algumas dobras o teto já foi alcançado.
        lock: timedelta = self.base_lock * (2 ** min(extra, 16))
        return min(lock, self.max_lock)
