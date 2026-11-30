import uuid
from datetime import datetime
from typing import Literal

from sqlalchemy import DateTime, ForeignKey, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.infrastructure.database.session import Base

ProjectStatus = Literal["draft", "outline_ready", "generating", "ready"]
SourceKind = Literal["topic", "text", "document", "knowledge"]


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # 删除用户时连带清理其项目，避免留下无主数据
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    title_state: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)

    @property
    def display_title(self) -> str:
        from app.modules.projects.titles import project_display_title

        return project_display_title(self)

    @property
    def title_status(self) -> str:
        from app.modules.projects.titles import title_status

        return title_status(self)

    @property
    def needs_title_generation(self) -> bool:
        from app.modules.projects.titles import needs_title_generation

        return needs_title_generation(self)

    @property
    def title_generation_key(self) -> str:
        from app.modules.projects.titles import title_input_hash

        return title_input_hash(self) + ":" + (self.title_state or {}).get("job_id", "")

    audience: Mapped[str | None] = mapped_column(String(100))
    tone: Mapped[str] = mapped_column(String(32), nullable=False)
    page_count: Mapped[int] = mapped_column(Integer, nullable=False)
    page_count_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="fixed")
    outline_proposal: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    theme_id: Mapped[str] = mapped_column(String(50), nullable=False)
    generation_method: Mapped[str] = mapped_column(String(32), nullable=False, default="native")
    skill_style: Mapped[str | None] = mapped_column(String(100))
    skill_session: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    image_deck: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    # 相对 theme_id 预设的局部覆盖；空对象表示纯预设
    theme_overrides: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    # fixed=槽位布局；flex=布局树（新项目默认）
    layout_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="flex")
    # 整份文字量：concise / medium / detailed
    content_density: Mapped[str] = mapped_column(String(16), nullable=False, default="medium")
    report_brief: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    instructions: Mapped[list[dict]] = mapped_column(JSONB, nullable=False, default=list)
    travel_conditions: Mapped[dict | None] = mapped_column(JSONB)
    travel_research_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    travel_booking_states: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft")

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    sources: Mapped[list["ProjectSource"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
        order_by="ProjectSource.created_at",
        lazy="selectin",
    )
    outline: Mapped["ProjectOutline | None"] = relationship(  # noqa: F821
        back_populates="project",
        cascade="all, delete-orphan",
        lazy="selectin",
        uselist=False,
    )
    travel_research: Mapped["TravelResearch | None"] = relationship(  # noqa: F821
        "TravelResearch",
        primaryjoin="Project.travel_research_id == foreign(TravelResearch.id)",
        viewonly=True,
        lazy="selectin",
        uselist=False,
    )
    slides: Mapped[list["Slide"]] = relationship(  # noqa: F821
        back_populates="project",
        cascade="all, delete-orphan",
        order_by="Slide.position",
    )


class ProjectSource(Base):
    """项目的一份输入材料：一句主题、一段长文本，或一个上传的文档。"""

    __tablename__ = "project_sources"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)

    filename: Mapped[str | None] = mapped_column(String(255))
    content_type: Mapped[str | None] = mapped_column(String(128))
    size_bytes: Mapped[int | None] = mapped_column(Integer)
    # 原始文件在对象存储中的键，纯文本输入为空
    storage_key: Mapped[str | None] = mapped_column(String(512))

    # 解析出的小节列表。结构随解析器演进，用 JSONB 存避免频繁改表；
    # 而项目本身的字段要参与筛选与排序，因此仍用独立列。
    sections: Mapped[list[dict]] = mapped_column(JSONB, nullable=False, default=list)
    warnings: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    project: Mapped[Project] = relationship(back_populates="sources")
