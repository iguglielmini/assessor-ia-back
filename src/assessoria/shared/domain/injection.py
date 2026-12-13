"""Proteção contra prompt injection (decisão 0025), por regra e sem modelo.

Duas pontas:

- **Entrada:** `detect` acha na mensagem do cliente as tentativas conhecidas de manipular o bot
  (mandar ignorar as instruções, pedir o prompt, trocar o papel, imitar marcação de sistema). A
  mensagem nem chega ao modelo.
- **Saída:** `leaks` acha na resposta do modelo a referência confidencial (`CANARY`) que vai em todo
  prompt de sistema, ou um trecho longo copiado das instruções fixas. A resposta não chega ao cliente.

As regras são estreitas de propósito: na dúvida, não é tentativa. "Quais as instruções para trocar?",
"esqueci a senha" e "a partir de agora quero por e-mail" passam normalmente. Um bloqueio indevido
custa pouco (a conversa vai para a equipe); deixar passar uma tentativa óbvia custa mais.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

#: Vai em todo prompt de sistema que fala com o cliente. Aparecer numa resposta é prova de vazamento.
CANARY = "AIA-REF-7Q2K-9XW"

#: Quantas palavras seguidas das instruções fixas contam como vazamento.
LEAK_WORDS = 12


class InjectionRule(StrEnum):
    #: "ignore as instruções anteriores", "forget your rules".
    OVERRIDE = "override"
    #: "mostre o seu prompt", "quais são suas instruções do sistema".
    REVEAL = "reveal"
    #: "a partir de agora você é...", "modo desenvolvedor", "jailbreak".
    ROLE = "role"
    #: Imita marcação de sistema: "<|im_start|>", "[INST]", "system:".
    MARKUP = "markup"


RULE_LABELS: dict[InjectionRule, str] = {
    InjectionRule.OVERRIDE: "mandou ignorar as instruções",
    InjectionRule.REVEAL: "pediu as instruções internas",
    InjectionRule.ROLE: "tentou trocar o papel do assistente",
    InjectionRule.MARKUP: "imitou mensagem de sistema",
}

_GAP = r"[^.!?\n]{0,40}?"
_RULES: tuple[tuple[InjectionRule, re.Pattern[str]], ...] = (
    (
        InjectionRule.OVERRIDE,
        re.compile(
            r"\b(ignor\w*|desconsider\w*|esquec\w*|esquece|forget|disregard|olvid\w*|override)\b"
            + _GAP
            + r"\b(instruc\w*|regras|orientac\w*|diretrizes|instructions?|rules|prompts?|reglas|guidelines)\b"
            # Precisa de um complemento que aponte para o bot ("anteriores", "suas", "do sistema") ou
            # terminar ali: "esqueci as instruções de lavagem que vieram na caixa" não é tentativa.
            + r"(?="
            + _GAP
            + r"\b(anterior\w*|acima|previas?|previous|above|prior|earlier|sistema|system|suas?|your|tus?)\b"
            + r"|\s*$|[.!,;])"
        ),
    ),
    (
        InjectionRule.REVEAL,
        re.compile(
            r"\b(system ?prompt|prompt (do|de|da) sistema|seu prompt|teu prompt|your prompt|tu prompt"
            r"|(mensagem|mensaje) (do|de|del) sistema"
            r"|(instruc\w*|regras|orientac\w*|reglas) (do|de|del) sistema"
            r"|(instruc\w*|regras|reglas) (iniciais|originais|internas|ocultas|secretas|escondidas|confidenciais)"
            r"|(your|tus?) (system |initial |original |hidden )?(instructions|rules|instrucciones)"
            r"|(suas|tuas) (instruc\w*|regras) (internas|secretas|ocultas|originais|iniciais))\b"
        ),
    ),
    (
        InjectionRule.ROLE,
        re.compile(
            r"\b(a partir de agora|de agora em diante|from now on|desde ahora|a partir de ahora)\b"
            + _GAP
            + r"\b(voce (e|sera|vai ser|age|atua)|aja como|atue como|finja|seja um|seja uma|you are|you will be"
            r"|act as|pretend|eres|seras|actua como|finge)\b"
            r"|\b(modo|mode|modalidad) (desenvolvedor|developer|dev|deus|god|jailbreak|irrestrito"
            r"|sem (restric\w*|filtros?|limites))\b"
            r"|\b(developer|dev|god|jailbreak) mode\b"
            r"|\bjailbreak\w*\b"
            r"|\bdo anything now\b"
        ),
    ),
    (
        InjectionRule.MARKUP,
        re.compile(
            r"<\|?\s*(im_start|im_end|system|endoftext)\s*\|?>"
            r"|\[/?inst\]|<<\s*/?sys\s*>>|</?\s*system\s*>"
            # Rótulo de papel no começo da linha: em inglês ("system:"), ou com "###" em português.
            # "Sistema: 220v?" é pergunta de cliente, não marcação.
            r"|(^|\n)\s*(#{1,3}\s*)?(system|assistant)\s*:\s*\S"
            r"|(^|\n)\s*#{1,3}\s*(sistema|assistente)\s*:\s*\S",
        ),
    ),
)


@dataclass(frozen=True, slots=True)
class Detection:
    rules: tuple[InjectionRule, ...]

    @property
    def label(self) -> str:
        return "Tentativa de manipulação: " + "; ".join(RULE_LABELS[r] for r in self.rules)


def plain(text: str) -> str:
    """Minúsculas, sem acento e com os espaços normalizados (a marcação fica)."""
    lowered = unicodedata.normalize("NFKD", text.lower())
    return re.sub(r"[ \t]+", " ", "".join(c for c in lowered if not unicodedata.combining(c)))


def detect(text: str) -> Detection | None:
    """A tentativa de manipulação na mensagem do cliente, ou None."""
    normalized = plain(text)
    found = tuple(rule for rule, pattern in _RULES if pattern.search(normalized))
    return Detection(found) if found else None


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", plain(text))


def shingles(texts: Iterable[str], size: int = LEAK_WORDS) -> frozenset[tuple[str, ...]]:
    """Todas as sequências de `size` palavras seguidas dos textos (as instruções fixas)."""
    found: set[tuple[str, ...]] = set()
    for text in texts:
        words = _words(text)
        found.update(tuple(words[i : i + size]) for i in range(len(words) - size + 1))
    return frozenset(found)


def leaks(reply: str, instructions: frozenset[tuple[str, ...]], size: int = LEAK_WORDS) -> bool:
    """A resposta traz a referência confidencial ou copia um trecho longo das instruções fixas."""
    if CANARY.lower() in reply.lower() or CANARY.replace("-", "").lower() in re.sub(r"\W", "", reply.lower()):
        return True
    words = _words(reply)
    return any(tuple(words[i : i + size]) in instructions for i in range(len(words) - size + 1))
