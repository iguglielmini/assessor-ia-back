"""Casos de uso de sessão: entrar, sair, quem sou eu e criar a própria senha."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import NoReturn

from assessoria.shared.domain.errors import Forbidden, InvalidInput, NotAuthenticated, RateLimited
from assessoria.shared.domain.ids import new_id
from assessoria.shared.domain.ports import Clock
from assessoria.shared.domain.privacy import BlindIndex

from ..domain.login_throttle import ThrottlePolicy
from ..domain.models import Actor, Session
from ..domain.password_policy import check_password
from .ports import PasswordHasher, TokenGenerator, UnitOfWork, UnitOfWorkFactory

# Verificar contra um hash qualquer quando o e-mail não existe deixa o tempo de resposta igual
# ao de uma senha errada, para não revelar quais e-mails têm conta.
_DUMMY_HASH_INPUT = "senha-que-ninguem-usa-1"


@dataclass(frozen=True, slots=True)
class LoginThrottle:
    """As duas regras do limite de tentativas e o índice cego que transforma e-mail e IP em chave."""

    index: BlindIndex
    by_email: ThrottlePolicy
    by_ip: ThrottlePolicy

    def keys(self, email: str, client_ip: str | None) -> list[tuple[str, ThrottlePolicy]]:
        keys = []
        if self.by_email.enabled:
            keys.append((self.index.compute(email, scope="login:email"), self.by_email))
        if client_ip and self.by_ip.enabled:
            keys.append((self.index.compute(client_ip, scope="login:ip"), self.by_ip))
        return keys


def _too_many_attempts(wait: timedelta) -> RateLimited:
    seconds = max(math.ceil(wait.total_seconds()), 1)
    minutes = math.ceil(seconds / 60)
    when = "1 minuto" if minutes == 1 else f"{minutes} minutos"
    return RateLimited(
        f"Muitas tentativas de entrar. Tente de novo em {when}.",
        code="too_many_login_attempts",
        details={"retryAfter": seconds},
    )


@dataclass(frozen=True, slots=True)
class LoginResult:
    actor: Actor
    #: Token cru, que vai só no cookie httpOnly. O banco guarda o hash.
    token: str
    expires_in: timedelta


class AuthService:
    def __init__(
        self,
        uow: UnitOfWorkFactory,
        hasher: PasswordHasher,
        tokens: TokenGenerator,
        clock: Clock,
        session_ttl: timedelta,
        throttle: LoginThrottle | None = None,
    ) -> None:
        self._uow = uow
        self._throttle = throttle
        self._hasher = hasher
        self._tokens = tokens
        self._clock = clock
        self._ttl = session_ttl
        self._dummy_hash = hasher.hash(_DUMMY_HASH_INPUT)

    async def login(self, email: str, password: str, client_ip: str | None = None) -> LoginResult:
        email = email.strip().lower()
        keys = self._throttle.keys(email, client_ip) if self._throttle else []
        async with self._uow() as uow:
            now = self._clock.now()
            # Bloqueado: recusa antes de verificar a senha, sem contar mais um erro (a espera não cresce
            # só porque alguém insiste durante o bloqueio).
            await self._check_throttle(uow, keys, now)
            user = await uow.users.get_by_email(email)
            if user is None:
                self._hasher.verify(self._dummy_hash, password)
                await self._wrong_password(uow, keys, now)
            if not self._hasher.verify(user.password_hash, password):
                await self._wrong_password(uow, keys, now)
            if not user.active:
                raise Forbidden(
                    "Seu acesso foi desativado. Fale com o administrador da sua empresa.",
                    code="account_disabled",
                )
            company = await uow.companies.get(user.company_id)
            if company is None:  # pragma: no cover - integridade garantida pela chave estrangeira
                raise NotAuthenticated()

            now = self._clock.now()
            token = self._tokens.new_token()
            await uow.sessions.add(
                Session(
                    id=new_id("s"),
                    user_id=user.id,
                    token_hash=self._tokens.hash(token),
                    created_at=now,
                    expires_at=now + self._ttl,
                )
            )
            user = user.with_changes(last_login_at=now)
            await uow.users.save(user)
            # Acertou: zera a contagem do e-mail. A do IP continua, senão quem tem uma conta válida
            # poderia alternar entre ela e o ataque para nunca chegar ao limite do IP.
            if keys and self._throttle and self._throttle.by_email.enabled:
                await uow.login_attempts.delete(keys[0][0])
            await uow.commit()
            return LoginResult(Actor.of(user, company), token, self._ttl)

    async def _check_throttle(self, uow: UnitOfWork, keys: list[tuple[str, ThrottlePolicy]], now: datetime) -> None:
        waits = [w for key, policy in keys if (w := policy.wait(await uow.login_attempts.get(key), now))]
        if waits:
            raise _too_many_attempts(max(waits))

    async def _wrong_password(self, uow: UnitOfWork, keys: list[tuple[str, ThrottlePolicy]], now: datetime) -> NoReturn:
        """Conta o erro em cada chave e grava antes de recusar (sem o commit, o erro sumiria com o rollback)."""
        for key, policy in keys:
            await uow.login_attempts.save(policy.after_failure(key, await uow.login_attempts.get(key), now))
        if keys:
            await uow.commit()
        raise NotAuthenticated("E-mail ou senha incorretos.", code="invalid_credentials")

    async def authenticate(self, token: str | None) -> Actor:
        """Resolve o token do cookie no usuário da sessão. Desativado perde a sessão na hora."""
        if not token:
            raise NotAuthenticated()
        async with self._uow() as uow:
            session = await uow.sessions.get_by_token_hash(self._tokens.hash(token))
            if session is None or not session.is_valid(self._clock.now()):
                raise NotAuthenticated()
            user = await uow.users.get(session.user_id)
            if user is None or not user.active:
                raise NotAuthenticated()
            company = await uow.companies.get(user.company_id)
            if company is None:  # pragma: no cover - integridade garantida pela chave estrangeira
                raise NotAuthenticated()
            return Actor.of(user, company)

    async def logout(self, token: str | None) -> None:
        if not token:
            return
        async with self._uow() as uow:
            session = await uow.sessions.get_by_token_hash(self._tokens.hash(token))
            if session and session.revoked_at is None:
                await uow.sessions.save(replace(session, revoked_at=self._clock.now()))
                await uow.commit()

    async def set_own_password(self, actor: Actor, password: str) -> Actor:
        """Primeiro acesso (ou depois de uma senha redefinida): troca a provisória pela própria."""
        check_password(password)
        if self._hasher.verify(actor.user.password_hash, password):
            raise InvalidInput("Escolha uma senha diferente da provisória.", code="same_password")
        async with self._uow() as uow:
            user = actor.user.with_changes(password_hash=self._hasher.hash(password), must_change_password=False)
            await uow.users.save(user)
            await uow.commit()
            return Actor.of(user, actor.company)
