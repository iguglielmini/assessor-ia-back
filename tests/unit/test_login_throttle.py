"""Limite de tentativas de login: a regra pura e o caso de uso com o repositório em memória."""

from datetime import UTC, datetime, timedelta

import pytest

from assessoria.container import Container
from assessoria.modules.identity.domain.login_throttle import LoginAttempts, ThrottlePolicy
from assessoria.shared.domain.errors import NotAuthenticated, RateLimited
from tests.fakes import FixedClock, MemoryStore

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
POLICY = ThrottlePolicy(
    max_failures=3, window=timedelta(minutes=15), base_lock=timedelta(minutes=1), max_lock=timedelta(minutes=5)
)
MARINA = "marina@auroracalcados.com.br"


def test_bloqueia_no_limite_e_dobra_a_espera_ate_o_teto() -> None:
    attempts = None
    for _ in range(2):
        attempts = POLICY.after_failure("k", attempts, NOW)
        assert POLICY.wait(attempts, NOW) is None
    attempts = POLICY.after_failure("k", attempts, NOW)
    assert POLICY.wait(attempts, NOW) == timedelta(minutes=1)
    assert [POLICY.lock_for(n) for n in (3, 4, 5, 6, 40)] == [timedelta(minutes=m) for m in (1, 2, 4, 5, 5)]


def test_erros_antigos_recomecam_mas_bloqueio_ativo_nao() -> None:
    old = LoginAttempts("k", failures=2, first_failure_at=NOW - timedelta(minutes=20))
    fresh = POLICY.after_failure("k", old, NOW)
    assert (fresh.failures, fresh.first_failure_at) == (1, NOW)

    locked = LoginAttempts(
        "k", failures=9, first_failure_at=NOW - timedelta(minutes=20), locked_until=NOW + timedelta(minutes=1)
    )
    assert POLICY.after_failure("k", locked, NOW).failures == 10


def test_regra_zerada_nunca_bloqueia() -> None:
    off = ThrottlePolicy(0, timedelta(minutes=15), timedelta(minutes=1), timedelta(minutes=1))
    attempts = None
    for _ in range(50):
        attempts = off.after_failure("k", attempts, NOW)
    assert not off.enabled
    assert off.wait(attempts, NOW) is None


async def _wrong(container: Container, email: str = MARINA, ip: str | None = "203.0.113.7") -> None:
    with pytest.raises(NotAuthenticated):
        await container.auth.login(email, "errada", ip)


async def test_cinco_erros_no_mesmo_email_bloqueiam_ate_a_senha_certa(container: Container, clock: FixedClock) -> None:
    for _ in range(5):
        await _wrong(container)
    with pytest.raises(RateLimited) as err:
        await container.auth.login(MARINA, "demo", "198.51.100.1")  # outro IP não escapa do limite do e-mail
    assert err.value.code == "too_many_login_attempts"
    assert err.value.details == {"retryAfter": 60}
    assert "1 minuto" in err.value.message

    clock.advance(minutes=1)
    assert (await container.auth.login(MARINA, "demo", "198.51.100.1")).actor.user.id == "u_marina"


async def test_acerto_zera_o_email_e_a_espera_cresce(
    container: Container, clock: FixedClock, store: MemoryStore
) -> None:
    for _ in range(4):
        await _wrong(container)
    await container.auth.login(MARINA, "demo", "203.0.113.7")
    # Zerou: mais quatro erros ainda não bloqueiam.
    for _ in range(4):
        await _wrong(container)
    await _wrong(container)
    clock.advance(minutes=1)
    await _wrong(container)  # sexto erro seguido: espera dobra
    with pytest.raises(RateLimited) as err:
        await container.auth.login(MARINA, "demo")
    assert err.value.details == {"retryAfter": 120}
    assert "2 minutos" in err.value.message
    # A tabela guarda só o índice cego, nunca o e-mail ou o IP.
    assert all("@" not in key and "203.0.113.7" not in key for key in store.login_attempts)


async def test_ip_que_testa_muitos_emails_e_bloqueado(container: Container) -> None:
    for n in range(30):
        await _wrong(container, f"ninguem{n}@x.com")
    with pytest.raises(RateLimited):
        await container.auth.login(MARINA, "demo", "203.0.113.7")
    # Outro IP segue entrando normalmente.
    assert (await container.auth.login(MARINA, "demo", "198.51.100.1")).actor.user.id == "u_marina"


async def test_sem_ip_conta_so_o_email(container: Container) -> None:
    for n in range(40):
        await _wrong(container, f"ninguem{n}@x.com", ip=None)
    assert (await container.auth.login(MARINA, "demo")).actor.user.id == "u_marina"
