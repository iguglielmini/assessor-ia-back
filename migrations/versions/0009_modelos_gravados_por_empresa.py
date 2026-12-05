"""modelos de cada etapa gravados por empresa (decisão 0016)

Até aqui, a etapa que a empresa nunca salvou usava o padrão do código na hora da chamada: mudar o
padrão mudava o modelo dessas empresas sem ninguém escolher. Agora a empresa grava o padrão ao ser
criada, e esta migração grava, para as empresas que já existem, os modelos que elas usam hoje nas
etapas que nunca salvaram (hoje, a Aurora). Etapa já salva não muda.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# A migração não importa código da aplicação: os modelos efetivos de hoje ficam escritos aqui
# (iguais a `DEFAULT_STAGES` em 2026-12-05), para o banco subir igual mesmo que o padrão mude depois.

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EFFECTIVE_TODAY: tuple[tuple[str, str, str | None], ...] = (
    ("router", "claude-haiku-5-5", "gpt-5.4-mini"),
    ("specialists", "claude-haiku-5-5", "gpt-5.4-mini"),
    ("embeddings", "text-embedding-3-small", None),
    ("ocr", "claude-opus-5-5", None),
)


def upgrade() -> None:
    insert = sa.text(
        "INSERT INTO ai_stages (company_id, stage, model_id, fallback_model_id) "
        "SELECT id, :stage, :model_id, :fallback_model_id FROM companies "
        "ON CONFLICT (company_id, stage) DO NOTHING"
    )
    for stage, model_id, fallback_model_id in EFFECTIVE_TODAY:
        op.execute(insert.bindparams(stage=stage, model_id=model_id, fallback_model_id=fallback_model_id))


def downgrade() -> None:
    # Não há como separar o que esta migração gravou do que a empresa salvou depois: nada a desfazer.
    # Sem a linha, a etapa volta a usar o padrão do código, que é o mesmo modelo.
    pass
