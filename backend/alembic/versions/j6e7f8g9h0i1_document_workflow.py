"""Persist document workflow runs and immutable file versions."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "j6e7f8g9h0i1"
down_revision = "i5d6e7f8g9h0"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "document_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("request_key", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("request", JSONB(), nullable=False),
        sa.Column("result", JSONB(), nullable=False),
        sa.Column("events", JSONB(), nullable=False),
        sa.Column("pending_keys", JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("user_id", "request_key"),
    )
    op.create_index("ix_document_runs_user_id", "document_runs", ["user_id"])
    op.create_index("ix_document_runs_status", "document_runs", ["status"])
    op.create_table(
        "document_files",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("document_runs.id", ondelete="SET NULL")),
        sa.Column("root_id", sa.Uuid(), nullable=False),
        sa.Column("parent_id", sa.Uuid()),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("filename", sa.String(200), nullable=False),
        sa.Column("format", sa.String(8), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("root_id", "version"),
    )
    op.create_index("ix_document_files_user_id", "document_files", ["user_id"])
    op.create_index("ix_document_files_run_id", "document_files", ["run_id"])


def downgrade():
    op.drop_table("document_files")
    op.drop_table("document_runs")
