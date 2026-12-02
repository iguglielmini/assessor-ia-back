"""canais: WhatsApp pelo Sandbox do Twilio (credenciais e números cifrados) e ids de mensagens recebidas

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# A migração não importa código da aplicação: o banco precisa subir igual mesmo que os modelos mudem.

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "channel_whatsapp",
        sa.Column("company_id", sa.String(length=40), nullable=False),
        sa.Column("account_sid_enc", sa.Text(), nullable=False),
        sa.Column("auth_token_enc", sa.Text(), nullable=False),
        sa.Column("join_code", sa.String(length=64), nullable=False),
        sa.Column("webhook_key", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error_message", sa.String(length=300), nullable=True),
        sa.Column("joined_enc", sa.Text(), nullable=True),
        sa.Column("last_message_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("saved_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["company_id"], ["companies.id"], name=op.f("fk_channel_whatsapp_company_id_companies"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("company_id", name=op.f("pk_channel_whatsapp")),
        sa.UniqueConstraint("webhook_key", name=op.f("uq_channel_whatsapp_webhook_key")),
    )
    op.create_table(
        "channel_inbound_ids",
        sa.Column("key", sa.String(length=120), nullable=False),
        sa.Column("company_id", sa.String(length=40), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_channel_inbound_ids_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_channel_inbound_ids")),
    )
    op.create_index("ix_channel_inbound_ids_at", "channel_inbound_ids", ["at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_channel_inbound_ids_at", table_name="channel_inbound_ids")
    op.drop_table("channel_inbound_ids")
    op.drop_table("channel_whatsapp")
