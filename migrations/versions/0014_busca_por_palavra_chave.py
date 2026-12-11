"""busca por palavra-chave: termos de cada trecho como HMAC, para a busca híbrida

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Decisão 0021: o texto dos trechos é cifrado, então o índice de palavras guarda cada termo como HMAC
    # por empresa. Os trechos que já existem são indexados pela API ao subir (term_count = 0 até lá);
    # a migração não consegue, porque não tem a chave de cifra.
    op.add_column("document_chunks", sa.Column("term_count", sa.Integer(), server_default="0", nullable=False))
    op.create_table(
        "document_chunk_terms",
        sa.Column(
            "chunk_id",
            sa.String(length=40),
            sa.ForeignKey("document_chunks.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("term", sa.String(length=64), primary_key=True),
        sa.Column("frequency", sa.Integer(), nullable=False),
    )
    op.create_index("ix_document_chunk_terms_term", "document_chunk_terms", ["term"])


def downgrade() -> None:
    op.drop_index("ix_document_chunk_terms_term", table_name="document_chunk_terms")
    op.drop_table("document_chunk_terms")
    op.drop_column("document_chunks", "term_count")
