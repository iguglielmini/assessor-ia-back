"""Busca por palavra-chave: normalização dos termos, BM25 e a fusão (RRF) com a busca por vetor."""

from assessoria.modules.knowledge.domain.keywords import bm25, fuse, normalize, query_terms, terms


def test_normaliza_acento_caixa_e_plural() -> None:
    assert normalize("Tênis AÇÃO") == "tenis acao"
    assert terms("Trocas e TROCA") == {"troca": 2}
    # O corte do plural vale igual no documento e na pergunta: o que importa é bater, não a grafia.
    assert terms("Tênis") == terms("tenis") and terms("botas") == terms("bota")
    assert terms("Prazos") == terms("prazo") and terms("express") == {"express": 1}


def test_codigos_e_numeros_valem_separados_e_juntos() -> None:
    found = terms("Modelo TR-42, tamanho 42 e cor P/M")
    assert found["tr42"] == 1 and found["42"] == 2 and found["tr"] == 1
    assert "pm" in found and "p" not in found  # letra solta não é termo; o par junto é
    assert terms("Prazo de 7 dias")["7"] == 1  # número de um dígito vale


def test_palavras_comuns_ficam_de_fora() -> None:
    assert query_terms("Qual o prazo de troca para o Nordeste?") == ("prazo", "troca", "nordeste")
    assert query_terms("de que para") == ()


def test_bm25_premia_termo_raro_e_trecho_curto() -> None:
    matches = {"curto": {"tr42": 1}, "longo": {"tr42": 1}, "comum": {"tenis": 1}}
    lengths = {"curto": 5, "longo": 50, "comum": 5}
    scores = bm25(matches, lengths, {"tr42": 2, "tenis": 9}, total=10, average_length=20)
    assert scores["curto"] > scores["longo"]  # mesmo termo, trecho menor pesa mais
    assert scores["curto"] > scores["comum"]  # termo que quase todo trecho tem vale pouco
    assert bm25(matches, lengths, {}, total=0, average_length=0) == {}


def test_rrf_junta_as_duas_listas_pela_posicao() -> None:
    by_meaning = ["b", "a", "c"]
    by_words = ["a", "d"]
    fused = fuse([by_meaning, by_words], key=lambda item: item, limit=3)
    # "a" está nas duas listas e passa o "b", que só está em uma, mesmo sendo o 1º dela.
    assert [item for item, _ in fused] == ["a", "b", "d"]
    assert fuse([[], []], key=lambda item: item, limit=5) == []
