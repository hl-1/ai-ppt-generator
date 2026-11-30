"""Transactional file archive, stable source bindings, renditions and backfill cursors."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "p2k3l4m5n6o7"
down_revision = "o1j2k3l4m5n6"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("knowledge_spaces", sa.Column("system_key", sa.String(24)))
    op.create_unique_constraint(
        "uq_knowledge_spaces_user_system", "knowledge_spaces", ["user_id", "system_key"]
    )

    def common():
        return [
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
        ]

    op.create_table(
        "knowledge_sources",
        *common(),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("key", sa.String(100), nullable=False),
        sa.Column("capture_hash", sa.String(64), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("item_id", sa.Uuid(), sa.ForeignKey("knowledge_items.id", ondelete="SET NULL")),
        sa.Column("suppressed", sa.Boolean(), nullable=False),
        sa.Column("removed_spaces", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint("user_id", "kind", "key"),
    )
    op.create_table(
        "knowledge_ingest_events",
        *common(),
        sa.Column(
            "source_id",
            sa.Uuid(),
            sa.ForeignKey("knowledge_sources.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, index=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column(
            "version_id",
            sa.Uuid(),
            sa.ForeignKey("knowledge_item_versions.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("source_id", "sequence"),
    )
    op.create_table(
        "knowledge_renditions",
        *common(),
        sa.Column(
            "version_id",
            sa.Uuid(),
            sa.ForeignKey("knowledge_item_versions.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("storage_key", sa.String(512), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("details", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint("version_id", "storage_key"),
    )
    op.create_table(
        "knowledge_backfills",
        *common(),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("cursors", postgresql.JSONB(), nullable=False),
        sa.Column("counts", postgresql.JSONB(), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )


def downgrade():
    for name in (
        "knowledge_backfills",
        "knowledge_renditions",
        "knowledge_ingest_events",
        "knowledge_sources",
    ):
        op.drop_table(name)
    op.drop_constraint("uq_knowledge_spaces_user_system", "knowledge_spaces")
    op.drop_column("knowledge_spaces", "system_key")
