"""Base dos contratos HTTP: JSON em camelCase (como o front) e datas em UTC com Z."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, PlainSerializer
from pydantic.alias_generators import to_camel


class CamelModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


def _iso_utc(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


#: O front valida datas com z.iso.datetime(), que aceita só o formato com Z.
UtcDatetime = Annotated[datetime, PlainSerializer(_iso_utc, return_type=str)]
