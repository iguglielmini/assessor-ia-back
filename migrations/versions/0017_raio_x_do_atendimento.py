"""raio-x do atendimento: messages.run_id e índice de llm_usage por atendimento

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Decisão 0023: a resposta do bot aponta para o atendimento que a produziu. As mensagens antigas
    # ficam sem (None) e não têm raio-x.
    op.add_column("messages", sa.Column("run_id", sa.String(40), nullable=True))
    # O raio-x soma as chamadas ao modelo de cada atendimento.
    op.create_index("ix_llm_usage_run", "llm_usage", ["run_id"])


def downgrade() -> None:
    op.drop_index("ix_llm_usage_run", table_name="llm_usage")
    op.drop_column("messages", "run_id")
