"""Privacidade: redator, cifra, índice cego, configuração das chaves e filtro de logs."""

from __future__ import annotations

import logging

import pytest
from pydantic import ValidationError
from uvicorn.logging import AccessFormatter

from assessoria.config import Settings
from assessoria.shared.domain.privacy import PiiKind
from assessoria.shared.infrastructure.privacy.crypto import (
    AesGcmFieldCipher,
    CipherError,
    HmacBlindIndex,
    decode_key,
    generate_key,
)
from assessoria.shared.infrastructure.privacy.logging import install_log_redaction, redact_record
from assessoria.shared.infrastructure.privacy.redactor import (
    RegexPiiRedactor,
    is_brazilian_phone,
    is_valid_cnpj,
    is_valid_cpf,
    passes_luhn,
)

redactor = RegexPiiRedactor()

# Números válidos de exemplo (dígitos verificadores certos), não são de ninguém.
CPF = "529.982.247-25"
CNPJ = "11.222.333/0001-81"
CARD = "4111 1111 1111 1111"
PHONE = "+55 83 99988-4471"
EMAIL = "joao.pedro+loja@exemplo.com.br"


# ---------- redator: casos reais ----------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"meu cpf é {CPF}", "meu cpf é [CPF_1]"),
        ("cpf 52998224725 sem pontos", "cpf [CPF_1] sem pontos"),
        (f"CNPJ {CNPJ}", "CNPJ [CNPJ_1]"),
        (f"cartão {CARD}", "cartão [CARTAO_1]"),
        ("cartão 4111-1111-1111-1111", "cartão [CARTAO_1]"),
        (f"me liga no {PHONE}", "me liga no [TELEFONE_1]"),
        ("whats (83) 99988-4471", "whats [TELEFONE_1]"),
        ("fixo 83 3222-1100", "fixo [TELEFONE_1]"),
        (f"escreve para {EMAIL}.", "escreve para [EMAIL_1]."),
    ],
)
def test_redige_dados_pessoais(text: str, expected: str) -> None:
    assert redactor.redact(text).text == expected


def test_varios_dados_e_volta() -> None:
    text = f"CPF {CPF}, e-mail {EMAIL}, fone {PHONE}. Repito o CPF: 52998224725"
    result = redactor.redact(text)
    assert result.text == "CPF [CPF_1], e-mail [EMAIL_1], fone [TELEFONE_1]. Repito o CPF: [CPF_1]"
    assert result.found
    assert result.restore("Confirmo o CPF [CPF_1].") == f"Confirmo o CPF {CPF}."


def test_mesmo_mapa_para_varios_textos() -> None:
    result = redactor.redact(f"cpf {CPF}", "outro cpf 111.444.777-35", f"de novo {CPF}")
    assert result.texts == ("cpf [CPF_1]", "outro cpf [CPF_2]", "de novo [CPF_1]")


# ---------- redator: falsos positivos ----------


@pytest.mark.parametrize(
    "text",
    [
        "cpf 529.982.247-26",  # dígito verificador errado não é CPF
        "cpf 111.111.111-11",  # todos iguais
        "pedido de 2 pares",
        "pedido 12/03/2026",
        "fazer um pedido",
        "CEP 58000-000",
        "chegou em 12/03/2026",
        "valor R$ 1.299,90",
        "cartão 4111 1111 1111 1112",  # não passa no Luhn
        "CNPJ 11.222.333/0001-82",
        "código 12345678900",  # 11 dígitos sem o 9 do celular nem CPF válido
        "frete para João Pessoa",
        "sem dado nenhum",
    ],
)
def test_nao_redige_o_que_nao_e_dado_pessoal(text: str) -> None:
    result = redactor.redact(text)
    assert result.text == text
    assert not result.found


@pytest.mark.parametrize(
    ("text", "redacted"),
    [
        ("pedido 1187", "pedido [PEDIDO_1]"),
        ("Meu pedido é o 784512.", "Meu pedido é o [PEDIDO_1]."),
        ("pedido nº 784512", "pedido nº [PEDIDO_1]"),
        ("Pedido #784512", "Pedido #[PEDIDO_1]"),
        ("pedido: 784512", "pedido: [PEDIDO_1]"),
    ],
)
def test_numero_de_pedido_vira_marcador(text: str, redacted: str) -> None:
    """Fatia 2.1: o pedido vai ao modelo só como marcador (o estado guarda; o número só sai numa ferramenta)."""
    result = redactor.redact(text)
    assert result.text == redacted
    assert result.restore(result.text) == text


