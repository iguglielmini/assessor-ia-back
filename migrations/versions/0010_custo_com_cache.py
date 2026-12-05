"""custo com cache: tokens lidos e gravados no cache do provedor e a economia de cada chamada

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # As chamadas antigas ficam com zero: foram cobradas pelo preço cheio, sem separar o cache.
    op.add_column("llm_usage", sa.Column("cache_read_tokens", sa.Integer(), server_default="0", nullable=False))
    op.add_column("llm_usage", sa.Column("cache_write_tokens", sa.Integer(), server_default="0", nullable=False))
    op.add_column("llm_usage", sa.Column("cache_savings_brl", sa.Numeric(14, 6), server_default="0", nullable=False))


def downgrade() -> None:
    op.drop_column("llm_usage", "cache_savings_brl")
    op.drop_column("llm_usage", "cache_write_tokens")
    op.drop_column("llm_usage", "cache_read_tokens")
