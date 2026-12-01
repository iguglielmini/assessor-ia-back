"""Cifra de campos (AES-256-GCM) e índice cego (HMAC-SHA256), com chaves separadas.

Formato do texto cifrado: `v1:<base64url(nonce de 12 bytes + texto cifrado + tag)>`. O prefixo de
versão deixa trocar a chave depois (decifra com a antiga, regrava com a nova). O `context` entra
como dado associado do GCM: um texto cifrado copiado para outra linha ou coluna não decifra.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_VERSION = "v1"
_NONCE_BYTES = 12


class CipherError(Exception):
    """Texto cifrado adulterado, em outro lugar ou com a chave errada. Nunca carrega o conteúdo."""


def decode_key(value: str) -> bytes:
    """Chave em base64 (url-safe ou padrão) com exatamente 32 bytes."""
    try:
        padded = value.strip().replace("+", "-").replace("/", "_") + "=" * (-len(value.strip()) % 4)
        key = base64.b64decode(padded, altchars=b"-_", validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("chave em base64 inválida") from exc
    if len(key) != 32:
        raise ValueError("a chave precisa ter 32 bytes (256 bits)")
    return key


def generate_key() -> str:
    """Para gerar a variável de ambiente: `python -c "from ...crypto import generate_key; print(generate_key())"`."""
    return base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")


class AesGcmFieldCipher:
    def __init__(self, key: bytes) -> None:
        self._aead = AESGCM(key)

    def encrypt(self, plaintext: str, *, context: str) -> str:
        nonce = os.urandom(_NONCE_BYTES)
        sealed = self._aead.encrypt(nonce, plaintext.encode(), context.encode())
        return f"{_VERSION}:{base64.urlsafe_b64encode(nonce + sealed).decode()}"

    def decrypt(self, token: str, *, context: str) -> str:
        version, _, payload = token.partition(":")
        if version != _VERSION or not payload:
            raise CipherError("formato de texto cifrado desconhecido")
        try:
            raw = base64.urlsafe_b64decode(payload)
            plain = self._aead.decrypt(raw[:_NONCE_BYTES], raw[_NONCE_BYTES:], context.encode())
        except (InvalidTag, binascii.Error, ValueError) as exc:
            raise CipherError("não foi possível decifrar o campo") from exc
        return plain.decode()

    def encrypt_bytes(self, data: bytes, *, context: str) -> bytes:
        """Arquivos: `v1` + nonce + texto cifrado + tag, em bytes (sem o custo do base64)."""
        nonce = os.urandom(_NONCE_BYTES)
        return _VERSION.encode() + nonce + self._aead.encrypt(nonce, data, context.encode())

    def decrypt_bytes(self, blob: bytes, *, context: str) -> bytes:
        prefix = _VERSION.encode()
        if not blob.startswith(prefix):
            raise CipherError("formato de arquivo cifrado desconhecido")
        raw = blob[len(prefix) :]
        try:
            return self._aead.decrypt(raw[:_NONCE_BYTES], raw[_NONCE_BYTES:], context.encode())
        except (InvalidTag, ValueError) as exc:
            raise CipherError("não foi possível decifrar o arquivo") from exc


class HmacBlindIndex:
    def __init__(self, key: bytes) -> None:
        self._key = key

    def compute(self, value: str, *, scope: str) -> str:
        return hmac.new(self._key, f"{scope}\x00{value}".encode(), hashlib.sha256).hexdigest()
