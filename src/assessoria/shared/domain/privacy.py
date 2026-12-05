"""Portas de privacidade (LGPD), usadas por todos os módulos.

- `PiiRedactor`: troca dados pessoais por marcadores antes de o texto sair da nossa API.
- `FieldCipher`: cifra campos sensíveis em repouso.
- `BlindIndex`: permite achar um registro por telefone ou id sem guardar o valor em claro.
- `AuditLog`: registra quem acessou dado pessoal. Nunca guarda conteúdo.

As implementações ficam em `shared/infrastructure/privacy`. Trocar a chave de ambiente por um
KMS, por exemplo, é um adaptador novo, sem mexer em quem usa a porta.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol


class PiiKind(StrEnum):
    CPF = "CPF"
    CNPJ = "CNPJ"
    CARTAO = "CARTAO"
    TELEFONE = "TELEFONE"
    EMAIL = "EMAIL"
    #: Número de pedido citado pelo cliente ("meu pedido é o 784512"). Só com a palavra "pedido" antes:
    #: número solto (CEP, data, valor) continua indo ao modelo.
    PEDIDO = "PEDIDO"


@dataclass(frozen=True, slots=True)
class Redaction:
    """Textos com marcadores (`[CPF_1]`) e o mapa para desfazer, que nunca sai da nossa API."""

    texts: tuple[str, ...]
    mapping: dict[str, str] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return self.texts[0] if self.texts else ""

    @property
    def found(self) -> bool:
        return bool(self.mapping)

    def originals(self, kind: PiiKind) -> dict[str, str]:
        """Os marcadores de um tipo e o valor de cada um (ex.: `[PEDIDO_1]` → `784512`)."""
        prefix = f"[{kind.value}_"
        return {m: v for m, v in self.mapping.items() if m.startswith(prefix)}

    def mark(self, kind: PiiKind, value: str) -> str:
        """O marcador de um valor que não estava nos textos (o pedido guardado no estado da conversa).

        Se o valor já apareceu, devolve o mesmo marcador; senão cria o próximo e o põe no mapa, para
        `restore` desfazer igual aos outros.
        """
        found = self.originals(kind)
        for marker, original in found.items():
            if original == value:
                return marker
        marker = f"[{kind.value}_{len(found) + 1}]"
        self.mapping[marker] = value
        return marker

    def restore(self, text: str) -> str:
        """Desfaz os marcadores numa resposta (por exemplo, para confirmar o CPF ao cliente)."""
        for marker, original in self.mapping.items():
            text = text.replace(marker, original)
        return text


class PiiRedactor(Protocol):
    def redact(self, *texts: str) -> Redaction:
        """Redige vários textos com o mesmo mapa: o mesmo CPF vira o mesmo marcador em todos."""
        ...


class FieldCipher(Protocol):
    def encrypt(self, plaintext: str, *, context: str) -> str:
        """`context` (ex.: `messages.text:m_123`) amarra o texto cifrado ao lugar onde ele mora."""
        ...

    def decrypt(self, token: str, *, context: str) -> str: ...
    def encrypt_bytes(self, data: bytes, *, context: str) -> bytes: ...
    def decrypt_bytes(self, blob: bytes, *, context: str) -> bytes: ...


class BlindIndex(Protocol):
    def compute(self, value: str, *, scope: str) -> str:
        """Índice determinístico e irreversível. `scope` separa empresas e canais."""
        ...


class AuditAction(StrEnum):
    CONVERSATION_VIEWED = "conversation.viewed"


@dataclass(frozen=True, slots=True)
class AuditEvent:
    """Quem fez o quê, quando e com o dado de qual cliente. Sem conteúdo."""

    id: str
    company_id: str
    actor_user_id: str
    action: AuditAction
    subject_type: str
    subject_id: str
    contact_id: str | None
    reason: str
    at: datetime


class AuditLog(Protocol):
    async def record(self, event: AuditEvent) -> None: ...

    async def last_at(
        self, *, company_id: str, actor_user_id: str, action: AuditAction, subject_id: str
    ) -> datetime | None:
        """Quando a mesma pessoa fez a mesma ação no mesmo registro pela última vez."""
        ...
