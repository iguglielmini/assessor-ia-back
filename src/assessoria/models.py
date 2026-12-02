"""Junta as tabelas de todos os módulos num só metadata, para o Alembic enxergar tudo."""

from .modules.agents.adapters.outbound.persistence import tables as _agents  # noqa: F401
from .modules.ai.adapters.outbound.persistence import tables as _ai  # noqa: F401
from .modules.channels.adapters.outbound.persistence import tables as _channels  # noqa: F401
from .modules.conversations.adapters.outbound.persistence import tables as _conversations  # noqa: F401
from .modules.identity.adapters.outbound.persistence import tables as _identity  # noqa: F401
from .modules.knowledge.adapters.outbound.persistence import tables as _knowledge  # noqa: F401
from .shared.infrastructure.db import Base
from .shared.infrastructure.privacy import tables as _privacy  # noqa: F401

metadata = Base.metadata
