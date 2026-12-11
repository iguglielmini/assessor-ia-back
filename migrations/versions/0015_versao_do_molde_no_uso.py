"""versão do molde de prompt em cada chamada de modelo (llm_usage.prompt)

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Decisão 0022: `nome@versão` do molde que montou o pedido. Chamadas antigas ficam sem (NULL).
    op.add_column("llm_usage", sa.Column("prompt", sa.String(length=48), nullable=True))


def downgrade() -> None:
    op.drop_column("llm_usage", "prompt")
