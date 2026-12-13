"""Casos de uso da caixa de conversas da equipe.

Quem vê o quê (CLAUDE.md, regra 4, e a tabela de perfis do front):
- administrador e gerente (`conversations:view_all`): todas as conversas da empresa;
- funcionário: na lista, a fila e as que assumiu; o **texto**, só das que assumiu. Na fila ele
  vê quem é o cliente e o motivo do transbordo, para decidir se assume.
Conversa de outra empresa, ou que a pessoa não pode ver, responde 404: não revela que existe.
Abrir uma conversa com texto gera um registro de auditoria (no máximo um a cada 30 minutos por
pessoa e conversa, porque a tela atualiza a conversa aberta a cada 5 segundos).

**O que precisa de você** (`attention`, para os avisos do front): a fila, para todos os perfis; e,
das conversas da própria pessoa, as que aguardam resposta e as que alguém acabou de transferir para
ela. Só estado e identificação do contato, nunca o texto: o aviso pode aparecer na tela bloqueada.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from assessoria.modules.identity.domain.models import Actor
from assessoria.shared.domain.errors import Conflict, Forbidden, InvalidInput, NotFound
from assessoria.shared.domain.ids import new_id
from assessoria.shared.domain.permissions import Permission
from assessoria.shared.domain.ports import Clock
from assessoria.shared.domain.privacy import AuditAction, AuditEvent, AuditLog

from ..domain.models import (
    HANDOFF_REASON_LABELS,
    MAX_MESSAGE_LENGTH,
    MAX_NOTE_LENGTH,
    Author,
    Contact,
    Conversation,
    Handoff,
    HandoffOrigin,
    HandoffReason,
    Message,
    Mode,
)
from .common import CONVERSATION_NOT_FOUND, Stamper, new_message, not_before
from .ports import (
    ConversationUnitOfWork,
    ConversationUnitOfWorkFactory,
    InboxQuery,
    MessageSender,
    TeamDirectory,
)

AUDIT_WINDOW = timedelta(minutes=30)
HIDDEN_TEXT = "Assuma a conversa para ver as mensagens."
NOTIFY_CUSTOMER_TEXT = "Vou te passar para alguém da nossa equipe, já te respondem por aqui."
#: Vai ao cliente, assinada pela pessoa, quando alguém da equipe assume a conversa.
TAKE_OVER_TEXT = "Oi! Aqui é {name}, da equipe de atendimento. A partir de agora eu sigo com você por aqui."
#: Vai ao cliente quando a conversa volta para o bot, com o nome do assistente das Configurações.
BACK_TO_BOT_TEXT = "Opa, {name} de volta por aqui! Vamos lá: no que mais posso te ajudar?"
BACK_TO_BOT_FALLBACK = "Opa, voltei por aqui! Vamos lá: no que mais posso te ajudar?"
AUTOMATIC_LABEL = "Mensagem automática"


#: Depois de um transbordo direto, o sistema grava a nota e a apresentação de quem recebeu. Se a última
#: mensagem da conversa é desse momento, ninguém escreveu desde a transferência.
TRANSFER_SETTLE = timedelta(seconds=1)


class InboxFilter(StrEnum):
    ALL = "all"
    QUEUE = "queue"
    MINE = "mine"
    BOT = "bot"


@dataclass(frozen=True, slots=True)
class HandoffRequest:
    reason: HandoffReason
    #: "queue" (fila da empresa), "me" (quem está transferindo) ou o id de alguém da equipe.
    assign_to: str
    notify_customer: bool
    note: str | None = None


@dataclass(frozen=True, slots=True)
class PersonRef:
    id: str
    name: str


@dataclass(frozen=True, slots=True)
class ConversationView:
    conversation: Conversation
    contact: Contact
    last_message: Message | None
    assignee: PersonRef | None
    handoff: Handoff | None
    #: Falso quando a pessoa vê a conversa na lista mas não pode ler o texto.
    readable: bool

    @property
    def last_message_text(self) -> str:
        if not self.readable:
            return HIDDEN_TEXT
        return self.last_message.text if self.last_message else ""


class AttentionKind(StrEnum):
    #: Na fila da empresa, esperando alguém assumir.
    QUEUE = "queue"
    #: Com a pessoa, e a última mensagem é do cliente.
    AWAITING_REPLY = "awaiting_reply"
    #: Outra pessoa transferiu para ela, e ninguém escreveu desde então.
    ASSIGNED = "assigned"


_ATTENTION_ORDER = {AttentionKind.QUEUE: 0, AttentionKind.AWAITING_REPLY: 1, AttentionKind.ASSIGNED: 2}


@dataclass(frozen=True, slots=True)
class AttentionItem:
    view: ConversationView
    kind: AttentionKind
    #: Desde quando espera: o transbordo (fila e transferência) ou a última mensagem do cliente.
    since: datetime


@dataclass(frozen=True, slots=True)
class Attention:
    """Da espera mais antiga para a mais nova: a fila primeiro, depois as que aguardam resposta."""

    items: tuple[AttentionItem, ...]

    def count(self, kind: AttentionKind) -> int:
        return sum(1 for item in self.items if item.kind is kind)


@dataclass(frozen=True, slots=True)
class ConversationDetailView:
    summary: ConversationView
    messages: tuple[Message, ...]


class InboxService:
    def __init__(
        self,
        uow: ConversationUnitOfWorkFactory,
        team: TeamDirectory,
        sender: MessageSender,
        audit: AuditLog,
        clock: Clock,
    ) -> None:
        self._uow = uow
        self._team = team
        self._sender = sender
        self._audit = audit
        self._clock = clock

    # ---------- leitura ----------

    async def list_inbox(self, actor: Actor, filter: InboxFilter) -> list[ConversationView]:
        _require(actor, Permission.CONVERSATIONS_HANDLE)
        me = actor.user.id
        company = actor.company.id
        sees_all = Permission.CONVERSATIONS_VIEW_ALL in actor.permissions
        if filter is InboxFilter.QUEUE:
            query = InboxQuery(company, mode=Mode.QUEUE)
        elif filter is InboxFilter.MINE:
            query = InboxQuery(company, assignee_id=me)
        elif filter is InboxFilter.BOT:
            if not sees_all:
                return []
            query = InboxQuery(company, mode=Mode.BOT)
        else:
            query = InboxQuery(company) if sees_all else InboxQuery(company, queue_or_assignee=me)
        async with self._uow() as uow:
            conversations = await uow.conversations.list(query)
            return await self._views(uow, actor, conversations)

    async def attention(self, actor: Actor) -> Attention:
        """O que precisa desta pessoa agora. Gerente e administrador também só veem a fila e as deles:
        o aviso é pessoal, mesmo para quem pode ver todas as conversas."""
        _require(actor, Permission.CONVERSATIONS_HANDLE)
        me = actor.user.id
        async with self._uow() as uow:
            conversations = await uow.conversations.list(InboxQuery(actor.company.id, queue_or_assignee=me))
            views = await self._views(uow, actor, conversations)
        items = [item for view in views if (item := _attention_item(view, me)) is not None]
        items.sort(key=lambda item: (_ATTENTION_ORDER[item.kind], item.since))
        return Attention(tuple(items))

    async def get(self, actor: Actor, conversation_id: str) -> ConversationDetailView:
        _require(actor, Permission.CONVERSATIONS_HANDLE)
        async with self._uow() as uow:
            conversation = await _find(uow, actor, conversation_id)
            detail = await self._detail(uow, actor, conversation)
        if detail.summary.readable:
            await self._audit_view(actor, conversation)
        return detail

    # ---------- ações ----------

    async def handoff(self, actor: Actor, conversation_id: str, request: HandoffRequest) -> ConversationDetailView:
        """Transbordo manual: o bot para de responder e a conversa vai para a fila ou para alguém."""
        _require(actor, Permission.CONVERSATIONS_HANDLE)
        if request.reason in (HandoffReason.RULE, HandoffReason.SECURITY):
            # "Regra de encaminhamento" conta as regras da Recepção no Painel, e "Tentativa de manipulação",
            # os bloqueios da proteção: só o atendimento automático usa.
            raise InvalidInput("Escolha outro motivo.", code="invalid_reason")
        note = (request.note or "").strip() or None
        if note and len(note) > MAX_NOTE_LENGTH:
            raise InvalidInput(f"Use até {MAX_NOTE_LENGTH} caracteres.", code="note_too_long")
        stamp = Stamper(self._clock)
        async with self._uow() as uow:
            conversation = await _find(uow, actor, conversation_id)
            if conversation.mode is not Mode.BOT:
                raise Conflict("A conversa já está com a equipe.", code="invalid_state")
            assignee = await self._resolve_assignee(actor, request.assign_to)

            at = stamp.next()
            conversation = conversation.with_changes(
                mode=Mode.HUMAN if assignee else Mode.QUEUE, assignee_id=assignee.id if assignee else None
            )
            await uow.handoffs.add(
                Handoff(
                    id=new_id("h"),
                    conversation_id=conversation.id,
                    company_id=conversation.company_id,
                    origin=HandoffOrigin.MANUAL,
                    reason=request.reason,
                    note=note,
                    requested_by_user_id=actor.user.id,
                    requested_by_name=actor.user.name,
                    assigned_to_user_id=assignee.id if assignee else None,
                    at=at,
                    taken_at=at if assignee else None,
                )
            )
            label = HANDOFF_REASON_LABELS[request.reason].lower()
            text = f"Transferida por {actor.user.name} · {label}" + (f" · “{note}”" if note else "")
            conversation = await self._post(uow, conversation, new_message(conversation, Author.SYSTEM, text, at))
            outgoing: list[Message] = []
            if request.notify_customer:
                outgoing.append(
                    new_message(
                        conversation, Author.BOT, NOTIFY_CUSTOMER_TEXT, stamp.next(), agent_label=AUTOMATIC_LABEL
                    )
                )
            if assignee:
                outgoing.append(_take_over_message(conversation, assignee, stamp.next()))
            for message in outgoing:
                conversation = await self._post(uow, conversation, message)
            await uow.commit()
            detail = await self._detail(uow, actor, conversation)
        await self._deliver(detail, outgoing)
        return detail

    async def take_over(self, actor: Actor, conversation_id: str) -> ConversationDetailView:
        _require(actor, Permission.CONVERSATIONS_HANDLE)
        async with self._uow() as uow:
            conversation = await _find(uow, actor, conversation_id)
            if conversation.mode is not Mode.QUEUE:
                raise Conflict("Esta conversa não está na fila.", code="invalid_state")
            conversation = conversation.with_changes(mode=Mode.HUMAN, assignee_id=actor.user.id)
            stamp = Stamper(self._clock)
            now = stamp.next()
            await uow.handoffs.mark_taken(conversation.id, now)
            text = f"{actor.user.name} assumiu a conversa"
            conversation = await self._post(uow, conversation, new_message(conversation, Author.SYSTEM, text, now))
            greeting = _take_over_message(conversation, PersonRef(actor.user.id, actor.user.name), stamp.next())
            conversation = await self._post(uow, conversation, greeting)
            await uow.commit()
            detail = await self._detail(uow, actor, conversation)
        await self._deliver(detail, [greeting])
        return detail

    async def return_to_bot(self, actor: Actor, conversation_id: str) -> ConversationDetailView:
        _require(actor, Permission.CONVERSATIONS_HANDLE)
        async with self._uow() as uow:
            conversation = await _find(uow, actor, conversation_id)
            if conversation.mode not in (Mode.QUEUE, Mode.HUMAN):
                raise Conflict("A conversa já está com o bot.", code="invalid_state")
            if Permission.CONVERSATIONS_ASSIGN not in actor.permissions and conversation.assignee_id != actor.user.id:
                raise Forbidden("Só quem assumiu a conversa pode devolvê-la ao bot.")
            conversation = conversation.with_changes(mode=Mode.BOT, assignee_id=None)
            stamp = Stamper(self._clock)
            message = new_message(conversation, Author.SYSTEM, "Conversa devolvida ao bot", stamp.next())
            conversation = await self._post(uow, conversation, message)
            settings = await uow.chat_settings.get(conversation.company_id)
            name = settings.assistant_name.strip() if settings else ""
            text = BACK_TO_BOT_TEXT.format(name=name) if name else BACK_TO_BOT_FALLBACK
            welcome = new_message(conversation, Author.BOT, text, stamp.next(), agent_label=AUTOMATIC_LABEL)
            conversation = await self._post(uow, conversation, welcome)
            await uow.commit()
            detail = await self._detail(uow, actor, conversation)
        await self._deliver(detail, [welcome])
        return detail

    async def send_message(self, actor: Actor, conversation_id: str, text: str) -> ConversationDetailView:
        _require(actor, Permission.CONVERSATIONS_HANDLE)
        text = text.strip()
        if not text:
            raise InvalidInput("Escreva a mensagem antes de enviar.", code="empty_message")
        if len(text) > MAX_MESSAGE_LENGTH:
            raise InvalidInput(f"Use até {MAX_MESSAGE_LENGTH} caracteres.", code="message_too_long")
        async with self._uow() as uow:
            conversation = await _find(uow, actor, conversation_id)
            if conversation.mode is not Mode.HUMAN or conversation.assignee_id != actor.user.id:
                raise Conflict("Assuma a conversa antes de responder.", code="not_assigned")
            message = new_message(
                conversation,
                Author.AGENT,
                text,
                self._clock.now(),
                author_user_id=actor.user.id,
                author_name=actor.user.name,
            )
            conversation = await self._post(uow, conversation, message)
            await uow.commit()
            detail = await self._detail(uow, actor, conversation)
        await self._sender.send(conversation, detail.summary.contact, message)
        return detail

    async def release_assignments(self, company_id: str, user_id: str, user_name: str) -> int:
        """Quem perde o acesso devolve as conversas em atendimento para a fila."""
        async with self._uow() as uow:
            conversations = await uow.conversations.assigned_to(company_id, user_id)
            released = 0
            for conversation in conversations:
                if conversation.mode is not Mode.HUMAN:
                    continue
                conversation = conversation.with_changes(mode=Mode.QUEUE, assignee_id=None)
                text = f"Voltou para a fila: o acesso de {user_name} foi desativado"
                await self._post(uow, conversation, new_message(conversation, Author.SYSTEM, text, self._clock.now()))
                released += 1
            await uow.commit()
            return released

    # ---------- apoio ----------

    async def _deliver(self, detail: ConversationDetailView, messages: Sequence[Message]) -> None:
        """Envia ao cliente, pelo canal, o que foi gravado para ele (sempre depois do commit)."""
        for message in messages:
            await self._sender.send(detail.summary.conversation, detail.summary.contact, message)

    async def _resolve_assignee(self, actor: Actor, assign_to: str) -> PersonRef | None:
        if assign_to == "queue":
            return None
        if assign_to in ("me", actor.user.id):
            return PersonRef(actor.user.id, actor.user.name)
        if Permission.CONVERSATIONS_ASSIGN not in actor.permissions:
            raise Forbidden("Você pode mandar para a fila ou assumir. Para escolher outra pessoa, fale com a gerência.")
        member = await self._team.get(actor.company.id, assign_to)
        if member is None or not member.active:
            raise InvalidInput("Escolha alguém ativo da equipe.", code="invalid_assignee")
        return PersonRef(member.id, member.name)

    async def _post(self, uow: ConversationUnitOfWork, conversation: Conversation, message: Message) -> Conversation:
        message = not_before(conversation, message)
        await uow.messages.add(message)
        conversation = conversation.with_changes(last_message_at=message.created_at)
        await uow.conversations.save(conversation)
        return conversation

    async def _views(
        self, uow: ConversationUnitOfWork, actor: Actor, conversations: Sequence[Conversation]
    ) -> list[ConversationView]:
        ids = [c.id for c in conversations]
        contacts = await uow.contacts.get_many(list({c.contact_id for c in conversations}))
        last = await uow.messages.last_for(ids)
        handoffs = await uow.handoffs.latest_for(ids)
        names = await self._team.names(actor.company.id, list({c.assignee_id for c in conversations if c.assignee_id}))
        return [
            ConversationView(
                conversation=c,
                contact=contacts[c.contact_id],
                last_message=last.get(c.id),
                assignee=PersonRef(c.assignee_id, names.get(c.assignee_id, "")) if c.assignee_id else None,
                handoff=handoffs.get(c.id),
                readable=_can_read(actor, c),
            )
            for c in conversations
        ]

    async def _detail(
        self, uow: ConversationUnitOfWork, actor: Actor, conversation: Conversation
    ) -> ConversationDetailView:
        (summary,) = await self._views(uow, actor, [conversation])
        messages = await uow.messages.thread(conversation.id) if summary.readable else ()
        return ConversationDetailView(summary, tuple(messages))

    async def _audit_view(self, actor: Actor, conversation: Conversation) -> None:
        now = self._clock.now()
        last = await self._audit.last_at(
            company_id=actor.company.id,
            actor_user_id=actor.user.id,
            action=AuditAction.CONVERSATION_VIEWED,
            subject_id=conversation.id,
        )
        if last is not None and now - last < AUDIT_WINDOW:
            return
        await self._audit.record(
            AuditEvent(
                id=new_id("a"),
                company_id=actor.company.id,
                actor_user_id=actor.user.id,
                action=AuditAction.CONVERSATION_VIEWED,
                subject_type="conversation",
                subject_id=conversation.id,
                contact_id=conversation.contact_id,
                reason="atendimento",
                at=now,
            )
        )


def _take_over_message(conversation: Conversation, person: PersonRef, at: datetime) -> Message:
    """Apresenta ao cliente quem vai atender, só pelo primeiro nome."""
    first_name = person.name.split()[0] if person.name.strip() else "alguém da equipe"
    return new_message(
        conversation,
        Author.AGENT,
        TAKE_OVER_TEXT.format(name=first_name),
        at,
        author_user_id=person.id,
        author_name=person.name,
    )


def _attention_item(view: ConversationView, me: str) -> AttentionItem | None:
    conversation, handoff, last = view.conversation, view.handoff, view.last_message
    if conversation.mode is Mode.QUEUE:
        # Transbordo para a fila que ninguém assumiu: espera desde ele. Se a conversa voltou para a fila
        # depois de estar com alguém (acesso desativado), o transbordo é antigo e conta a última mensagem.
        if handoff is not None and handoff.assigned_to_user_id is None and handoff.taken_at is None:
            return AttentionItem(view, AttentionKind.QUEUE, handoff.at)
        return AttentionItem(view, AttentionKind.QUEUE, conversation.last_message_at)
    if conversation.mode is not Mode.HUMAN or conversation.assignee_id != me or last is None:
        return None
    if last.author is Author.CUSTOMER:
        return AttentionItem(view, AttentionKind.AWAITING_REPLY, last.created_at)
    if (
        handoff is not None
        and handoff.assigned_to_user_id == me
        and handoff.requested_by_user_id != me
        and last.created_at - handoff.at < TRANSFER_SETTLE
    ):
        return AttentionItem(view, AttentionKind.ASSIGNED, handoff.at)
    return None


def _require(actor: Actor, permission: Permission) -> None:
    if permission not in actor.permissions:
        raise Forbidden()


def _sees(actor: Actor, conversation: Conversation) -> bool:
    if Permission.CONVERSATIONS_VIEW_ALL in actor.permissions:
        return True
    return conversation.mode is Mode.QUEUE or conversation.assignee_id == actor.user.id


def _can_read(actor: Actor, conversation: Conversation) -> bool:
    if Permission.CONVERSATIONS_VIEW_ALL in actor.permissions:
        return True
    return conversation.assignee_id == actor.user.id


async def _find(uow: ConversationUnitOfWork, actor: Actor, conversation_id: str) -> Conversation:
    conversation = await uow.conversations.get(conversation_id)
    if conversation is None or conversation.company_id != actor.company.id or not _sees(actor, conversation):
        message, code = CONVERSATION_NOT_FOUND
        raise NotFound(message, code=code)
    return conversation
