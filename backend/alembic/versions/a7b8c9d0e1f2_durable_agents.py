"""Add durable skill tasks and separate project instructions from sources."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

from alembic import op

revision = "a7b8c9d0e1f2"
down_revision = "9e0f1a2b3c4d"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "projects",
        sa.Column("instructions", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
    )

    def identity():
        return [
            sa.Column("id", UUID(as_uuid=True), primary_key=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
        ]

    def fk(name, target, index=False):
        return sa.Column(
            name,
            UUID(as_uuid=True),
            sa.ForeignKey(target, ondelete="CASCADE"),
            nullable=False,
            index=index,
        )

    op.create_table(
        "agent_conversations",
        *identity(),
        fk("project_id", "projects.id"),
        sa.UniqueConstraint("project_id", name="uq_agent_conversation_project"),
    )
    op.create_table(
        "agent_runs",
        *identity(),
        fk("project_id", "projects.id", True),
        fk("conversation_id", "agent_conversations.id"),
        sa.Column("request_key", sa.String(100), nullable=False),
        sa.Column("skill_name", sa.String(64), nullable=False),
        sa.Column("skill", JSONB(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, index=True),
        sa.Column("instruction", sa.Text(), nullable=False),
        sa.Column("input", JSONB(), nullable=False),
        sa.Column("state", JSONB(), nullable=False),
        sa.Column("result", JSONB()),
        sa.Column("error", sa.Text()),
        sa.Column("finish_reason", sa.String(64)),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False),
        sa.Column("event_seq", sa.Integer(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("project_id", "request_key", name="uq_agent_run_request"),
    )
    op.create_table(
        "agent_messages",
        *identity(),
        fk("conversation_id", "agent_conversations.id", True),
        sa.Column("run_id", UUID(as_uuid=True), index=True),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("details", JSONB(), nullable=False),
    )
    op.create_table(
        "agent_steps",
        *identity(),
        fk("run_id", "agent_runs.id", True),
        sa.Column("step_key", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(48), nullable=False),
        sa.Column("summary", JSONB(), nullable=False),
        sa.UniqueConstraint("run_id", "step_key", name="uq_agent_step_key"),
    )
    op.create_table(
        "agent_artifacts",
        *identity(),
        fk("run_id", "agent_runs.id", True),
        sa.Column("artifact_key", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("data", JSONB(), nullable=False),
        sa.UniqueConstraint("run_id", "artifact_key", name="uq_agent_artifact_key"),
    )
    op.create_table(
        "agent_events",
        *identity(),
        fk("run_id", "agent_runs.id", True),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(48), nullable=False),
        sa.Column("data", JSONB(), nullable=False),
        sa.UniqueConstraint("run_id", "seq", name="uq_agent_event_sequence"),
    )


def downgrade():
    for table in (
        "agent_events",
        "agent_artifacts",
        "agent_steps",
        "agent_messages",
        "agent_runs",
        "agent_conversations",
    ):
        op.drop_table(table)
    op.drop_column("projects", "instructions")
