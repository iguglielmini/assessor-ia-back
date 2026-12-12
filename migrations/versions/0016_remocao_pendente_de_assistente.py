"""remoção pendente de assistente: agent_specialists.removed_at

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Decisão 0022: excluir um assistente que está no ar marca a linha; ela sai de vez na próxima publicação.
    op.add_column("agent_specialists", sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("agent_specialists", "removed_at")
