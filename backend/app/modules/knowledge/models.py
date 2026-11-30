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
    __table_args__ = (UniqueConstraint("user_id", "system_key"),)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    system_key: Mapped[str | None] = mapped_column(String(24))


class KnowledgeContext(Record, Base):
    """One bounded, replayable evidence collection shared by a business task."""

    __tablename__ = "knowledge_contexts"
    __table_args__ = (UniqueConstraint("user_id", "owner_kind", "owner_id"),)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    owner_kind: Mapped[str] = mapped_column(String(24))
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workbench_conversations.id", ondelete="SET NULL")
    )
    policy: Mapped[str] = mapped_column(String(16), default="auto")
    scope: Mapped[dict] = mapped_column(JSONB, default=dict)
    snapshot: Mapped[list] = mapped_column(JSONB, default=list)
    state: Mapped[dict] = mapped_column(JSONB, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class KnowledgeSource(Record, Base):
    """Stable business identity, capture cursor and explicit removal tombstone."""

    __tablename__ = "knowledge_sources"
    __table_args__ = (UniqueConstraint("user_id", "kind", "key"),)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(24))
    key: Mapped[str] = mapped_column(String(100))
    capture_hash: Mapped[str] = mapped_column(String(64))
    sequence: Mapped[int] = mapped_column(Integer, default=1)
    item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("knowledge_items.id", ondelete="SET NULL")
    )
    suppressed: Mapped[bool] = mapped_column(default=False)
    removed_spaces: Mapped[list] = mapped_column(JSONB, default=list)


class KnowledgeIngestEvent(Record, Base):
    """Transactional outbox; contains immutable text or existing original references."""

    __tablename__ = "knowledge_ingest_events"
    __table_args__ = (UniqueConstraint("source_id", "sequence"),)
    source_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_sources.id", ondelete="CASCADE"), index=True
    )
    sequence: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(Text, default="")
    version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("knowledge_item_versions.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class KnowledgeRendition(Record, Base):
    __tablename__ = "knowledge_renditions"
    __table_args__ = (UniqueConstraint("version_id", "storage_key"),)
    version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_item_versions.id", ondelete="CASCADE"), index=True
    )
    storage_key: Mapped[str] = mapped_column(String(512))
    filename: Mapped[str] = mapped_column(String(255))
    details: Mapped[dict] = mapped_column(JSONB, default=dict)


class KnowledgeBackfill(Record, Base):
    __tablename__ = "knowledge_backfills"
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True
    )
    status: Mapped[str] = mapped_column(String(20), default="pending")
    cursors: Mapped[dict] = mapped_column(JSONB, default=dict)
    counts: Mapped[dict] = mapped_column(JSONB, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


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


class KnowledgeSearchIndex(Record, Base):
    __tablename__ = "knowledge_search_indexes"
    __table_args__ = (UniqueConstraint("parse_id", "generation"),)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    parse_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_parse_runs.id", ondelete="CASCADE"), index=True
    )
    generation: Mapped[str] = mapped_column(String(64))
    index_name: Mapped[str] = mapped_column(String(180))
    title: Mapped[str] = mapped_column(String(240), default="")
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    lexical_cursor: Mapped[int] = mapped_column(Integer, default=0)
    vector_cursor: Mapped[int] = mapped_column(Integer, default=0)
    lexical_ready: Mapped[bool] = mapped_column(default=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(Text, default="")
    lease_id: Mapped[uuid.UUID | None]
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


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
