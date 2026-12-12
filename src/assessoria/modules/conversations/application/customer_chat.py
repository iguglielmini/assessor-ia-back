"""Casos de uso do lado do cliente: o chat do site (widget), o Telegram e, depois, o WhatsApp.

O mesmo `receive` atende todos os canais: muda só quem entrega a mensagem, não a regra.

Privacidade:
- o visitante é identificado por um id aleatório, cifrado e com índice cego como os telefones;
- na primeira mensagem, o assistente manda o aviso de privacidade, e o envio fica registrado;
- o agente só recebe texto redigido (`PiiRedactor`); os marcadores são desfeitos aqui, depois.

Memória da conversa: o estado estruturado é lido aqui, redigido junto com o histórico (mesmo mapa, o
mesmo dado vira o mesmo marcador nos dois) e vai para o agente com o pedido só como marcador. O que
o agente aprendeu volta com marcadores, que são desfeitos antes de gravar: em repouso o estado fica
com os valores de verdade, cifrado.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from assessoria.shared.domain.errors import InvalidInput, NotAuthenticated, NotFound
from assessoria.shared.domain.ids import new_id
from assessoria.shared.domain.memory import EMPTY_STATE, ConversationState, apply, record_done, with_order
from assessoria.shared.domain.ports import Clock, TokenGenerator
from assessoria.shared.domain.privacy import PiiKind, PiiRedactor

from ..domain.models import (
    AUDIO_MARKERS,
    AUDIO_NOTICE_LABEL,
    AUDIO_REPLIES,
    HANDOFF_REASON_LABELS,
    MAX_MESSAGE_LENGTH,
    MEDIA_MARKERS,
    MEDIA_NOTICE_LABEL,
    MEDIA_REFUSED_REPLY,
    AudioProblem,
    Author,
    Channel,
    ChatSettings,
    Contact,
    Conversation,
    Handoff,
    HandoffOrigin,
    Media,
    Message,
    Mode,
    WidgetSession,
)
from .common import Stamper, new_message, not_before
from .ports import (
    AgentInput,
    AgentReply,
    AgentRuntime,
    ConversationUnitOfWork,
    ConversationUnitOfWorkFactory,
    TurnMessage,
)

#: Quantas mensagens anteriores o agente recebe de contexto.
HISTORY_SIZE = 20
DEFAULT_VISITOR_NAME = "Visitante do site"
DEFAULT_CHANNEL_NAMES = {Channel.TELEGRAM: "Cliente do Telegram", Channel.WHATSAPP: "Cliente do WhatsApp"}
PRIVACY_NOTICE_LABEL = "Aviso de privacidade"


@dataclass(frozen=True, slots=True)
class WidgetStart:
    #: Token cru: vai só para o navegador do visitante. O banco guarda o hash.
    token: str
    assistant_name: str


class CustomerChatService:
    def __init__(
        self,
        uow: ConversationUnitOfWorkFactory,
        agent: AgentRuntime,
        redactor: PiiRedactor,
        tokens: TokenGenerator,
        clock: Clock,
        session_ttl: timedelta,
    ) -> None:
        self._uow = uow
        self._agent = agent
        self._redactor = redactor
        self._tokens = tokens
        self._clock = clock
        self._ttl = session_ttl

    async def widget_settings(self, widget_key: str) -> ChatSettings | None:
        async with self._uow() as uow:
            return await uow.chat_settings.get_by_widget_key(widget_key)

    async def start_widget(self, widget_key: str, name: str | None) -> WidgetStart:
        name = (name or "").strip()[:80] or DEFAULT_VISITOR_NAME
        async with self._uow() as uow:
            settings = await _settings(uow, widget_key)
            now = self._clock.now()
            contact = Contact(
                id=new_id("ct"),
                company_id=settings.company_id,
                channel=Channel.INTERNAL,
                handle=new_id("v"),
                name=name,
                created_at=now,
            )
            token = self._tokens.new_token()
            await uow.contacts.add(contact)
            await uow.widget_sessions.add(
                WidgetSession(
                    id=new_id("ws"),
                    company_id=settings.company_id,
                    contact_id=contact.id,
                    token_hash=self._tokens.hash(token),
                    created_at=now,
                    expires_at=now + self._ttl,
                )
            )
            await uow.commit()
            return WidgetStart(token, settings.assistant_name)

    async def widget_message(self, widget_key: str, token: str | None, text: str) -> list[Message]:
        """Mensagem do visitante. Devolve o que ele deve ver de novo (aviso, a própria mensagem, resposta)."""
        async with self._uow() as uow:
            settings, contact = await self._visitor(uow, widget_key, token)
        created = await self.receive(settings, contact, text)
        return [m for m in created if m.author is not Author.SYSTEM]

    async def widget_messages(self, widget_key: str, token: str | None, after: str | None) -> list[Message]:
        """O que o visitante vê da conversa: sem as mensagens internas de sistema."""
        async with self._uow() as uow:
            _, contact = await self._visitor(uow, widget_key, token)
            conversation = await uow.conversations.open_for_contact(contact.id)
            if conversation is None:
                return []
            thread = [m for m in await uow.messages.thread(conversation.id) if m.author is not Author.SYSTEM]
            return _after(thread, after)

    async def receive_from_channel(
        self, company_id: str, channel: Channel, handle: str, name: str, text: str
    ) -> list[Message]:
        """Mensagem que chegou pelo Telegram ou pelo WhatsApp. O contato é achado pelo índice cego do
        identificador no canal (chat id, telefone) e criado na primeira mensagem."""
        settings, contact = await self._channel_contact(company_id, channel, handle, name)
        return await self.receive(settings, contact, text)

    async def receive_media_from_channel(
        self, company_id: str, channel: Channel, handle: str, name: str, media: Sequence[Media], caption: str | None
    ) -> list[Message]:
        """Foto, vídeo ou arquivo pelo Telegram ou pelo WhatsApp (decisão 0017). Nada foi baixado: chega só
        o tipo e o tamanho. Cada arquivo vira um marcador fixo no histórico; a legenda, se houver, é
        atendida como uma mensagem comum; por fim vai o aviso de segurança, sempre (mesmo com a equipe),
        para o cliente saber que o arquivo não foi visto e não mandar documento pessoal."""
        caption = (caption or "").strip()
        if len(caption) > MAX_MESSAGE_LENGTH:
            raise InvalidInput(f"Use até {MAX_MESSAGE_LENGTH} caracteres.", code="message_too_long")
        settings, contact = await self._channel_contact(company_id, channel, handle, name)
        stamp = Stamper(self._clock)
        created: list[Message] = []
        async with self._uow() as uow:
            conversation, contact, _ = await self._open(uow, settings, contact, stamp, created)
            for item in media:
                marker = new_message(conversation, Author.CUSTOMER, MEDIA_MARKERS[item.kind], stamp.next(), media=item)
                conversation = await _post(uow, conversation, marker, created)
            await uow.commit()
        if caption:
            created += await self.receive(settings, contact, caption)
        async with self._uow() as uow:
            current = await uow.conversations.get(conversation.id) or conversation
            notice = new_message(
                current, Author.BOT, MEDIA_REFUSED_REPLY, Stamper(self._clock).next(), agent_label=MEDIA_NOTICE_LABEL
            )
            await _post(uow, current, notice, created)
            await uow.commit()
        return created

    async def receive_audio_from_channel(
        self,
        company_id: str,
        channel: Channel,
        handle: str,
        name: str,
        audio: Media,
        transcript: str | None,
        problem: AudioProblem | None = None,
    ) -> list[Message]:
        """Áudio pelo Telegram ou pelo WhatsApp (decisão 0018). O áudio já foi transcrito e descartado.

        Com transcrição, ela é atendida como uma mensagem escrita: passa pelo `PiiRedactor` antes do agente
        (o CPF falado chega mascarado) e fica cifrada no banco, marcada como áudio. Sem transcrição (falha
        nos dois provedores, texto vazio, áudio longo demais), fica um marcador fixo, o cliente recebe o
        pedido para escrever e **o agente não responde**.
        """
        text = (transcript or "").strip()
        settings, contact = await self._channel_contact(company_id, channel, handle, name)
        if text:
            # Fala de mais de 4000 caracteres não cabe em 3 minutos; se vier, guarda o começo.
            return await self.receive(settings, contact, text[:MAX_MESSAGE_LENGTH], media=audio)
        problem = problem or AudioProblem.FAILED
        stamp = Stamper(self._clock)
        created: list[Message] = []
        async with self._uow() as uow:
            conversation, contact, _ = await self._open(uow, settings, contact, stamp, created)
            marker = new_message(conversation, Author.CUSTOMER, AUDIO_MARKERS[problem], stamp.next(), media=audio)
            conversation = await _post(uow, conversation, marker, created)
            reply = new_message(
                conversation, Author.BOT, AUDIO_REPLIES[problem], stamp.next(), agent_label=AUDIO_NOTICE_LABEL
            )
            await _post(uow, conversation, reply, created)
            await uow.commit()
        return created

    async def _channel_contact(
        self, company_id: str, channel: Channel, handle: str, name: str
    ) -> tuple[ChatSettings, Contact]:
        async with self._uow() as uow:
            settings = await uow.chat_settings.get(company_id)
            if settings is None:
                raise NotFound("O atendimento desta empresa não está configurado.", code="chat_settings_missing")
            contact = await uow.contacts.find(company_id, channel, handle)
            if contact is None:
                contact = Contact(
                    id=new_id("ct"),
                    company_id=company_id,
                    channel=channel,
                    handle=handle,
                    name=name.strip()[:80] or DEFAULT_CHANNEL_NAMES.get(channel, "Cliente"),
                    created_at=self._clock.now(),
                )
                await uow.contacts.add(contact)
                await uow.commit()
        return settings, contact

    async def receive(
        self, settings: ChatSettings, contact: Contact, text: str, media: Media | None = None
    ) -> list[Message]:
        """Regra comum a todos os canais: grava a mensagem do cliente e, se a conversa está com o bot, responde.

        `media` marca a mensagem que veio de um áudio (o texto é a transcrição).

        O agente roda **fora** de transação: ele pode levar segundos (modelo de linguagem). Primeiro a
        mensagem do cliente é gravada; depois o agente responde; por fim a resposta é gravada só se a
        conversa ainda estiver com o bot (alguém da equipe pode ter assumido no meio).
        """
        text = text.strip()
        if not text:
            raise InvalidInput("Escreva a mensagem antes de enviar.", code="empty_message")
        if len(text) > MAX_MESSAGE_LENGTH:
            raise InvalidInput(f"Use até {MAX_MESSAGE_LENGTH} caracteres.", code="message_too_long")

        stamp = Stamper(self._clock)
        async with self._uow() as uow:
            incoming = await self._store_incoming(uow, settings, contact, text, stamp, media)
            await uow.commit()
        if incoming.agent_input is None:
            return incoming.created

        reply = await self._agent.reply(incoming.agent_input)

        async with self._uow() as uow:
            conversation = await uow.conversations.get(incoming.conversation_id)
            if conversation is None or conversation.mode is not Mode.BOT:
                return incoming.created  # a equipe assumiu enquanto o agente pensava: a resposta é descartada
            created = await self._store_reply(uow, conversation, reply, incoming.restore, stamp)
            await uow.commit()
        return incoming.created + created

    async def _store_incoming(
        self,
        uow: ConversationUnitOfWork,
        settings: ChatSettings,
        contact: Contact,
        text: str,
        stamp: Stamper,
        media: Media | None = None,
    ) -> _Incoming:
        created: list[Message] = []
        conversation, contact, history = await self._open(uow, settings, contact, stamp, created)
        conversation = await _post(
            uow, conversation, new_message(conversation, Author.CUSTOMER, text, stamp.next(), media=media), created
        )
        if conversation.mode is not Mode.BOT:
            return _Incoming(conversation.id, created, None, None)  # com a equipe: a pessoa responde pela caixa

        context = [m for m in history if m.author is not Author.SYSTEM][-HISTORY_SIZE:]
        state = await self._remember_order(uow, conversation, text)
        texts = state.texts()
        redaction = self._redactor.redact(*(m.text for m in context), *texts, text)
        lines, rest = redaction.texts[: len(context)], redaction.texts[len(context) : -1]
        view = state.with_texts(rest)
        if state.order is not None:
            # O número nunca vai ao modelo: só o marcador, que o `restore` desfaz na resposta.
            view = replace(view, order=redaction.mark(PiiKind.PEDIDO, state.order))
        agent_input = AgentInput(
            company_id=contact.company_id,
            conversation_id=conversation.id,
            history=tuple(TurnMessage(m.author, t) for m, t in zip(context, lines, strict=True)),
            text=redaction.texts[-1],
            state=view,
        )
        return _Incoming(conversation.id, created, agent_input, redaction.restore)

    async def _open(
        self,
        uow: ConversationUnitOfWork,
        settings: ChatSettings,
        contact: Contact,
        stamp: Stamper,
        created: list[Message],
    ) -> tuple[Conversation, Contact, Sequence[Message]]:
        """A conversa aberta do contato (ou uma nova) e, na primeira mensagem, o aviso de privacidade.
        Devolve também o contato atualizado e o histórico de antes."""
        existing = await uow.conversations.open_for_contact(contact.id)
        history: Sequence[Message] = ()
        if existing is None:
            at = stamp.next()
            conversation = Conversation(
                id=new_id("c"),
                company_id=contact.company_id,
                contact_id=contact.id,
                channel=contact.channel,
                mode=Mode.BOT,
                assignee_id=None,
                created_at=at,
                last_message_at=at,
            )
            await uow.conversations.add(conversation)
        else:
            conversation = existing
            history = await uow.messages.thread(conversation.id)

        if contact.privacy_notice_sent_at is None:
            at = stamp.next()
            notice = new_message(
                conversation, Author.BOT, settings.privacy_notice(), at, agent_label=PRIVACY_NOTICE_LABEL
            )
            conversation = await _post(uow, conversation, notice, created)
            contact = _with_notice(contact, at)
            await uow.contacts.save(contact)
        return conversation, contact, history

    async def _remember_order(
        self, uow: ConversationUnitOfWork, conversation: Conversation, text: str
    ) -> ConversationState:
        """Lê o estado da conversa e, se o cliente citou um pedido, guarda (regra, sem modelo)."""
        state = await uow.states.get(conversation.id) or EMPTY_STATE
        orders = list(self._redactor.redact(text).originals(PiiKind.PEDIDO).values())
        if orders:
            remembered = with_order(state, orders[-1], self._clock.now())
            if remembered != state:
                await uow.states.save(conversation.company_id, conversation.id, remembered)
            state = remembered
        return state

    async def _store_reply(
        self,
        uow: ConversationUnitOfWork,
        conversation: Conversation,
        reply: AgentReply,
        restore: Callable[[str], str] | None,
        stamp: Stamper,
    ) -> list[Message]:
        created: list[Message] = []
        text = restore(reply.text) if restore else reply.text
        bot = new_message(conversation, Author.BOT, text, stamp.next(), agent_label=reply.label, run_id=reply.run_id)
        conversation = await _post(uow, conversation, bot, created)
        before = await uow.states.get(conversation.id)
        update = reply.state_update.map(restore) if restore else reply.state_update
        state = apply(before, update, self._clock.now())
        if reply.handoff_reason is not None:
            at = stamp.next()
            conversation = conversation.with_changes(mode=Mode.QUEUE, assignee_id=None)
            await uow.handoffs.add(
                Handoff(
                    id=new_id("h"),
                    conversation_id=conversation.id,
                    company_id=conversation.company_id,
                    origin=HandoffOrigin.AUTO,
                    reason=reply.handoff_reason,
                    note=reply.handoff_note,
                    requested_by_user_id=None,
                    requested_by_name=None,
                    assigned_to_user_id=None,
                    at=at,
                )
            )
            label = HANDOFF_REASON_LABELS[reply.handoff_reason].lower()
            await _post(
                uow,
                conversation,
                new_message(conversation, Author.SYSTEM, f"Transbordo automático · {label}", at),
                created,
            )
            state = record_done(state, f"passou a conversa para a equipe ({reply.handoff_note or label})", at)
        if state != (before or EMPTY_STATE):
            await uow.states.save(conversation.company_id, conversation.id, state)
        return created

    async def _visitor(
        self, uow: ConversationUnitOfWork, widget_key: str, token: str | None
    ) -> tuple[ChatSettings, Contact]:
        settings = await _settings(uow, widget_key)
        session = await uow.widget_sessions.get_by_token_hash(self._tokens.hash(token)) if token else None
        if session is None or session.company_id != settings.company_id or not session.is_valid(self._clock.now()):
            raise NotAuthenticated(
                "Sua conversa expirou. Recarregue a página para começar outra.", code="widget_session_invalid"
            )
        contact = await uow.contacts.get(session.contact_id)
        if contact is None:  # pragma: no cover - integridade garantida pela chave estrangeira
            raise NotAuthenticated(code="widget_session_invalid")
        return settings, contact


async def _settings(uow: ConversationUnitOfWork, widget_key: str) -> ChatSettings:
    settings = await uow.chat_settings.get_by_widget_key(widget_key)
    if settings is None:
        raise NotFound("Este chat não está disponível.", code="widget_not_found")
    return settings


@dataclass(frozen=True, slots=True)
class _Incoming:
    conversation_id: str
    created: list[Message]
    #: None quando a conversa está com a equipe: o agente não responde.
    agent_input: AgentInput | None
    restore: Callable[[str], str] | None


async def _post(
    uow: ConversationUnitOfWork, conversation: Conversation, message: Message, created: list[Message]
) -> Conversation:
    """Grava a mensagem e avança `last_message_at`. Devolve a conversa atualizada."""
    message = not_before(conversation, message)
    await uow.messages.add(message)
    conversation = conversation.with_changes(last_message_at=message.created_at)
    await uow.conversations.save(conversation)
    created.append(message)
    return conversation


def _with_notice(contact: Contact, at: datetime) -> Contact:
    return replace(contact, privacy_notice_sent_at=at)


def _after(thread: list[Message], after: str | None) -> list[Message]:
    if after is None:
        return thread
    for i, message in enumerate(thread):
        if message.id == after:
            return thread[i + 1 :]
    return thread
