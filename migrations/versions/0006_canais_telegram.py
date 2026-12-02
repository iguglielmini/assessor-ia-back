"""canais: conexão do Telegram (token e último chat cifrados) e eventos dos canais (sem conteúdo)

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# A migração não importa código da aplicação: o banco precisa subir igual mesmo que os modelos mudem.

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "channel_telegram",
        sa.Column("company_id", sa.String(length=40), nullable=False),
        sa.Column("token_enc", sa.Text(), nullable=False),
        sa.Column("bot_username", sa.String(length=64), nullable=False),
        sa.Column("bot_name", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error_message", sa.String(length=300), nullable=True),
        sa.Column("update_offset", sa.BigInteger(), nullable=False),
        sa.Column("last_chat_enc", sa.Text(), nullable=True),
        sa.Column("last_message_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("connected_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["company_id"], ["companies.id"], name=op.f("fk_channel_telegram_company_id_companies"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("company_id", name=op.f("pk_channel_telegram")),
    )
    op.create_table(
        "channel_events",
        sa.Column("id", sa.String(length=40), nullable=False),
        sa.Column("company_id", sa.String(length=40), nullable=False),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("summary", sa.String(length=200), nullable=False),
        sa.Column("result", sa.String(length=200), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["company_id"], ["companies.id"], name=op.f("fk_channel_events_company_id_companies"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_channel_events")),
    )
    op.create_index("ix_channel_events_company_at", "channel_events", ["company_id", "at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_channel_events_company_at", table_name="channel_events")
    op.drop_table("channel_events")
    op.drop_table("channel_telegram")
