"""Persistência dos canais com SQLAlchemy. Token e último chat são cifrados e decifrados aqui, na borda."""

from __future__ import annotations

from collections.abc import Sequence
from types import TracebackType
from typing import Self

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from assessoria.modules.channels.domain.models import (
    ChannelEvent,
    ChannelStatus,
    EventKind,
    TelegramChat,
    TelegramConnection,
)
from assessoria.shared.domain.privacy import FieldCipher

from .tables import ChannelEventRow, TelegramConnectionRow


def _context(company_id: str, column: str) -> str:
    return f"channel_telegram.{column}:{company_id}"


class SqlTelegramRepository:
    def __init__(self, db: AsyncSession, cipher: FieldCipher) -> None:
        self._db = db
        self._cipher = cipher

    async def get(self, company_id: str) -> TelegramConnection | None:
        row = await self._db.get(TelegramConnectionRow, company_id, populate_existing=True)
        if row is None:
            return None
        last_chat = None
        if row.last_chat_enc:
            chat_id, _, name = self._cipher.decrypt(
                row.last_chat_enc, context=_context(company_id, "last_chat")
            ).partition("\n")
            last_chat = TelegramChat(chat_id, name)
        return TelegramConnection(
            company_id=row.company_id,
            token=self._cipher.decrypt(row.token_enc, context=_context(company_id, "token")),
            bot_username=row.bot_username,
            bot_name=row.bot_name,
            status=ChannelStatus(row.status),
            connected_at=row.connected_at,
            update_offset=row.update_offset,
            error_message=row.error_message,
            last_chat=last_chat,
            last_message_at=row.last_message_at,
        )

    async def connected(self) -> Sequence[str]:
        rows = await self._db.scalars(
            select(TelegramConnectionRow.company_id).where(TelegramConnectionRow.status == ChannelStatus.CONNECTED)
        )
        return list(rows)

    async def save(self, connection: TelegramConnection) -> None:
        company_id = connection.company_id
        chat = connection.last_chat
        values = {
            "company_id": company_id,
            "token_enc": self._cipher.encrypt(connection.token, context=_context(company_id, "token")),
            "bot_username": connection.bot_username,
            "bot_name": connection.bot_name,
            "status": connection.status.value,
            "error_message": connection.error_message,
            "update_offset": connection.update_offset,
            "last_chat_enc": (
                self._cipher.encrypt(f"{chat.chat_id}\n{chat.name}", context=_context(company_id, "last_chat"))
                if chat
                else None
            ),
            "last_message_at": connection.last_message_at,
            "connected_at": connection.connected_at,
        }
        stmt = insert(TelegramConnectionRow).values(**values)
        update = {k: getattr(stmt.excluded, k) for k in values if k != "company_id"}
        await self._db.execute(stmt.on_conflict_do_update(index_elements=["company_id"], set_=update))

    async def delete(self, company_id: str) -> None:
        await self._db.execute(delete(TelegramConnectionRow).where(TelegramConnectionRow.company_id == company_id))


class SqlEventRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def add(self, event: ChannelEvent) -> None:
        self._db.add(
            ChannelEventRow(
                id=event.id,
                company_id=event.company_id,
                channel=event.channel,
                kind=event.kind.value,
                summary=event.summary[:200],
                result=event.result[:200] if event.result else None,
                at=event.at,
            )
        )

    async def recent(self, company_id: str, limit: int) -> Sequence[ChannelEvent]:
        rows = await self._db.scalars(
            select(ChannelEventRow)
            .where(ChannelEventRow.company_id == company_id)
            .order_by(ChannelEventRow.at.desc(), ChannelEventRow.id.desc())
            .limit(limit)
        )
        return [ChannelEvent(r.id, r.company_id, r.channel, EventKind(r.kind), r.summary, r.result, r.at) for r in rows]


class SqlChannelsUnitOfWork:
    """Uma sessão do SQLAlchemy por caso de uso. Sem commit explícito, tudo é desfeito."""

    telegram: SqlTelegramRepository
    events: SqlEventRepository

    def __init__(self, session_factory: async_sessionmaker[AsyncSession], cipher: FieldCipher) -> None:
        self._factory = session_factory
        self._cipher = cipher

    async def __aenter__(self) -> Self:
        self._db = self._factory()
        self.telegram = SqlTelegramRepository(self._db, self._cipher)
        self.events = SqlEventRepository(self._db)
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self._db.rollback()
        await self._db.close()

    async def commit(self) -> None:
        await self._db.commit()
