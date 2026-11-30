"""Durable, generation-scoped Elasticsearch and embedding progress."""

import sqlalchemy as sa

from alembic import op

revision = "q3l4m5n6o7p8"
down_revision = "p2k3l4m5n6o7"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "knowledge_search_indexes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "parse_id",
            sa.Uuid(),
            sa.ForeignKey("knowledge_parse_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("generation", sa.String(64), nullable=False),
        sa.Column("index_name", sa.String(180), nullable=False),
        sa.Column("title", sa.String(240), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("lexical_cursor", sa.Integer(), nullable=False),
        sa.Column("vector_cursor", sa.Integer(), nullable=False),
        sa.Column("lexical_ready", sa.Boolean(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column("lease_id", sa.Uuid()),
        sa.Column("retry_at", sa.DateTime(timezone=True)),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("parse_id", "generation"),
    )
    for field in ("user_id", "parse_id", "status"):
        op.create_index(f"ix_knowledge_search_indexes_{field}", "knowledge_search_indexes", [field])


def downgrade():
    op.drop_table("knowledge_search_indexes")