def test_pedido_ja_citado_vira_o_mesmo_marcador_ate_solto() -> None:
    result = redactor.redact("meu pedido 784512", "o pedido 999999 é outro", "e o 784512, chegou?")
    assert result.texts == ("meu pedido [PEDIDO_1]", "o pedido [PEDIDO_2] é outro", "e o [PEDIDO_1], chegou?")
    assert result.originals(PiiKind.PEDIDO) == {"[PEDIDO_1]": "784512", "[PEDIDO_2]": "999999"}


@pytest.mark.parametrize(
    "price",
    [
        "custa 1290 reais",
        "sai por R$ 1290",
        "o preço é 1290",
        "R$1290 à vista",
        "valor de 1290 no pix",
        "fica 1290 real",
    ],
)
def test_preco_igual_ao_numero_do_pedido_nao_e_escondido(price: str) -> None:
    """O pedido vira marcador; o mesmo número como preço, depois, continua à vista do modelo."""
    result = redactor.redact("meu pedido 1290", price, "e o 1290, chegou?")
    assert result.texts == ("meu pedido [PEDIDO_1]", price, "e o [PEDIDO_1], chegou?")


def test_marcador_de_um_valor_guardado_fora_do_texto() -> None:
    """O pedido do estado da conversa ganha o marcador do mesmo mapa (o mesmo, se já apareceu)."""
    result = redactor.redact("meu pedido 784512")
    assert result.mark(PiiKind.PEDIDO, "784512") == "[PEDIDO_1]"
    assert result.mark(PiiKind.PEDIDO, "555555") == "[PEDIDO_2]"
    assert result.restore("[PEDIDO_2]") == "555555"


def test_validadores() -> None:
    assert is_valid_cpf(CPF) and not is_valid_cpf("123")
    assert is_valid_cnpj(CNPJ) and not is_valid_cnpj("00.000.000/0000-00") and not is_valid_cnpj("1")
    assert passes_luhn(CARD) and not passes_luhn("4111")
    assert is_brazilian_phone("5583999884471")
    assert not is_brazilian_phone("0183999884471")
    assert not is_brazilian_phone("8361234567")  # fixo começando com 6
    assert redactor.redact().text == ""


# ---------- cifra e índice cego ----------

KEY = decode_key(generate_key())


def test_cifra_ida_e_volta_com_nonce_novo() -> None:
    cipher = AesGcmFieldCipher(KEY)
    a = cipher.encrypt("Oi, meu CPF é 529.982.247-25", context="messages.text:m_1")
    b = cipher.encrypt("Oi, meu CPF é 529.982.247-25", context="messages.text:m_1")
    assert a != b
    assert a.startswith("v1:")
    assert "529" not in a
    assert cipher.decrypt(a, context="messages.text:m_1") == "Oi, meu CPF é 529.982.247-25"


@pytest.mark.parametrize(
    "tamper",
    [
        lambda t: t[:-4] + ("AAAA" if not t.endswith("AAAA") else "BBBB"),  # adulterado
        lambda t: "v2:" + t[3:],  # versão desconhecida
        lambda _: "v1:",  # vazio
        lambda _: "v1:!!!",  # base64 inválido
    ],
)
def test_cifra_recusa_texto_adulterado(tamper: object) -> None:
    cipher = AesGcmFieldCipher(KEY)
    token = cipher.encrypt("segredo", context="c")
    with pytest.raises(CipherError):
        cipher.decrypt(tamper(token), context="c")  # type: ignore[operator]


def test_cifra_presa_ao_lugar_e_a_chave() -> None:
    cipher = AesGcmFieldCipher(KEY)
    token = cipher.encrypt("segredo", context="messages.text:m_1")
    with pytest.raises(CipherError):
        cipher.decrypt(token, context="messages.text:m_2")
    with pytest.raises(CipherError):
        AesGcmFieldCipher(decode_key(generate_key())).decrypt(token, context="messages.text:m_1")


def test_indice_cego() -> None:
    index = HmacBlindIndex(KEY)
    a = index.compute("5583999884471", scope="c_aurora:whatsapp")
    assert a == index.compute("5583999884471", scope="c_aurora:whatsapp")
    assert len(a) == 64 and "4471" not in a
    assert a != index.compute("5583999884471", scope="c_outra:whatsapp")
    assert a != HmacBlindIndex(decode_key(generate_key())).compute("5583999884471", scope="c_aurora:whatsapp")


