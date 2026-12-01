"""Redator de dados pessoais por expressão regular, com validação de dígito verificador.

Só vira marcador o que passa na validação: um número com cara de CPF e dígito errado não é CPF.
Isso evita esconder do modelo número de pedido, CEP ou data, que ele precisa para atender.
A ordem importa (veja `_RULES`): e-mail, CNPJ e CPF primeiro, depois telefone e cartão.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from assessoria.shared.domain.privacy import PiiKind, Redaction

_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_CNPJ = re.compile(r"(?<![\d./-])\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}(?![\d/-]|\.\d)")
_CPF = re.compile(r"(?<![\d./-])\d{3}\.?\d{3}\.?\d{3}-?\d{2}(?![\d/-]|\.\d)")
_CARD = re.compile(r"(?<![\d-])\d(?:[ -]?\d){12,18}(?![\d-])")
_PHONE = re.compile(r"(?<![\d+])(?:\+?55[\s.-]?)?\(?\d{2}\)?[\s.-]?\d{4,5}[\s.-]?\d{4}(?!\d)")


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value)


def is_valid_cpf(value: str) -> bool:
    d = _digits(value)
    if len(d) != 11 or d == d[0] * 11:
        return False
    for size in (9, 10):
        total = sum(int(d[i]) * (size + 1 - i) for i in range(size))
        if (total * 10 % 11) % 10 != int(d[size]):
            return False
    return True


def is_valid_cnpj(value: str) -> bool:
    d = _digits(value)
    if len(d) != 14 or d == d[0] * 14:
        return False
    for size in (12, 13):
        weights = list(range(size - 7, 1, -1)) + list(range(9, 1, -1))
        total = sum(int(d[i]) * weights[i] for i in range(size))
        check = 11 - total % 11
        if (0 if check >= 10 else check) != int(d[size]):
            return False
    return True


def passes_luhn(value: str) -> bool:
    d = _digits(value)
    if not 13 <= len(d) <= 19:
        return False
    total = 0
    for i, ch in enumerate(reversed(d)):
        n = int(ch)
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def is_brazilian_phone(value: str) -> bool:
    """Celular: DDD + 9 + 8 dígitos. Fixo: DDD + 8 dígitos começando de 2 a 5."""
    d = _digits(value)
    if d.startswith("55") and len(d) in (12, 13):
        d = d[2:]
    if len(d) not in (10, 11) or d[0] == "0" or d[1] == "0":
        return False
    if len(d) == 11:
        return d[2] == "9"
    return d[2] in "2345"


_RULES: tuple[tuple[PiiKind, re.Pattern[str], Callable[[str], bool]], ...] = (
    (PiiKind.EMAIL, _EMAIL, lambda _: True),
    (PiiKind.CNPJ, _CNPJ, is_valid_cnpj),
    (PiiKind.CPF, _CPF, is_valid_cpf),
    # Telefone antes do cartão: "55 83 99988-4471" tem 13 dígitos e, por acaso, passa no Luhn.
    # O padrão de telefone não casa dentro de um número de cartão (grupos de 4 ou 16 dígitos seguidos).
    (PiiKind.TELEFONE, _PHONE, is_brazilian_phone),
    (PiiKind.CARTAO, _CARD, passes_luhn),
)


class RegexPiiRedactor:
    def redact(self, *texts: str) -> Redaction:
        mapping: dict[str, str] = {}
        by_value: dict[tuple[PiiKind, str], str] = {}
        counters: dict[PiiKind, int] = {}

        def marker_for(kind: PiiKind, original: str) -> str:
            key = (kind, original if kind is PiiKind.EMAIL else _digits(original))
            if key not in by_value:
                counters[kind] = counters.get(kind, 0) + 1
                marker = f"[{kind.value}_{counters[kind]}]"
                by_value[key] = marker
                mapping[marker] = original
            return by_value[key]

        out: list[str] = []
        for text in texts:
            for kind, pattern, valid in _RULES:

                def swap(m: re.Match[str], kind: PiiKind = kind, valid: Callable[[str], bool] = valid) -> str:
                    return marker_for(kind, m.group(0)) if valid(m.group(0)) else m.group(0)

                text = pattern.sub(swap, text)
            out.append(text)
        return Redaction(tuple(out), mapping)
