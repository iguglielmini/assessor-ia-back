"""áudio transcrito: a duração do áudio na mensagem e os segundos transcritos no uso de IA

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Decisão 0018: o áudio do cliente é transcrito e descartado. Fica a duração (na mensagem, cujo texto
    # é a transcrição cifrada) e, no uso de IA, os segundos cobrados. O áudio em si, nunca.
    op.add_column("messages", sa.Column("media_duration", sa.Integer(), nullable=True))
    op.add_column("llm_usage", sa.Column("audio_seconds", sa.Integer(), server_default="0", nullable=False))


def downgrade() -> None:
    op.drop_column("llm_usage", "audio_seconds")
    op.drop_column("messages", "media_duration")
