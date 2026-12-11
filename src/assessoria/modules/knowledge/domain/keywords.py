"""Busca por palavra-chave (BM25), a metade léxica da busca híbrida.

A busca por vetor acerta o sentido, mas erra o termo exato: código de produto, número, tamanho, sigla,
nome de modelo. A busca por palavra-chave acerta esses. As duas listas se juntam por RRF
(`fuse`), que combina as posições e não as notas, porque as notas das duas não são comparáveis.

O texto dos trechos fica cifrado no banco. Por isso cada termo é guardado como HMAC (índice cego, o
mesmo do e-mail e do telefone), nunca em claro; a pergunta passa pela mesma normalização e pelo mesmo
HMAC, e a comparação é entre códigos. Este módulo só normaliza e pontua, sem saber de HMAC nem de banco.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence

#: Palavras que aparecem em quase todo texto e não ajudam a achar nada.
STOPWORDS = frozenset(
    """
    a ao aos as ate com como da das de dela dele deles do dos e ela ele eles em entre era essa esse
    esta este eu foi for ha isso isto ja la lhe mais mas me mesmo meu minha muito na nas nao no nos
    nossa nosso num numa o os ou para pela pelas pelo pelos por qual quando que quem se sem ser seu sua
    sao so tambem te tem tenho ter um uma umas uns voce voces vou esta estao
    """.split()  # noqa: SIM905 - lista longa, mais legível como texto
)

#: Código ou número com separador ("TR-42", "1.234", "P/M"): também vale junto ("tr42").
_TOKEN = re.compile(r"[a-z0-9]+(?:[-./][a-z0-9]+)*")
_SEPARATOR = re.compile(r"[-./]")

#: Parâmetros clássicos do BM25: saturação da frequência (k1) e peso do tamanho do trecho (b).
K1 = 1.2
B = 0.75
#: Constante do RRF: amortece a diferença entre o 1º e o 2º lugar de cada lista.
RRF_K = 60


def normalize(text: str) -> str:
    """Minúsculas e sem acento: "Tênis" e "tenis" viram o mesmo termo."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _keep(term: str) -> str | None:
    if term in STOPWORDS:
        return None
    if len(term) < 2 and not term.isdigit():
        return None
    # Plural simples ("trocas" e "troca"): o mesmo corte vale para o documento e para a pergunta.
    if len(term) > 4 and term.endswith("s") and not term.endswith("ss"):
        term = term[:-1]
    return term


def terms(text: str) -> dict[str, int]:
    """Os termos de um texto e quantas vezes cada um aparece."""
    counts: Counter[str] = Counter()
    for token in _TOKEN.findall(normalize(text)):
        parts = [p for p in _SEPARATOR.split(token) if p]
        candidates = [*parts, "".join(parts)] if len(parts) > 1 else parts
        for candidate in candidates:
            kept = _keep(candidate)
            if kept:
                counts[kept] += 1
    return dict(counts)


def query_terms(text: str) -> tuple[str, ...]:
    """Os termos da pergunta, sem repetição e na ordem em que aparecem."""
    return tuple(terms(text))


def bm25(
    matches: Mapping[str, Mapping[str, int]],
    lengths: Mapping[str, int],
    document_frequency: Mapping[str, int],
    total: int,
    average_length: float,
) -> dict[str, float]:
    """Nota BM25 de cada trecho que tem algum termo da pergunta.

    `matches`: trecho → termo → frequência no trecho; `lengths`: total de termos do trecho;
    `document_frequency`: em quantos trechos cada termo aparece; `total` e `average_length`: entre os
    trechos que valem para a busca.
    """
    if total <= 0:
        return {}
    average = average_length or 1.0
    scores: dict[str, float] = {}
    for chunk, found in matches.items():
        size = lengths.get(chunk, 0) or average
        score = 0.0
        for term, frequency in found.items():
            df = document_frequency.get(term, 0)
            idf = math.log(1 + (total - df + 0.5) / (df + 0.5))
            score += idf * frequency * (K1 + 1) / (frequency + K1 * (1 - B + B * size / average))
        scores[chunk] = score
    return scores


def fuse[Item](
    rankings: Iterable[Sequence[Item]], key: Callable[[Item], Hashable], limit: int
) -> list[tuple[Item, float]]:
    """Reciprocal Rank Fusion: soma 1 / (60 + posição) de cada lista em que o item aparece."""
    scores: dict[Hashable, float] = {}
    first: dict[Hashable, Item] = {}
    for ranking in rankings:
        for position, item in enumerate(ranking, start=1):
            k = key(item)
            first.setdefault(k, item)
            scores[k] = scores.get(k, 0.0) + 1 / (RRF_K + position)
    ordered = sorted(scores, key=lambda k: scores[k], reverse=True)[:limit]
    return [(first[k], scores[k]) for k in ordered]
