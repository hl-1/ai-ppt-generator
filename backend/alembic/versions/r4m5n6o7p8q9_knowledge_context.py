"""Shared, owner-scoped Agent evidence and durable retrieval budgets."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "r4m5n6o7p8q9"
down_revision = "q3l4m5n6o7p8"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "knowledge_contexts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("owner_kind", sa.String(24), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("workbench_conversations.id", ondelete="SET NULL"),
        ),
        sa.Column("policy", sa.String(16), nullable=False),
        sa.Column("scope", JSONB(), nullable=False),
        sa.Column("snapshot", JSONB(), nullable=False),
        sa.Column("state", JSONB(), nullable=False),
        sa.UniqueConstraint("user_id", "owner_kind", "owner_id"),
    )
    op.create_index("ix_knowledge_contexts_user_id", "knowledge_contexts", ["user_id"])
    op.create_index("ix_knowledge_contexts_owner_id", "knowledge_contexts", ["owner_id"])


def downgrade():
    op.drop_table("knowledge_contexts")
