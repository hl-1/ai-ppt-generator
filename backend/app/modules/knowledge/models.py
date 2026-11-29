import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.session import Base


class Record:
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeSpace(Record, Base):
    __tablename__ = "knowledge_spaces"
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")


class KnowledgeItem(Record, Base):
    __tablename__ = "knowledge_items"
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(240))
    format: Mapped[str] = mapped_column(String(16))
    tags: Mapped[list] = mapped_column(JSONB, default=list)
    origin: Mapped[dict] = mapped_column(JSONB, default=dict)
    latest_version_id: Mapped[uuid.UUID | None]
    published_version_id: Mapped[uuid.UUID | None]
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class KnowledgeMembership(Base):
    __tablename__ = "knowledge_memberships"
    space_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_spaces.id", ondelete="CASCADE"), primary_key=True
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_items.id", ondelete="CASCADE"), primary_key=True
    )


class KnowledgeVersion(Record, Base):
    __tablename__ = "knowledge_item_versions"
    __table_args__ = (UniqueConstraint("item_id", "version"),)
    item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_items.id", ondelete="CASCADE"), index=True
    )
    version: Mapped[int] = mapped_column(Integer)
    file_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("document_files.id", ondelete="SET NULL")
    )
    content_hash: Mapped[str] = mapped_column(String(64))
    source: Mapped[dict] = mapped_column(JSONB, default=dict)
    published_parse_id: Mapped[uuid.UUID | None]


class KnowledgeParse(Record, Base):
    __tablename__ = "knowledge_parse_runs"
    version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_item_versions.id", ondelete="CASCADE"), index=True
    )
    parser_version: Mapped[str] = mapped_column(String(40), default="knowledge-v1")
    status: Mapped[str] = mapped_column(String(20), default="queued")
    nodes: Mapped[list] = mapped_column(JSONB, default=list)
    warnings: Mapped[list] = mapped_column(JSONB, default=list)
    coverage: Mapped[dict] = mapped_column(JSONB, default=dict)


class KnowledgeChunk(Record, Base):
    __tablename__ = "knowledge_chunks"
    __table_args__ = (UniqueConstraint("parse_id", "position"),)
    parse_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_parse_runs.id", ondelete="CASCADE"), index=True
    )
    node_id: Mapped[str] = mapped_column(String(160))
    position: Mapped[int] = mapped_column(Integer)
    start: Mapped[int] = mapped_column(Integer)
    end: Mapped[int] = mapped_column(Integer)
    heading: Mapped[str] = mapped_column(Text, default="")
    locator: Mapped[str] = mapped_column(String(500))
    text: Mapped[str] = mapped_column(Text)
    terms: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)


class KnowledgeJob(Record, Base):
    __tablename__ = "knowledge_jobs"
    __table_args__ = (UniqueConstraint("user_id", "request_key"),)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    request_key: Mapped[uuid.UUID]
    request_hash: Mapped[str] = mapped_column(String(64))
    item_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("knowledge_items.id", ondelete="CASCADE"))
    version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_item_versions.id", ondelete="CASCADE")
    )
    parse_id: Mapped[uuid.UUID | None]
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RagRun(Record, Base):
    __tablename__ = "rag_runs"
    __table_args__ = (UniqueConstraint("user_id", "request_key"),)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    request_key: Mapped[uuid.UUID]
    request_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    request: Mapped[dict] = mapped_column(JSONB)
    evidence: Mapped[list] = mapped_column(JSONB, default=list)
    result: Mapped[dict] = mapped_column(JSONB, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
