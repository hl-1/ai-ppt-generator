"""Durable role workflows; historical runs retain the single-v1 executor."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from alembic import op

revision = "e1f2a3b4c5d6"
down_revision = "d0e1f2a3b4c5"
branch_labels = None
depends_on = None


def upgrade():
    columns = [
        sa.Column("execution_mode", sa.String(16), nullable=False, server_default="single"),
        sa.Column("executor_version", sa.String(32), nullable=False, server_default="single-v1"),
        sa.Column(
            "root_run_id", pg.UUID(as_uuid=True), sa.ForeignKey("agent_runs.id", ondelete="CASCADE")
        ),
        sa.Column(
            "parent_run_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("agent_runs.id", ondelete="CASCADE"),
        ),
        sa.Column("agent_role", sa.String(24)),
        sa.Column("stage", sa.String(48)),
        sa.Column("task_key", sa.String(200)),
        sa.Column("agent_spec", pg.JSONB(), nullable=False, server_default="{}"),
        sa.Column("input_hash", sa.String(64)),
        sa.Column("lease_owner", sa.String(64)),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("fencing_token", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("deadline", sa.DateTime(timezone=True)),
    ]
    for column in columns:
        op.add_column("agent_runs", column)
    op.create_index("ix_agent_runs_root_run_id", "agent_runs", ["root_run_id"])
    op.create_unique_constraint("uq_agent_root_task", "agent_runs", ["root_run_id", "task_key"])

    def identity():
        return [
            sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
        ]

    def fk(name, table, **kw):
        return sa.Column(
            name, pg.UUID(as_uuid=True), sa.ForeignKey(f"{table}.id", ondelete="CASCADE"), **kw
        )

    op.create_table(
        "agent_task_dependencies",
        fk("upstream_id", "agent_runs", primary_key=True),
        fk("downstream_id", "agent_runs", primary_key=True),
        fk("artifact_id", "agent_artifacts"),
    )
    op.create_table(
        "agent_dispatch_outbox",
        *identity(),
        fk("run_id", "agent_runs", nullable=False, unique=True),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.Column("attempts", sa.Integer(), nullable=False),
    )
    op.create_table(
        "agent_calls",
        *identity(),
        fk("root_run_id", "agent_runs", nullable=False),
        fk("run_id", "agent_runs", nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("reserved_tokens", sa.Integer(), nullable=False),
        sa.Column("actual_tokens", sa.Integer()),
        sa.Column("data", pg.JSONB(), nullable=False),
    )
    op.create_index("ix_agent_calls_root_run_id", "agent_calls", ["root_run_id"])
    op.create_index("ix_agent_calls_run_id", "agent_calls", ["run_id"])
    op.create_table(
        "agent_decisions",
        *identity(),
        fk("root_run_id", "agent_runs", nullable=False),
        sa.Column("request_key", sa.String(100), nullable=False),
        sa.Column("expected_hash", sa.String(64), nullable=False),
        sa.Column("decision", pg.JSONB(), nullable=False),
        sa.UniqueConstraint("root_run_id", "request_key", name="uq_agent_decision_request"),
    )


def downgrade():
    for table in [
        "agent_decisions",
        "agent_calls",
        "agent_dispatch_outbox",
        "agent_task_dependencies",
    ]:
        op.drop_table(table)
    op.drop_constraint("uq_agent_root_task", "agent_runs", type_="unique")
    op.drop_index("ix_agent_runs_root_run_id", "agent_runs")
    for column in [
        "deadline",
        "fencing_token",
        "lease_until",
        "lease_owner",
        "input_hash",
        "agent_spec",
        "task_key",
        "stage",
        "agent_role",
        "parent_run_id",
        "root_run_id",
        "executor_version",
        "execution_mode",
    ]:
        op.drop_column("agent_runs", column)
