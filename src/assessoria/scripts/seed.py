"""Cria a empresa e as pessoas de demonstração, iguais às da API simulada do front.

Uso: `uv run python -m assessoria.scripts.seed`

Pode rodar de novo sem duplicar: quem já existe (pelo e-mail) é mantido como está.
Em produção, recusa rodar: as senhas de demonstração são públicas no README.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime

from assessoria.config import Settings
from assessoria.modules.identity.adapters.outbound.persistence.sqlalchemy import SqlUnitOfWork
from assessoria.modules.identity.adapters.outbound.security import Argon2PasswordHasher
from assessoria.modules.identity.application.ports import PasswordHasher, UnitOfWorkFactory
from assessoria.modules.identity.domain.models import Company, User
from assessoria.shared.domain.permissions import Role
from assessoria.shared.infrastructure.db import make_engine, make_session_factory

AURORA = Company(id="c_aurora", name="Aurora Calçados", segment="varejo", timezone="America/Sao_Paulo")


@dataclass(frozen=True)
class DemoUser:
    id: str
    name: str
    email: str
    password: str
    role: Role
    must_change_password: bool = False
    active: bool = True


DEMO_USERS = (
    DemoUser("u_italo", "Ítalo Guglielmini", "italo.guglielmini@gmail.com", "demoAdmin", Role.ADMIN),
    DemoUser("u_marina", "Marina Souza", "marina@auroracalcados.com.br", "demo", Role.MANAGER),
    DemoUser("u_bianca", "Bianca Rocha", "bianca@auroracalcados.com.br", "demo", Role.MANAGER),
    DemoUser("u_carlos", "Carlos Nunes", "carlos@auroracalcados.com.br", "demo", Role.AGENT),
    DemoUser("u_diego", "Diego Alves", "diego@auroracalcados.com.br", "vemo-4827-tasu", Role.AGENT, True),
    DemoUser("u_paula", "Paula Teixeira", "paula@auroracalcados.com.br", "demo", Role.AGENT, active=False),
)


async def seed(uow_factory: UnitOfWorkFactory, hasher: PasswordHasher) -> list[str]:
    """Devolve os e-mails criados nesta execução."""
    created: list[str] = []
    now = datetime.now(UTC)
    async with uow_factory() as uow:
        if await uow.companies.get(AURORA.id) is None:
            await uow.companies.add(AURORA)
        for demo in DEMO_USERS:
            if await uow.users.get_by_email(demo.email):
                continue
            await uow.users.add(
                User(
                    id=demo.id,
                    company_id=AURORA.id,
                    name=demo.name,
                    email=demo.email,
                    role=demo.role,
                    password_hash=hasher.hash(demo.password),
                    must_change_password=demo.must_change_password,
                    active=demo.active,
                    created_at=now,
                )
            )
            created.append(demo.email)
        await uow.commit()
    return created


async def main() -> None:  # pragma: no cover - casca de linha de comando
    settings = Settings()
    if settings.is_production:
        raise SystemExit("O seed de demonstração não roda em produção.")
    engine = make_engine(settings.database_url)
    factory = make_session_factory(engine)
    created = await seed(lambda: SqlUnitOfWork(factory), Argon2PasswordHasher())
    await engine.dispose()
    print(f"{len(created)} pessoa(s) criada(s)." if created else "Nada a criar: os dados de demonstração já existem.")


if __name__ == "__main__":  # pragma: no cover
    asyncio.run(main())
