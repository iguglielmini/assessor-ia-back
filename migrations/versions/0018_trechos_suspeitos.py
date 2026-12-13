"""documentos: trechos deixados de fora por parecerem instrução para o assistente

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Decisão 0025. Documentos antigos ficam com 0; a busca também filtra na hora de responder.
    op.add_column("documents", sa.Column("suspicious_chunks", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    op.drop_column("documents", "suspicious_chunks")
