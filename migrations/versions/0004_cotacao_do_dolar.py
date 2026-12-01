"""cotação do dólar: PTAX de venda por dia (exchange_rates) e 5 casas decimais em llm_usage.usd_brl

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# A migração não importa código da aplicação: o banco precisa subir igual mesmo que os modelos mudem.

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "exchange_rates",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("usd_brl", sa.Numeric(precision=10, scale=5), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.PrimaryKeyConstraint("day", name=op.f("pk_exchange_rates")),
    )
    op.alter_column(
        "llm_usage",
        "usd_brl",
        existing_type=sa.NUMERIC(precision=10, scale=4),
        type_=sa.Numeric(precision=10, scale=5),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "llm_usage",
        "usd_brl",
        existing_type=sa.Numeric(precision=10, scale=5),
        type_=sa.NUMERIC(precision=10, scale=4),
        existing_nullable=False,
    )
    op.drop_table("exchange_rates")
