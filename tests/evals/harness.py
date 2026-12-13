"""O atendimento inteiro, como o cliente vê: widget → conversas → agentes publicados → LangGraph → modelo.

O modelo é o falso dos testes (`brain`), que guarda tudo o que recebeu. Por isso os casos daqui medem
**o que cada etapa recebeu** (o contexto), não se a resposta do modelo de verdade ficou boa: um modelo
falso não lembra nem esquece nada, só responde ao que chega. Se o fato não chega, nenhum modelo acerta.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta

from assessoria.container import Container
from assessoria.modules.agents.domain.models import AgentRun
from assessoria.modules.channels.application.ports import ReceivedAudio, TelegramUpdate
from assessoria.modules.conversations.domain.models import Author, Channel, Conversation, Handoff, Message, Mode
from assessoria.modules.identity.domain.models import Actor
from assessoria.shared.domain.ids import new_id
from assessoria.shared.domain.llm import LlmRequest
from assessoria.shared.domain.memory import ConversationState
from tests.fakes import GOOD_TOKEN, AgentsStore, ConversationStore, FakeProvider, FakeTelegram, FixedClock, MemoryStore

WIDGET = "wk_aurora_demo"

#: Como o modelo falso reconhece cada pedido (pelo esquema da saída estruturada).
ROUTER = "intents"
SEARCH = "query"
SPECIALIST = "needsHuman"


@dataclass(frozen=True, slots=True)
class Turn:
    """Uma mensagem do cliente e o que veio dela."""

    replies: tuple[Message, ...]
    requests: tuple[LlmRequest, ...]

    def of(self, kind: str) -> list[LlmRequest]:
        return [r for r in self.requests if kind in ((r.schema or {}).get("properties") or {})]

    def received(self, kind: str | None = None) -> str:
        """Tudo o que as chamadas (de um tipo, ou todas) receberam, em um texto só."""
        chosen = self.requests if kind is None else self.of(kind)
        return "\n".join(t for r in chosen for t in (r.system, *(m.text for m in r.messages)))

    @property
    def text(self) -> str:
        return "\n".join(m.text for m in self.replies if m.author is not Author.CUSTOMER)


Send = Callable[[str], Awaitable[list[Message]]]


class Customer:
    """Um cliente (chat do site ou Telegram). `say` passa pelo mesmo caminho de uma mensagem de verdade."""

    def __init__(self, chat: EvalChat, send: Send) -> None:
        self._chat = chat
        self._send = send
        self.conversation_id: str | None = None

    async def say(self, text: str) -> Turn:
        start = len(self._chat.llm.calls)
        replies = await self._send(text)
        self.conversation_id = replies[0].conversation_id if replies else self.conversation_id
        return Turn(tuple(replies), tuple(r for _, r in self._chat.llm.calls[start:]))

    async def chat(self, *texts: str) -> list[Turn]:
        return [await self.say(t) for t in texts]

    def conversation(self) -> Conversation:
        assert self.conversation_id is not None
        return self._chat.chats.conversations[self.conversation_id]

    def thread(self) -> list[Message]:
        assert self.conversation_id is not None
        found = [m for m in self._chat.chats.messages.values() if m.conversation_id == self.conversation_id]
        return sorted(found, key=lambda m: m.created_at)

    def preload(self, lines: Sequence[tuple[str, str]]) -> None:
        """Conversa de exemplo pronta: grava as mensagens como se tivessem acontecido, sem chamar o modelo."""
        conversation = self.conversation()
        at = max(conversation.last_message_at, self._chat.clock.now())
        for role, text in lines:
            at += timedelta(seconds=30)
            author = Author.CUSTOMER if role == "customer" else Author.BOT
            label = None if author is Author.CUSTOMER else "Vendas v2"
            company = conversation.company_id
            message = Message(new_id("m"), conversation.id, company, author, text, at, agent_label=label)
            self._chat.chats.messages[message.id] = message
        self._chat.chats.conversations[conversation.id] = replace(conversation, last_message_at=at)
        self._chat.clock.at = at + timedelta(minutes=1)

    def state(self) -> ConversationState | None:
        """O estado estruturado gravado (cifrado no banco de verdade). Na tela da equipe, é o passo 5."""
        assert self.conversation_id is not None
        return self._chat.chats.states.get(self.conversation_id)

    def handoff(self) -> Handoff | None:
        """O transbordo mais recente da conversa."""
        found = [h for h in self._chat.chats.handoffs.values() if h.conversation_id == self.conversation_id]
        return max(found, key=lambda h: h.at) if found else None

    def back_to_bot(self) -> None:
        """A equipe devolve a conversa ao bot (direto no banco em memória)."""
        conversation = self.conversation()
        self._chat.chats.conversations[conversation.id] = replace(conversation, mode=Mode.BOT, assignee_id=None)

    def close(self) -> None:
        """Encerra a conversa (a API ainda não tem a rota; o eval faz direto no banco em memória)."""
        conversation = self.conversation()
        self._chat.chats.conversations[conversation.id] = replace(conversation, mode=Mode.CLOSED)


class EvalChat:
    def __init__(
        self,
        container: Container,
        store: MemoryStore,
        chats: ConversationStore,
        llm: FakeProvider,
        clock: FixedClock,
        telegram: FakeTelegram | None = None,
        agents: AgentsStore | None = None,
    ) -> None:
        self.container = container
        self.store = store
        self.chats = chats
        self.llm = llm
        self.clock = clock
        self.bot = telegram or FakeTelegram()
        self.agents = agents or AgentsStore()
        self._update_id = 0

    async def customer(self, name: str = "Ana Lima") -> Customer:
        """Visitante do chat do site: cada sessão é um contato novo."""
        start = await self.container.customer_chat.start_widget(WIDGET, name)
        chat = self.container.customer_chat
        return Customer(self, lambda text: chat.widget_message(WIDGET, start.token, text))

    def telegram(self, chat_id: str, name: str = "Ana Lima") -> Customer:
        """Cliente do Telegram: volta a ser reconhecido pelo índice cego do chat id."""
        chat = self.container.customer_chat
        return Customer(self, lambda text: chat.receive_from_channel("c_aurora", Channel.TELEGRAM, chat_id, name, text))

    async def speak(self, chat_id: str, transcript: str, seconds: int = 8, name: str = "Ana Lima") -> Turn:
        """Uma nota de voz pelo Telegram, pelo caminho inteiro (decisão 0018): o leitor baixa o áudio, o
        `ModelGateway` transcreve (o modelo falso devolve `transcript`) e o atendimento recebe o texto."""
        admin = self.store.users["u_italo"]
        if "c_aurora" not in await self.container.telegram_poller.connected():
            await self.container.channels.connect_telegram(
                Actor.of(admin, self.store.companies["c_aurora"]), GOOD_TOKEN
            )
        self._update_id += 1
        file_id = f"voz-{self._update_id}"
        self.bot.files[file_id] = b"OggS" + bytes(200)
        self.llm.transcript = transcript
        audio = ReceivedAudio("audio/ogg", 3200, seconds, (file_id,))
        self.bot.pending = [TelegramUpdate(self._update_id, chat_id, name, None, audio=audio)]
        before, calls = set(self.chats.messages), len(self.llm.calls)
        await self.container.telegram_poller.poll("c_aurora", 0)
        created = sorted((m for k, m in self.chats.messages.items() if k not in before), key=lambda m: m.created_at)
        return Turn(tuple(created), tuple(r for _, r in self.llm.calls[calls:]))

    def runs(self) -> list[AgentRun]:
        """Os atendimentos gravados, na ordem."""
        return list(self.agents.runs)

    def manager(self) -> Actor:
        user = self.store.users["u_marina"]
        return Actor.of(user, self.store.companies[user.company_id])

    async def forwarding_rules(self, *rules: str) -> None:
        """Preenche as regras de encaminhamento da Recepção e publica, como a gerente faria na tela."""
        agents, manager = self.container.agents, self.manager()
        router = (await agents.config(manager)).router
        rules_changed = replace(router.handoff_rules, always_human=rules)
        await agents.save_router(manager, replace(router, handoff_rules=rules_changed))
        await agents.publish(manager)

    async def team_view(self, customer: Customer) -> object:
        """O que a equipe recebe ao abrir a conversa (`GET /conversations/{id}`)."""
        assert customer.conversation_id is not None
        return await self.container.inbox.get(self.manager(), customer.conversation_id)


def conversation_state(view: object) -> object | None:
    """O estado estruturado que chega à equipe. None enquanto a API não tiver estado (antes da fatia 2.1)."""
    return getattr(view, "state", None)
