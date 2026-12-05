"""Redator de dados pessoais por expressão regular, com validação de dígito verificador.

Só vira marcador o que passa na validação: um número com cara de CPF e dígito errado não é CPF.
Isso evita esconder do modelo CEP, data ou valor, que ele precisa para atender.
O número de pedido vira marcador só com a palavra "pedido" antes (fatia 2.1, memória da conversa): o
estado guarda o pedido e o modelo só vê `[PEDIDO_1]`, que ele repete e a nossa API desfaz na resposta.
O número de verdade só vai sair numa ferramenta (consulta de pedido), nunca para o modelo.
A ordem importa (veja `_RULES`): pedido, e-mail, CNPJ e CPF primeiro, depois telefone e cartão.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from functools import partial

from assessoria.shared.domain.privacy import PiiKind, Redaction

_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_CNPJ = re.compile(r"(?<![\d./-])\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}(?![\d/-]|\.\d)")
_CPF = re.compile(r"(?<![\d./-])\d{3}\.?\d{3}\.?\d{3}-?\d{2}(?![\d/-]|\.\d)")
_CARD = re.compile(r"(?<![\d-])\d(?:[ -]?\d){12,18}(?![\d-])")
#: "pedido 784512", "pedido nº 784512", "meu pedido é o 784512", "pedido #784512", "pedido: 784512".
#: Só o número vira marcador; a palavra "pedido" fica, para o modelo saber o que é.
_ORDER = re.compile(
    r"(?i)(\bpedidos?(?:\s+(?:n[º°o]|n\.|n[uú]mero|é|e|eh|era|o))*\s*[#:]?\s*)(\d{4,12})(?!\d)(?![/.,-]\d)"
)
#: Dinheiro em volta de um número solto: antes ("R$", "custa", "preço é", "valor de", "fica", "sai por")
#: ou depois ("reais", "real"). O número igual ao de um pedido, nesse caso, é preço e não é escondido.
_MONEY_BEFORE = re.compile(
    r"(?i)(?:r\$|\bcustam?|\bpre[çc]os?|\bvalor(?:es)?|\bfica|\bficam|\bsai(?:em)?\s+por|\bpor)"
    r"(?:\s+(?:de|é|e|eh|era|o|a|do|da))*\s*$"
)
_MONEY_AFTER = re.compile(r"(?i)^\s*(?:reais|real|conto)\b")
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


def _unless_money(match: re.Match[str], marker: str) -> str:
    text = match.string
    before, after = text[max(0, match.start() - 24) : match.start()], text[match.end() : match.end() + 12]
    if _MONEY_BEFORE.search(before) or _MONEY_AFTER.match(after):
        return match.group(0)
    return marker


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

        def order(m: re.Match[str]) -> str:
            return m.group(1) + marker_for(PiiKind.PEDIDO, m.group(2))

        out: list[str] = []
        for text in texts:
            text = _ORDER.sub(order, text)
            for kind, pattern, valid in _RULES:

                def swap(m: re.Match[str], kind: PiiKind = kind, valid: Callable[[str], bool] = valid) -> str:
                    return marker_for(kind, m.group(0)) if valid(m.group(0)) else m.group(0)

                text = pattern.sub(swap, text)
            out.append(text)
        # Pedido já reconhecido também é trocado quando aparece solto depois ("de novo, 784512"), menos
        # quando o mesmo número é um preço ("custa 1290 reais"): preço não é dado pessoal.
        for (kind, value), marker in by_value.items():
            if kind is PiiKind.PEDIDO:
                loose = re.compile(rf"(?<![\d/.,-]){re.escape(value)}(?!\d)(?![/.,-]\d)")
                swap_loose = partial(_unless_money, marker=marker)
                out = [loose.sub(swap_loose, text) for text in out]
        return Redaction(tuple(out), mapping)
