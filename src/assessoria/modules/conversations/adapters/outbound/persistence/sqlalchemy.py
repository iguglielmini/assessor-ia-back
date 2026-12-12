"""Persistência das conversas com SQLAlchemy.

É aqui, na borda, que os dados pessoais são cifrados e decifrados. O domínio só vê texto em
claro; o banco só vê texto cifrado (`*_enc`) e o índice cego (`handle_index`). O contexto da
cifra amarra cada valor à sua linha e coluna (`messages.text:<id>`).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from types import TracebackType
from typing import Any, Self

from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from assessoria.modules.conversations.application.ports import InboxQuery
from assessoria.modules.conversations.domain.models import (
    Author,
    Channel,
    ChatSettings,
    Contact,
    Conversation,
    Handoff,
    HandoffOrigin,
    HandoffReason,
    Media,
    MediaKind,
    Message,
    Mode,
    WidgetSession,
)
from assessoria.shared.domain.memory import (
    CartItem,
    Commitment,
    CommitmentKind,
    ConversationState,
    Correction,
    Product,
    Topic,
)
from assessoria.shared.domain.privacy import BlindIndex, FieldCipher

from .tables import (
    ChatSettingsRow,
    ContactRow,
    ConversationRow,
    ConversationStateRow,
    HandoffRow,
    MessageRow,
    WidgetSessionRow,
)


def normalize_handle(channel: Channel, handle: str) -> str:
    """Mesma pessoa, mesmo índice: telefone só com dígitos, usuário do Telegram em minúsculas."""
    if channel is Channel.WHATSAPP:
        return "".join(c for c in handle if c.isdigit())
    return handle.strip().lower()


def handle_scope(company_id: str, channel: Channel) -> str:
    return f"{company_id}:{channel.value}"


class _Privacy:
    def __init__(self, cipher: FieldCipher, index: BlindIndex) -> None:
        self.cipher = cipher
        self.index = index

    def seal(self, value: str, where: str) -> str:
        return self.cipher.encrypt(value, context=where)

    def open(self, value: str, where: str) -> str:
        return self.cipher.decrypt(value, context=where)

    def handle_index(self, company_id: str, channel: Channel, handle: str) -> str:
        return self.index.compute(normalize_handle(channel, handle), scope=handle_scope(company_id, channel))


class SqlChatSettingsRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def get(self, company_id: str) -> ChatSettings | None:
        row = await self._db.get(ChatSettingsRow, company_id)
        return _settings(row) if row else None

    async def get_by_widget_key(self, widget_key: str) -> ChatSettings | None:
        row = await self._db.scalar(select(ChatSettingsRow).where(ChatSettingsRow.widget_key == widget_key))
        return _settings(row) if row else None

    async def add(self, settings: ChatSettings) -> None:
        self._db.add(
            ChatSettingsRow(
                company_id=settings.company_id,
                assistant_name=settings.assistant_name,
                privacy_policy_url=settings.privacy_policy_url,
                widget_key=settings.widget_key,
                widget_origins=list(settings.widget_origins),
            )
        )

    async def save(self, settings: ChatSettings) -> None:
        await self._db.execute(
            update(ChatSettingsRow)
            .where(ChatSettingsRow.company_id == settings.company_id)
            .values(
                assistant_name=settings.assistant_name,
                privacy_policy_url=settings.privacy_policy_url,
                widget_key=settings.widget_key,
                widget_origins=list(settings.widget_origins),
            )
        )


def _settings(row: ChatSettingsRow) -> ChatSettings:
    return ChatSettings(
        row.company_id, row.assistant_name, row.privacy_policy_url, row.widget_key, tuple(row.widget_origins)
    )


class SqlContactRepository:
    def __init__(self, db: AsyncSession, privacy: _Privacy) -> None:
        self._db = db
        self._p = privacy

    async def get(self, contact_id: str) -> Contact | None:
        row = await self._db.get(ContactRow, contact_id)
        return self._contact(row) if row else None

    async def get_many(self, contact_ids: Sequence[str]) -> dict[str, Contact]:
        if not contact_ids:
            return {}
        rows = await self._db.scalars(select(ContactRow).where(ContactRow.id.in_(contact_ids)))
        return {r.id: self._contact(r) for r in rows}

    async def find(self, company_id: str, channel: Channel, handle: str) -> Contact | None:
        row = await self._db.scalar(
            select(ContactRow).where(
                ContactRow.company_id == company_id,
                ContactRow.channel == channel.value,
                ContactRow.handle_index == self._p.handle_index(company_id, channel, handle),
            )
        )
        return self._contact(row) if row else None

    async def add(self, contact: Contact) -> None:
        self._db.add(ContactRow(**self._fields(contact)))

    async def save(self, contact: Contact) -> None:
        await self._db.execute(update(ContactRow).where(ContactRow.id == contact.id).values(**self._fields(contact)))

    def _fields(self, c: Contact) -> dict[str, object]:
        return {
            "id": c.id,
            "company_id": c.company_id,
            "channel": c.channel.value,
            "handle_enc": self._p.seal(c.handle, f"contacts.handle:{c.id}"),
            "handle_index": self._p.handle_index(c.company_id, c.channel, c.handle),
            "name_enc": self._p.seal(c.name, f"contacts.name:{c.id}"),
            "created_at": c.created_at,
            "privacy_notice_sent_at": c.privacy_notice_sent_at,
        }

    def _contact(self, row: ContactRow) -> Contact:
        return Contact(
            id=row.id,
            company_id=row.company_id,
            channel=Channel(row.channel),
            handle=self._p.open(row.handle_enc, f"contacts.handle:{row.id}"),
            name=self._p.open(row.name_enc, f"contacts.name:{row.id}"),
            created_at=row.created_at,
            privacy_notice_sent_at=row.privacy_notice_sent_at,
        )


class SqlWidgetSessionRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def get_by_token_hash(self, token_hash: str) -> WidgetSession | None:
        row = await self._db.scalar(select(WidgetSessionRow).where(WidgetSessionRow.token_hash == token_hash))
        if row is None:
            return None
        return WidgetSession(row.id, row.company_id, row.contact_id, row.token_hash, row.created_at, row.expires_at)

    async def add(self, session: WidgetSession) -> None:
        self._db.add(
            WidgetSessionRow(
                id=session.id,
                company_id=session.company_id,
                contact_id=session.contact_id,
                token_hash=session.token_hash,
                created_at=session.created_at,
                expires_at=session.expires_at,
            )
        )


class SqlConversationRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def get(self, conversation_id: str) -> Conversation | None:
        row = await self._db.get(ConversationRow, conversation_id, populate_existing=True)
        return _conversation(row) if row else None

    async def list(self, query: InboxQuery) -> Sequence[Conversation]:
        stmt = select(ConversationRow).where(ConversationRow.company_id == query.company_id)
        if query.mode is not None:
            stmt = stmt.where(ConversationRow.mode == query.mode.value)
        if query.assignee_id is not None:
            stmt = stmt.where(ConversationRow.assignee_id == query.assignee_id)
        if query.queue_or_assignee is not None:
            stmt = stmt.where(
                or_(ConversationRow.mode == Mode.QUEUE.value, ConversationRow.assignee_id == query.queue_or_assignee)
            )
        rows = await self._db.scalars(stmt.order_by(ConversationRow.last_message_at.desc()))
        return [_conversation(r) for r in rows]

    async def open_for_contact(self, contact_id: str) -> Conversation | None:
        row = await self._db.scalar(
            select(ConversationRow)
            .where(ConversationRow.contact_id == contact_id, ConversationRow.mode != Mode.CLOSED.value)
            .order_by(ConversationRow.created_at.desc())
            .limit(1)
        )
        return _conversation(row) if row else None

    async def assigned_to(self, company_id: str, user_id: str) -> Sequence[Conversation]:
        rows = await self._db.scalars(
            select(ConversationRow).where(
                ConversationRow.company_id == company_id, ConversationRow.assignee_id == user_id
            )
        )
        return [_conversation(r) for r in rows]

    async def counts(self, company_id: str, start: datetime, end: datetime) -> tuple[int, int]:
        transferred = exists().where(HandoffRow.conversation_id == ConversationRow.id)
        row = (
            await self._db.execute(
                select(func.count(), func.count().filter(~transferred)).where(
                    ConversationRow.company_id == company_id,
                    ConversationRow.created_at >= start,
                    ConversationRow.created_at < end,
                )
            )
        ).one()
        return int(row[0]), int(row[1])

    async def add(self, conversation: Conversation) -> None:
        self._db.add(ConversationRow(**_conversation_fields(conversation)))
        await self._db.flush()

    async def save(self, conversation: Conversation) -> None:
        await self._db.execute(
            update(ConversationRow)
            .where(ConversationRow.id == conversation.id)
            .values(**_conversation_fields(conversation))
        )


def _conversation(row: ConversationRow) -> Conversation:
    return Conversation(
        id=row.id,
        company_id=row.company_id,
        contact_id=row.contact_id,
        channel=Channel(row.channel),
        mode=Mode(row.mode),
        assignee_id=row.assignee_id,
        created_at=row.created_at,
        last_message_at=row.last_message_at,
    )


def _conversation_fields(c: Conversation) -> dict[str, object]:
    return {
        "id": c.id,
        "company_id": c.company_id,
        "contact_id": c.contact_id,
        "channel": c.channel.value,
        "mode": c.mode.value,
        "assignee_id": c.assignee_id,
        "created_at": c.created_at,
        "last_message_at": c.last_message_at,
    }


class SqlMessageRepository:
    def __init__(self, db: AsyncSession, privacy: _Privacy) -> None:
        self._db = db
        self._p = privacy

    async def thread(self, conversation_id: str) -> Sequence[Message]:
        rows = await self._db.scalars(
            select(MessageRow).where(MessageRow.conversation_id == conversation_id).order_by(MessageRow.created_at)
        )
        return [self._message(r) for r in rows]

    async def last_for(self, conversation_ids: Sequence[str]) -> dict[str, Message]:
        if not conversation_ids:
            return {}
        latest = (
            select(MessageRow.conversation_id, func.max(MessageRow.created_at).label("at"))
            .where(MessageRow.conversation_id.in_(conversation_ids))
            .group_by(MessageRow.conversation_id)
            .subquery()
        )
        rows = await self._db.scalars(
            select(MessageRow).join(
                latest,
                (MessageRow.conversation_id == latest.c.conversation_id) & (MessageRow.created_at == latest.c.at),
            )
        )
        return {r.conversation_id: self._message(r) for r in rows}

    async def add(self, message: Message) -> None:
        self._db.add(
            MessageRow(
                id=message.id,
                conversation_id=message.conversation_id,
                company_id=message.company_id,
                author=message.author.value,
                text_enc=self._p.seal(message.text, f"messages.text:{message.id}"),
                author_user_id=message.author_user_id,
                author_name=message.author_name,
                agent_label=message.agent_label,
                created_at=message.created_at,
                media_kind=message.media.kind.value if message.media else None,
                media_size=message.media.size_bytes if message.media else None,
                media_duration=message.media.duration_seconds if message.media else None,
                run_id=message.run_id,
            )
        )
        await self._db.flush()

    def _message(self, row: MessageRow) -> Message:
        return Message(
            id=row.id,
            conversation_id=row.conversation_id,
            company_id=row.company_id,
            author=Author(row.author),
            text=self._p.open(row.text_enc, f"messages.text:{row.id}"),
            created_at=row.created_at,
            author_user_id=row.author_user_id,
            author_name=row.author_name,
            agent_label=row.agent_label,
            media=Media(MediaKind(row.media_kind), row.media_size, row.media_duration) if row.media_kind else None,
            run_id=row.run_id,
        )


class SqlHandoffRepository:
    def __init__(self, db: AsyncSession, privacy: _Privacy) -> None:
        self._db = db
        self._p = privacy

    async def latest_for(self, conversation_ids: Sequence[str]) -> dict[str, Handoff]:
        if not conversation_ids:
            return {}
        rows = await self._db.scalars(
            select(HandoffRow).where(HandoffRow.conversation_id.in_(conversation_ids)).order_by(HandoffRow.at)
        )
        return {r.conversation_id: self._handoff(r) for r in rows}  # o mais recente sobrescreve

    async def add(self, handoff: Handoff) -> None:
        self._db.add(
            HandoffRow(
                id=handoff.id,
                conversation_id=handoff.conversation_id,
                company_id=handoff.company_id,
                origin=handoff.origin.value,
                reason=handoff.reason.value,
                note_enc=self._p.seal(handoff.note, f"handoffs.note:{handoff.id}") if handoff.note else None,
                requested_by_user_id=handoff.requested_by_user_id,
                requested_by_name=handoff.requested_by_name,
                assigned_to_user_id=handoff.assigned_to_user_id,
                at=handoff.at,
                taken_at=handoff.taken_at,
            )
        )
        await self._db.flush()

    async def mark_taken(self, conversation_id: str, at: datetime) -> None:
        pending = (
            select(HandoffRow.id)
            .where(HandoffRow.conversation_id == conversation_id, HandoffRow.taken_at.is_(None))
            .order_by(HandoffRow.at.desc())
            .limit(1)
            .scalar_subquery()
        )
        await self._db.execute(update(HandoffRow).where(HandoffRow.id == pending).values(taken_at=at))

    def _handoff(self, row: HandoffRow) -> Handoff:
        return Handoff(
            id=row.id,
            conversation_id=row.conversation_id,
            company_id=row.company_id,
            origin=HandoffOrigin(row.origin),
            reason=HandoffReason(row.reason),
            note=self._p.open(row.note_enc, f"handoffs.note:{row.id}") if row.note_enc else None,
            requested_by_user_id=row.requested_by_user_id,
            requested_by_name=row.requested_by_name,
            assigned_to_user_id=row.assigned_to_user_id,
            at=row.at,
            taken_at=row.taken_at,
        )


def state_to_json(state: ConversationState) -> dict[str, Any]:
    def pairs(items: Sequence[tuple[str, str]]) -> list[list[str]]:
        return [[n, v] for n, v in items]

    return {
        "topic": {"agentId": state.topic.agent_id, "label": state.topic.label} if state.topic else None,
        "product": ({"name": state.product.name, "variants": pairs(state.product.variants)} if state.product else None),
        "order": state.order,
        "cart": [{"product": i.product, "variants": pairs(i.variants), "quantity": i.quantity} for i in state.cart],
        "commitments": [
            {"kind": c.kind.value, "what": c.what, "by": c.by, "at": c.at.isoformat()} for c in state.commitments
        ],
        "corrections": [
            {"field": c.field, "old": c.old, "new": c.new, "at": c.at.isoformat()} for c in state.corrections
        ],
        "summary": state.summary,
        "summarizedUntil": state.summarized_until,
        "updatedAt": state.updated_at.isoformat() if state.updated_at else None,
    }


def state_from_json(d: dict[str, Any]) -> ConversationState:
    def pairs(items: list[list[str]]) -> tuple[tuple[str, str], ...]:
        return tuple((n, v) for n, v in items)

    topic, product = d.get("topic"), d.get("product")
    return ConversationState(
        topic=Topic(topic["agentId"], topic["label"]) if topic else None,
        product=Product(product["name"], pairs(product["variants"])) if product else None,
        order=d.get("order"),
        cart=tuple(CartItem(i["product"], pairs(i["variants"]), i["quantity"]) for i in d.get("cart", [])),
        commitments=tuple(
            Commitment(CommitmentKind(c["kind"]), c["what"], c["by"], datetime.fromisoformat(c["at"]))
            for c in d.get("commitments", [])
        ),
        corrections=tuple(
            Correction(c["field"], c["old"], c["new"], datetime.fromisoformat(c["at"]))
            for c in d.get("corrections", [])
        ),
        summary=d.get("summary"),
        summarized_until=d.get("summarizedUntil"),
        updated_at=datetime.fromisoformat(d["updatedAt"]) if d.get("updatedAt") else None,
    )


class SqlConversationStateRepository:
    """O estado vai inteiro num campo cifrado: tem texto do cliente e o número do pedido."""

    def __init__(self, db: AsyncSession, privacy: _Privacy) -> None:
        self._db = db
        self._privacy = privacy

    async def get(self, conversation_id: str) -> ConversationState | None:
        row = await self._db.get(ConversationStateRow, conversation_id)
        if row is None:
            return None
        return state_from_json(json.loads(self._privacy.open(row.data_enc, _state_where(conversation_id))))

    async def save(self, company_id: str, conversation_id: str, state: ConversationState) -> None:
        data = json.dumps(state_to_json(state), ensure_ascii=False, separators=(",", ":"))
        sealed = self._privacy.seal(data, _state_where(conversation_id))
        at = state.updated_at or datetime.min.replace(tzinfo=UTC)
        stmt = insert(ConversationStateRow).values(
            conversation_id=conversation_id, company_id=company_id, data_enc=sealed, updated_at=at
        )
        await self._db.execute(
            stmt.on_conflict_do_update(
                index_elements=[ConversationStateRow.conversation_id], set_={"data_enc": sealed, "updated_at": at}
            )
        )


def _state_where(conversation_id: str) -> str:
    return f"conversation_states.data:{conversation_id}"


class SqlConversationUnitOfWork:
    """Uma sessão do SQLAlchemy por caso de uso. Sem commit explícito, tudo é desfeito."""

    chat_settings: SqlChatSettingsRepository
    contacts: SqlContactRepository
    widget_sessions: SqlWidgetSessionRepository
    conversations: SqlConversationRepository
    messages: SqlMessageRepository
    handoffs: SqlHandoffRepository
    states: SqlConversationStateRepository

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], cipher: FieldCipher, index: BlindIndex
    ) -> None:
        self._factory = session_factory
        self._privacy = _Privacy(cipher, index)

    async def __aenter__(self) -> Self:
        self._db = self._factory()
        self.chat_settings = SqlChatSettingsRepository(self._db)
        self.contacts = SqlContactRepository(self._db, self._privacy)
        self.widget_sessions = SqlWidgetSessionRepository(self._db)
        self.conversations = SqlConversationRepository(self._db)
        self.messages = SqlMessageRepository(self._db, self._privacy)
        self.handoffs = SqlHandoffRepository(self._db, self._privacy)
        self.states = SqlConversationStateRepository(self._db, self._privacy)
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self._db.rollback()
        await self._db.close()

    async def commit(self) -> None:
        await self._db.commit()
