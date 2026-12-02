"""Persistência dos canais com SQLAlchemy. Segredos e dados pessoais são cifrados e decifrados aqui, na borda."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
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
    WhatsappConnection,
)
from assessoria.shared.domain.privacy import FieldCipher

from .tables import ChannelEventRow, InboundIdRow, TelegramConnectionRow, WhatsappConnectionRow


def _context(company_id: str, column: str, table: str = "channel_telegram") -> str:
    return f"{table}.{column}:{company_id}"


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


class SqlWhatsappRepository:
    def __init__(self, db: AsyncSession, cipher: FieldCipher) -> None:
        self._db = db
        self._cipher = cipher

    def _open(self, company_id: str, column: str, value: str) -> str:
        return self._cipher.decrypt(value, context=_context(company_id, column, "channel_whatsapp"))

    def _seal(self, company_id: str, column: str, value: str) -> str:
        return self._cipher.encrypt(value, context=_context(company_id, column, "channel_whatsapp"))

    def _of(self, row: WhatsappConnectionRow) -> WhatsappConnection:
        cid = row.company_id
        joined = self._open(cid, "joined", row.joined_enc).split("\n") if row.joined_enc else []
        return WhatsappConnection(
            company_id=cid,
            account_sid=self._open(cid, "account_sid", row.account_sid_enc),
            auth_token=self._open(cid, "auth_token", row.auth_token_enc),
            join_code=row.join_code,
            webhook_key=row.webhook_key,
            status=ChannelStatus(row.status),
            saved_at=row.saved_at,
            joined=tuple(n for n in joined if n),
            last_message_at=row.last_message_at,
            error_message=row.error_message,
        )

    async def get(self, company_id: str) -> WhatsappConnection | None:
        row = await self._db.get(WhatsappConnectionRow, company_id, populate_existing=True)
        return self._of(row) if row else None

    async def by_webhook_key(self, key: str) -> WhatsappConnection | None:
        row = await self._db.scalar(select(WhatsappConnectionRow).where(WhatsappConnectionRow.webhook_key == key))
        return self._of(row) if row else None

    async def save(self, connection: WhatsappConnection) -> None:
        cid = connection.company_id
        values = {
            "company_id": cid,
            "account_sid_enc": self._seal(cid, "account_sid", connection.account_sid),
            "auth_token_enc": self._seal(cid, "auth_token", connection.auth_token),
            "join_code": connection.join_code,
            "webhook_key": connection.webhook_key,
            "status": connection.status.value,
            "error_message": connection.error_message,
            "joined_enc": self._seal(cid, "joined", "\n".join(connection.joined)) if connection.joined else None,
            "last_message_at": connection.last_message_at,
            "saved_at": connection.saved_at,
        }
        stmt = insert(WhatsappConnectionRow).values(**values)
        update = {k: getattr(stmt.excluded, k) for k in values if k != "company_id"}
        await self._db.execute(stmt.on_conflict_do_update(index_elements=["company_id"], set_=update))

    async def delete(self, company_id: str) -> None:
        await self._db.execute(delete(WhatsappConnectionRow).where(WhatsappConnectionRow.company_id == company_id))


class SqlInboundIdRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def remember(self, key: str, company_id: str, at: datetime) -> bool:
        stmt = insert(InboundIdRow).values(key=key, company_id=company_id, at=at).on_conflict_do_nothing()
        result = await self._db.execute(stmt.returning(InboundIdRow.key))
        return result.scalar() is not None

    async def forget_before(self, at: datetime) -> None:
        await self._db.execute(delete(InboundIdRow).where(InboundIdRow.at < at))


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
    whatsapp: SqlWhatsappRepository
    inbound_ids: SqlInboundIdRepository
    events: SqlEventRepository

    def __init__(self, session_factory: async_sessionmaker[AsyncSession], cipher: FieldCipher) -> None:
        self._factory = session_factory
        self._cipher = cipher

    async def __aenter__(self) -> Self:
        self._db = self._factory()
        self.telegram = SqlTelegramRepository(self._db, self._cipher)
        self.whatsapp = SqlWhatsappRepository(self._db, self._cipher)
        self.inbound_ids = SqlInboundIdRepository(self._db)
        self.events = SqlEventRepository(self._db)
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self._db.rollback()
        await self._db.close()

    async def commit(self) -> None:
        await self._db.commit()
