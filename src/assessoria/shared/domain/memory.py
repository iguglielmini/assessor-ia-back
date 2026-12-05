"""Estado estruturado da conversa (CLAUDE.md, "Memória da conversa", regra 2).

O que o atendimento precisa lembrar com precisão: o assunto, o produto e as variações escolhidas, o
pedido, o carrinho, o que foi prometido ou feito e o que o cliente corrigiu. Vai inteiro em toda chamada
da Recepção e dos assistentes e **nunca é resumido**: o histórico em texto pode ser compactado, o
estado não.

Quem atualiza cada campo (docs/ARCHITECTURE.md, "Estado estruturado"):
- regra: `topic` (assistente de maior confiança escolhido), `order` (o redator acha o número no texto
  do cliente), ações feitas pelo sistema (transbordo), `updated_at`;
- modelo: produto, variações e correções (extraídos pela Recepção, na mesma chamada que escolhe o
  assunto) e promessas (listadas pelo assistente que escreveu a resposta);
- só ferramenta: `cart`. Fica vazio até existirem as ferramentas de carrinho.

O estado mora em dois módulos (conversas guarda, agentes usa), por isso fica aqui, sem framework.
Em repouso ele é cifrado inteiro. Para o modelo, os textos dele passam pelo `PiiRedactor` junto com o
histórico, e o pedido vai só como marcador (`[PEDIDO_1]`).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

MAX_VARIANTS = 8
MAX_COMMITMENTS = 20
MAX_CORRECTIONS = 20
MAX_TEXT = 200

#: Nomes que a correção usa para trocar o próprio produto (e não uma variação dele).
_PRODUCT_FIELDS = frozenset({"produto", "product", "modelo do produto"})


def _clean(text: str, limit: int = MAX_TEXT) -> str:
    return " ".join(text.split())[:limit]


@dataclass(frozen=True, slots=True)
class Topic:
    agent_id: str
    label: str


@dataclass(frozen=True, slots=True)
class Product:
    name: str
    #: Variações escolhidas (cor, tamanho, modelo), na ordem em que apareceram. Nome sempre em minúsculas.
    variants: tuple[tuple[str, str], ...] = ()

    def variant(self, name: str) -> str | None:
        key = name.casefold()
        return next((v for n, v in self.variants if n == key), None)

    def with_variant(self, name: str, value: str) -> Product:
        key = name.casefold()
        if any(n == key for n, _ in self.variants):
            return replace(self, variants=tuple((n, value if n == key else v) for n, v in self.variants))
        return replace(self, variants=(*self.variants, (key, value))[:MAX_VARIANTS])


@dataclass(frozen=True, slots=True)
class CartItem:
    product: str
    variants: tuple[tuple[str, str], ...]
    quantity: int


class CommitmentKind(StrEnum):
    PROMISED = "promised"
    DONE = "done"


@dataclass(frozen=True, slots=True)
class Commitment:
    kind: CommitmentKind
    what: str
    #: Quem prometeu ou fez: o nome do assistente, ou "sistema".
    by: str
    at: datetime


@dataclass(frozen=True, slots=True)
class Correction:
    field: str
    old: str
    new: str
    at: datetime


@dataclass(frozen=True, slots=True)
class ConversationState:
    topic: Topic | None = None
    product: Product | None = None
    #: Em repouso, o número do pedido (cifrado com o resto). Para o modelo, só o marcador (`[PEDIDO_1]`);
    #: para a equipe, mascarado (`•••512`). O número só volta a aparecer dentro de uma ferramenta.
    order: str | None = None
    #: Só ferramenta muda (nunca o modelo). Vazio até as ferramentas de carrinho.
    cart: tuple[CartItem, ...] = ()
    commitments: tuple[Commitment, ...] = ()
    corrections: tuple[Correction, ...] = ()
    #: Resumo das mensagens antigas (passo 4 da fatia 2.1).
    summary: str | None = None
    summarized_until: str | None = None
    updated_at: datetime | None = None

    @property
    def empty(self) -> bool:
        return self == EMPTY_STATE

    def texts(self) -> tuple[str, ...]:
        """Os textos livres (sem o pedido), numa ordem fixa, para redigir ou restaurar com `with_texts`."""
        out: list[str] = []
        if self.product is not None:
            out += [self.product.name, *(v for _, v in self.product.variants)]
        out += [c.what for c in self.commitments]
        out += [t for c in self.corrections for t in (c.old, c.new)]
        out += [self.summary] if self.summary is not None else []
        return tuple(out)

    def with_texts(self, texts: Sequence[str]) -> ConversationState:
        it = iter(texts)
        product = self.product
        if product is not None:
            name = next(it)
            product = Product(name, tuple((n, next(it)) for n, _ in product.variants))
        commitments = tuple(replace(c, what=next(it)) for c in self.commitments)
        corrections = tuple(replace(c, old=next(it), new=next(it)) for c in self.corrections)
        summary = next(it) if self.summary is not None else None
        return replace(self, product=product, commitments=commitments, corrections=corrections, summary=summary)


EMPTY_STATE = ConversationState()


@dataclass(frozen=True, slots=True)
class StateUpdate:
    """O que uma execução do agente aprendeu. A regra de `apply` decide como entra no estado."""

    topic: Topic | None = None
    product: Product | None = None
    #: Correções explícitas do cliente: (campo, valor novo). O valor antigo vem do estado.
    corrections: tuple[tuple[str, str], ...] = ()
    #: O que a resposta enviada prometeu fazer.
    promises: tuple[str, ...] = ()
    #: Quem prometeu (nome do assistente ou da junta).
    by: str = ""

    def texts(self) -> tuple[str, ...]:
        out: list[str] = []
        if self.product is not None:
            out += [self.product.name, *(v for _, v in self.product.variants)]
        out += [v for _, v in self.corrections]
        return (*out, *self.promises)

    def with_texts(self, texts: Sequence[str]) -> StateUpdate:
        it = iter(texts)
        product = self.product
        if product is not None:
            name = next(it)
            product = Product(name, tuple((n, next(it)) for n, _ in product.variants))
        corrections = tuple((f, next(it)) for f, _ in self.corrections)
        promises = tuple(next(it) for _ in self.promises)
        return replace(self, product=product, corrections=corrections, promises=promises)

    def map(self, fn: Callable[[str], str]) -> StateUpdate:
        return self.with_texts([fn(t) for t in self.texts()])


#: Nada aprendido (valor padrão dos resultados).
NO_UPDATE = StateUpdate()


def apply(state: ConversationState | None, update: StateUpdate, at: datetime) -> ConversationState:
    """Junta o que a execução aprendeu ao estado. O valor novo substitui o antigo e a troca fica registrada.

    - assunto: o novo substitui;
    - produto: outro produto substitui o anterior; o mesmo produto ganha as variações novas, e variação
      que muda de valor (42 → 41) vira uma correção registrada;
    - correção explícita de uma variação ou do produto troca o valor; de outro campo, só fica registrada;
    - promessas entram no fim, sem repetir, e as mais antigas saem quando passa do limite.
    """
    state = state or EMPTY_STATE
    topic = update.topic or state.topic
    product = state.product
    corrections = list(state.corrections)

    def correct(field: str, old: str, new: str) -> None:
        if old.casefold() != new.casefold():
            corrections.append(Correction(field, old, new, at))

    incoming = _product(update.product)
    if incoming is not None:
        if product is None or product.name.casefold() != incoming.name.casefold():
            product = incoming
        else:
            for name, value in incoming.variants:
                old = product.variant(name)
                if old is not None:
                    correct(name, old, value)
                product = product.with_variant(name, value)
    for field, value in update.corrections:
        field, value = _clean(field).casefold(), _clean(value)
        if not field or not value:
            continue
        if field in _PRODUCT_FIELDS:
            old = product.name if product else ""
            product = Product(value) if product is None else replace(product, name=value)
            correct(field, old, value)
        elif product is not None:
            old = product.variant(field)
            if old is None or old.casefold() != value.casefold():
                correct(field, old or "", value)
            product = product.with_variant(field, value)
        else:
            correct(field, "", value)

    commitments = list(state.commitments)
    known = {c.what.casefold() for c in commitments}
    for promise in update.promises:
        what = _clean(promise)
        if what and what.casefold() not in known:
            known.add(what.casefold())
            commitments.append(Commitment(CommitmentKind.PROMISED, what, _clean(update.by, 80), at))

    new = replace(
        state,
        topic=topic,
        product=product,
        commitments=tuple(commitments[-MAX_COMMITMENTS:]),
        corrections=tuple(corrections[-MAX_CORRECTIONS:]),
    )
    return new if new == state else replace(new, updated_at=at)


def _product(product: Product | None) -> Product | None:
    if product is None or not _clean(product.name):
        return None
    variants: dict[str, str] = {}
    for name, value in product.variants:
        name, value = _clean(name, 40).casefold(), _clean(value, 80)
        if name and value:
            variants[name] = value
    return Product(_clean(product.name), tuple(variants.items())[:MAX_VARIANTS])


def record_done(state: ConversationState | None, what: str, at: datetime) -> ConversationState:
    """Ação feita pelo próprio sistema (transbordo, link enviado): entra por regra, nunca por modelo."""
    state = state or EMPTY_STATE
    done = Commitment(CommitmentKind.DONE, _clean(what), "sistema", at)
    return replace(state, commitments=(*state.commitments, done)[-MAX_COMMITMENTS:], updated_at=at)


def with_order(state: ConversationState | None, order: str, at: datetime) -> ConversationState:
    """O pedido que o cliente citou (achado pelo redator). Pedido novo substitui o anterior."""
    state = state or EMPTY_STATE
    if state.order == order:
        return state
    corrections = state.corrections
    if state.order is not None:
        # Guarda só que o pedido mudou: o número fica no campo, nunca na lista de correções.
        corrections = (*corrections, Correction("pedido", masked(state.order), masked(order), at))[-MAX_CORRECTIONS:]
    return replace(state, order=order, corrections=corrections, updated_at=at)


def masked(order: str) -> str:
    """Como a equipe vê o pedido: só os três últimos dígitos."""
    return f"•••{order[-3:]}"
