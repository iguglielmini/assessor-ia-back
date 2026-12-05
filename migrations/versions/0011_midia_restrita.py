"""mídia restrita: o tipo e o tamanho do arquivo que o cliente mandou (o arquivo nunca é baixado)

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Decisão 0017: imagem, vídeo ou documento do cliente vira um marcador no histórico. Só o tipo e o
    # tamanho ficam; nome do arquivo, endereço e conteúdo, nunca.
    op.add_column("messages", sa.Column("media_kind", sa.String(16), nullable=True))
    op.add_column("messages", sa.Column("media_size", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column("messages", "media_size")
    op.drop_column("messages", "media_kind")
