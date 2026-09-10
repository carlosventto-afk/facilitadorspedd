"""job excel inputs (multiplas planilhas de antecipacao por job)

Revision ID: 0008
Revises: 0007
Create Date: 2026-09-10 00:00:00.000000

"""
import uuid
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: Union[str, None] = "0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Reaproveita o tipo enum "tipoantecipacao" já criado pela migration 0001
    # (coluna anticipation_records.tipo_antecipacao). create_type=False só é
    # respeitado de forma confiável usando a classe ENUM específica do
    # dialeto Postgres — sa.Enum genérico com create_type=False não propaga
    # essa flag pro dialect_impl e tenta recriar o tipo (DuplicateObjectError
    # em Postgres real; passava despercebido em testes com SQLite, que não
    # tem enum nativo e nunca aciona esse caminho).
    tipo_enum = postgresql.ENUM(
        "NORMAL", "ESPECIAL", "CESTA_BASICA", name="tipoantecipacao", create_type=False
    )
    op.create_table(
        "job_excel_inputs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "job_id", sa.String(36),
            sa.ForeignKey("processing_jobs.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("s3_key", sa.String(500), nullable=False),
        sa.Column("original_filename", sa.String(255)),
        sa.Column("tipo", tipo_enum),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_job_excel_inputs_job_id", "job_excel_inputs", ["job_id"])

    # Backfill: jobs com upload de planilha já feito (ex. PENDING no momento
    # do deploy) não podem perder o arquivo já enviado. `tipo` fica NULL para
    # esses registros — o worker sempre reextrai o tipo do próprio arquivo
    # (ver app/excel/sefa_parser.py), então isso não afeta o processamento,
    # só o aviso de duplicidade no upload de uma 2ª planilha depois do deploy.
    conn = op.get_bind()
    job_excel_inputs = sa.table(
        "job_excel_inputs",
        sa.column("id", sa.String),
        sa.column("job_id", sa.String),
        sa.column("s3_key", sa.String),
    )
    processing_jobs = sa.table(
        "processing_jobs",
        sa.column("id", sa.String),
        sa.column("excel_input_s3_key", sa.String),
    )
    rows = conn.execute(
        sa.select(processing_jobs.c.id, processing_jobs.c.excel_input_s3_key).where(
            processing_jobs.c.excel_input_s3_key.isnot(None)
        )
    ).fetchall()
    if rows:
        conn.execute(
            job_excel_inputs.insert(),
            [
                {"id": str(uuid.uuid4()), "job_id": row.id, "s3_key": row.excel_input_s3_key}
                for row in rows
            ],
        )

    op.drop_column("processing_jobs", "excel_input_s3_key")


def downgrade() -> None:
    op.add_column("processing_jobs", sa.Column("excel_input_s3_key", sa.String(500)))

    conn = op.get_bind()
    job_excel_inputs = sa.table(
        "job_excel_inputs",
        sa.column("id", sa.String),
        sa.column("job_id", sa.String),
        sa.column("s3_key", sa.String),
        sa.column("created_at", sa.DateTime),
    )
    processing_jobs = sa.table(
        "processing_jobs",
        sa.column("id", sa.String),
        sa.column("excel_input_s3_key", sa.String),
    )
    # Só o primeiro anexo de cada job sobrevive ao downgrade (a coluna antiga
    # só guardava 1 chave) — perda de dados esperada ao reverter esta migration.
    rows = conn.execute(
        sa.select(job_excel_inputs.c.job_id, job_excel_inputs.c.s3_key)
        .order_by(job_excel_inputs.c.job_id, job_excel_inputs.c.created_at)
    ).fetchall()
    seen: set[str] = set()
    for row in rows:
        if row.job_id in seen:
            continue
        seen.add(row.job_id)
        conn.execute(
            processing_jobs.update()
            .where(processing_jobs.c.id == row.job_id)
            .values(excel_input_s3_key=row.s3_key)
        )

    op.drop_index("ix_job_excel_inputs_job_id", table_name="job_excel_inputs")
    op.drop_table("job_excel_inputs")
