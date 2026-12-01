"""Casos de uso de sessão: entrar, sair, quem sou eu e criar a própria senha."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta

from assessoria.shared.domain.errors import Forbidden, InvalidInput, NotAuthenticated
from assessoria.shared.domain.ids import new_id
from assessoria.shared.domain.ports import Clock

from ..domain.models import Actor, Session
from ..domain.password_policy import check_password
from .ports import PasswordHasher, TokenGenerator, UnitOfWorkFactory

# Verificar contra um hash qualquer quando o e-mail não existe deixa o tempo de resposta igual
# ao de uma senha errada, para não revelar quais e-mails têm conta.
_DUMMY_HASH_INPUT = "senha-que-ninguem-usa-1"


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
    ) -> None:
        self._uow = uow
        self._hasher = hasher
        self._tokens = tokens
        self._clock = clock
        self._ttl = session_ttl
        self._dummy_hash = hasher.hash(_DUMMY_HASH_INPUT)

    async def login(self, email: str, password: str) -> LoginResult:
        async with self._uow() as uow:
            user = await uow.users.get_by_email(email.strip().lower())
            if user is None:
                self._hasher.verify(self._dummy_hash, password)
                raise NotAuthenticated("E-mail ou senha incorretos.", code="invalid_credentials")
            if not self._hasher.verify(user.password_hash, password):
                raise NotAuthenticated("E-mail ou senha incorretos.", code="invalid_credentials")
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
            await uow.commit()
            return LoginResult(Actor.of(user, company), token, self._ttl)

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
