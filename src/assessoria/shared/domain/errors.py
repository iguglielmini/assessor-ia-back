"""Erros de negócio.

O domínio e os casos de uso só levantam estes erros, sem saber de HTTP. O adaptador HTTP
traduz cada tipo para um status e para o corpo que o front espera: {code, message, details}.
"""

from __future__ import annotations

from typing import Any


class DomainError(Exception):
    """Erro de regra de negócio, com um código estável que o front pode tratar."""

    code: str = "domain_error"
    default_message: str = "Não foi possível concluir a ação."

    def __init__(self, message: str | None = None, *, code: str | None = None, details: Any = None) -> None:
        self.message = message or self.default_message
        if code:
            self.code = code
        self.details = details
        super().__init__(self.message)


class InvalidInput(DomainError):
    """Dado recusado por uma regra (422)."""

    code = "invalid_input"
    default_message = "Confira os dados enviados."


class NotAuthenticated(DomainError):
    """Sem sessão válida (401)."""

    code = "unauthenticated"
    default_message = "Sua sessão expirou. Entre de novo."


class Forbidden(DomainError):
    """Com sessão, mas sem permissão (403)."""

    code = "forbidden"
    default_message = "Você não tem permissão para fazer isso."


class NotFound(DomainError):
    """Recurso que não existe para esta empresa (404)."""

    code = "not_found"
    default_message = "Não encontramos o que você procurava."


class Conflict(DomainError):
    """Ação que conflita com o estado atual (409)."""

    code = "conflict"
    default_message = "Isso mudou enquanto você editava. Atualize e tente de novo."


class UnsupportedMedia(DomainError):
    """Tipo de arquivo que não aceitamos (415)."""

    code = "unsupported_type"
    default_message = "Esse tipo de arquivo não é aceito."


class TooLarge(DomainError):
    """Corpo ou arquivo acima do limite (413)."""

    code = "too_large"
    default_message = "O arquivo é grande demais."


class RateLimited(DomainError):
    """Muitas requisições num intervalo curto (429)."""

    code = "rate_limited"
    default_message = "Muitas mensagens em pouco tempo. Espere um pouco e tente de novo."
