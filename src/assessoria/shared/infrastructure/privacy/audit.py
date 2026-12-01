"""Registro de auditoria no Postgres.

Usa uma sessão própria e grava na hora: o acesso a dado pessoal fica registrado mesmo quando
o caso de uso só lê e não tem nada para gravar.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from assessoria.shared.domain.privacy import AuditAction, AuditEvent

from .tables import AuditEventRow


class SqlAuditLog:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = session_factory

    async def record(self, event: AuditEvent) -> None:
        async with self._factory() as db:
            db.add(
                AuditEventRow(
                    id=event.id,
                    company_id=event.company_id,
                    actor_user_id=event.actor_user_id,
                    action=event.action.value,
                    subject_type=event.subject_type,
                    subject_id=event.subject_id,
                    contact_id=event.contact_id,
                    reason=event.reason,
                    at=event.at,
                )
            )
            await db.commit()

    async def last_at(
        self, *, company_id: str, actor_user_id: str, action: AuditAction, subject_id: str
    ) -> datetime | None:
        async with self._factory() as db:
            return await db.scalar(
                select(func.max(AuditEventRow.at)).where(
                    AuditEventRow.company_id == company_id,
                    AuditEventRow.actor_user_id == actor_user_id,
                    AuditEventRow.action == action.value,
                    AuditEventRow.subject_id == subject_id,
                )
            )