def test_chave_precisa_de_32_bytes_em_base64() -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        decode_key("YWJj")
    with pytest.raises(ValueError, match="base64"):
        decode_key("@@@")


# ---------- configuração ----------


def test_producao_exige_chaves_diferentes() -> None:
    url = "postgresql+asyncpg://u:p@h/db"
    with pytest.raises(ValidationError, match="FIELD_CIPHER_KEY, BLIND_INDEX_KEY"):
        Settings(_env_file=None, environment="production", database_url=url)  # sem ler o .env local
    same = generate_key()
    with pytest.raises(ValidationError, match="diferentes"):
        Settings(environment="production", database_url=url, field_cipher_key=same, blind_index_key=same)
    a, b = generate_key(), generate_key()
    ok = Settings(environment="production", database_url=url, field_cipher_key=a, blind_index_key=b)
    assert ok.cipher_key == decode_key(a) and ok.index_key == decode_key(b)


def test_desenvolvimento_usa_chaves_fixas_e_diferentes() -> None:
    s = Settings(environment="development")
    assert len(s.cipher_key) == 32 and s.cipher_key != s.index_key


# ---------- logs ----------


def _record(msg: str, *args: object, exc: BaseException | None = None) -> logging.LogRecord:
    exc_info = (type(exc), exc, exc.__traceback__) if exc else None
    return logging.LogRecord("t", logging.INFO, __file__, 1, msg, args or None, exc_info)


def test_filtro_de_log_limpa_mensagem_argumentos_e_excecao() -> None:
    record = _record("cliente %s com cpf %s", EMAIL, CPF)
    redact_record(record, redactor)
    assert record.getMessage() == "cliente [EMAIL_1] com cpf [CPF_1]"

    try:
        raise ValueError(f"telefone inválido {PHONE}")
    except ValueError as exc:
        record = _record("falhou", exc=exc)
    redact_record(record, redactor)
    assert record.exc_text is not None
    assert "99988" not in record.exc_text and "[TELEFONE_1]" in record.exc_text

    numbers = _record("%d mensagens em %.1f s", 3, 1.5)
    redact_record(numbers, redactor)
    assert numbers.getMessage() == "3 mensagens em 1.5 s"  # números continuam números

    named = _record("contato %(email)s", {"email": EMAIL})
    redact_record(named, redactor)
    assert named.getMessage() == "contato [EMAIL_1]"


def test_filtro_nao_quebra_o_log_de_acesso_do_uvicorn() -> None:
    """O uvicorn desempacota `record.args` em (cliente, método, caminho, versão, status)."""
    record = _record('%s - "%s %s HTTP/%s" %d', "172.18.0.1:56906", "GET", f"/busca?email={EMAIL}", "1.1", 200)
    redact_record(record, redactor)
    line = AccessFormatter("%(client_addr)s %(request_line)s %(status_code)s", use_colors=False).format(record)
    assert EMAIL not in line and "[EMAIL_1]" in line and "200" in line and "172.18.0.1:56906" in line


def test_filtro_instalado_vale_para_qualquer_logger(caplog: pytest.LogCaptureFixture) -> None:
    install_log_redaction(redactor)
    install_log_redaction(redactor)  # idempotente
    with caplog.at_level(logging.INFO):
        logging.getLogger("qualquer.coisa").info("pedido do cpf %s", CPF)
    assert CPF not in caplog.text
    assert "[CPF_1]" in caplog.text


def test_cifra_de_arquivos_amarra_o_conteudo_ao_documento() -> None:
    cipher = AesGcmFieldCipher(decode_key(generate_key()))
    blob = cipher.encrypt_bytes(b"%PDF-1.4 conteudo", context="document_files.data:d_1")
    assert b"conteudo" not in blob and blob.startswith(b"v1")
    assert cipher.decrypt_bytes(blob, context="document_files.data:d_1") == b"%PDF-1.4 conteudo"
    with pytest.raises(CipherError):
        cipher.decrypt_bytes(blob, context="document_files.data:d_2")  # copiado para outro documento
    with pytest.raises(CipherError):
        cipher.decrypt_bytes(b"v0" + blob[2:], context="document_files.data:d_1")
