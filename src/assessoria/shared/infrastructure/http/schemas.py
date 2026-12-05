"""Base dos contratos HTTP: JSON em camelCase (como o front) e datas em UTC com Z."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, PlainSerializer, field_validator
from pydantic.alias_generators import to_camel

#: O Postgres não guarda o caractere nulo (nem em `text`, nem em `jsonb`), e o surrogate solto
#: (`\ud800` no JSON) nem vira UTF-8. Recusados na entrada, com 422, em vez de um 500 no banco.
UNSTORABLE_TEXT = "Tire os caracteres inválidos deste texto (caractere nulo ou de controle quebrado)."


def has_unstorable(value: object) -> bool:
    if isinstance(value, str):
        return "\x00" in value or any(0xD800 <= ord(ch) <= 0xDFFF for ch in value)
    if isinstance(value, list | tuple | set | frozenset):
        return any(has_unstorable(item) for item in value)
    if isinstance(value, dict):
        return any(has_unstorable(k) or has_unstorable(v) for k, v in value.items())
    return False


class CamelModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    @field_validator("*", mode="after")
    @classmethod
    def _storable(cls, value: object) -> object:
        if has_unstorable(value):
            raise ValueError(UNSTORABLE_TEXT)
        return value


def _iso_utc(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


#: O front valida datas com z.iso.datetime(), que aceita só o formato com Z.
UtcDatetime = Annotated[datetime, PlainSerializer(_iso_utc, return_type=str)]
