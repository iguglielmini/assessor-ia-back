"""Junta as tabelas de todos os módulos num só metadata, para o Alembic enxergar tudo."""

from .modules.identity.adapters.outbound.persistence import tables as _identity  # noqa: F401
from .shared.infrastructure.db import Base

metadata = Base.metadata
