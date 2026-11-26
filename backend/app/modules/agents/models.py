"""Durable agent records. Project ownership is enforced at every API boundary."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.session import Base


class Identity:
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AgentDelivery(Identity, Base):
    __tablename__ = "agent_deliveries"
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    state: Mapped[dict] = mapped_column(JSONB, default=dict)


class AgentConversation(Identity, Base):
    __tablename__ = "agent_conversations"
    __table_args__ = (UniqueConstraint("project_id", name="uq_agent_conversation_project"),)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))


class AgentMessage(Identity, Base):
    __tablename__ = "agent_messages"
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_conversations.id", ondelete="CASCADE"), index=True
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    details: Mapped[dict] = mapped_column(JSONB, default=dict)


class AgentRun(Identity, Base):
    __tablename__ = "agent_runs"
    __mapper_args__ = {"eager_defaults": True}
    __table_args__ = (
        UniqueConstraint("project_id", "request_key", name="uq_agent_run_request"),
        UniqueConstraint("root_run_id", "task_key", name="uq_agent_root_task"),
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_conversations.id", ondelete="CASCADE")
    )
    request_key: Mapped[str] = mapped_column(String(100))
    skill_name: Mapped[str] = mapped_column(String(64))
    skill: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(24), default="queued", index=True)
    execution_mode: Mapped[str] = mapped_column(
        String(16), default="single", server_default="single"
    )
    executor_version: Mapped[str] = mapped_column(
        String(32), default="single-v1", server_default="single-v1"
    )
    root_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE"), index=True
    )
    parent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE")
    )
    agent_role: Mapped[str | None] = mapped_column(String(24))
    stage: Mapped[str | None] = mapped_column(String(48))
    task_key: Mapped[str | None] = mapped_column(String(200))
    agent_spec: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    input_hash: Mapped[str | None] = mapped_column(String(64))
    lease_owner: Mapped[str | None] = mapped_column(String(64))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fencing_token: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    instruction: Mapped[str] = mapped_column(Text)
    input: Mapped[dict] = mapped_column(JSONB)
    state: Mapped[dict] = mapped_column(JSONB, default=dict)
    result: Mapped[dict | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    finish_reason: Mapped[str | None] = mapped_column(String(64))
    cancel_requested: Mapped[bool] = mapped_column(default=False)
    event_seq: Mapped[int] = mapped_column(Integer, default=0)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class AgentStep(Identity, Base):
    __tablename__ = "agent_steps"
    __table_args__ = (UniqueConstraint("run_id", "step_key", name="uq_agent_step_key"),)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE"), index=True
    )
    step_key: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(48))
    summary: Mapped[dict] = mapped_column(JSONB)


class AgentArtifact(Identity, Base):
    __tablename__ = "agent_artifacts"
    __table_args__ = (UniqueConstraint("run_id", "artifact_key", name="uq_agent_artifact_key"),)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE"), index=True
    )
    artifact_key: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(32))
    data: Mapped[dict] = mapped_column(JSONB)


class AgentEvent(Identity, Base):
    __tablename__ = "agent_events"
    __table_args__ = (UniqueConstraint("run_id", "seq", name="uq_agent_event_sequence"),)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE"), index=True
    )
    seq: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(48))
    data: Mapped[dict] = mapped_column(JSONB)


class AgentDependency(Base):
    __tablename__ = "agent_task_dependencies"
    upstream_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE"), primary_key=True
    )
    downstream_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE"), primary_key=True
    )
    artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_artifacts.id", ondelete="CASCADE")
    )


class AgentDispatch(Identity, Base):
    __tablename__ = "agent_dispatch_outbox"
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE"), unique=True
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0)


class AgentCall(Identity, Base):
    __tablename__ = "agent_calls"
    root_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE"), index=True
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(32), default="reserved")
    reserved_tokens: Mapped[int] = mapped_column(Integer, default=0)
    actual_tokens: Mapped[int | None] = mapped_column(Integer)
    data: Mapped[dict] = mapped_column(JSONB, default=dict)


class AgentDecision(Identity, Base):
    __tablename__ = "agent_decisions"
    __table_args__ = (
        UniqueConstraint("root_run_id", "request_key", name="uq_agent_decision_request"),
    )
    root_run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_runs.id", ondelete="CASCADE"))
    request_key: Mapped[str] = mapped_column(String(100))
    expected_hash: Mapped[str] = mapped_column(String(64))
    decision: Mapped[dict] = mapped_column(JSONB)
