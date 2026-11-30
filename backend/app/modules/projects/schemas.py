from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field

from app.core.skill_catalog import PresentationCapabilities, PresentationSkill, presentation_catalog
from app.engine.content.outline import ReportBrief
from app.engine.content.source import SourceSection
from app.engine.layout.theme import ThemeOverrides
from app.modules.travel.schemas import TravelConditions

Tone = Literal["professional", "plain", "punchy"]
ProjectStatus = Literal["draft", "outline_ready", "generating", "ready"]
SourceKind = Literal["topic", "text", "document", "knowledge"]
ContentDensity = Literal["concise", "medium", "detailed"]
PageCountMode = Literal["fixed", "auto"]

# 旅行攻略需要按景点、日期和资料长度拆页。
MIN_PAGE_COUNT = 5
MAX_PAGE_COUNT = 80

# 编辑器内可逐页增删，边界比创建/大纲阶段宽：那里的下限是为了让 LLM 一次生成
# 出成篇的内容，而手工改页时用户清楚自己要什么，卡在 5 页只会挡路。
MIN_DECK_PAGE_COUNT = 1
MAX_DECK_PAGE_COUNT = 80


LayoutMode = Literal["fixed", "flex"]
GenerationMethod = Literal["native"] | PresentationSkill


class ProjectCreate(BaseModel):
    auto_title: bool = False
    discuss_before_outline: bool = False
    generation_method: GenerationMethod = "native"
    skill_style: str | None = Field(default=None, max_length=100)
    travel_conditions: TravelConditions | None = None
    report_brief: ReportBrief = Field(default_factory=ReportBrief)
    title: str = Field(min_length=1, max_length=200)
    audience: str | None = Field(default=None, max_length=100)
    tone: Tone = "professional"
    page_count: int = Field(default=10, ge=MIN_PAGE_COUNT, le=MAX_PAGE_COUNT)
    page_count_mode: PageCountMode = "fixed"
    theme_id: str = Field(default="ivory", max_length=50)
    layout_mode: LayoutMode = "flex"
    content_density: ContentDensity = "medium"


class ProjectUpdate(BaseModel):
    generation_method: GenerationMethod | None = None
    skill_style: str | None = Field(default=None, max_length=100)
    travel_conditions: TravelConditions | None = None
    report_brief: ReportBrief = Field(default_factory=ReportBrief)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    audience: str | None = Field(default=None, max_length=100)
    tone: Tone | None = None
    page_count: int | None = Field(default=None, ge=MIN_PAGE_COUNT)
    page_count_mode: PageCountMode | None = None
    theme_id: str | None = Field(default=None, max_length=50)
    layout_mode: LayoutMode | None = None
    content_density: ContentDensity | None = None


class ProjectThemeUpdate(BaseModel):
    """样式专用更新：不受大纲 confirmed 锁定。"""

    theme_id: str | None = Field(default=None, max_length=50)
    overrides: ThemeOverrides | None = None


class SourcePublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: SourceKind
    filename: str | None
    content_type: str | None
    size_bytes: int | None
    sections: list[SourceSection]
    warnings: list[str]
    char_count: int
    created_at: datetime


class ProjectPublic(BaseModel):
    display_title: str = ""
    title_status: str = "idle"
    needs_title_generation: bool = False
    title_generation_key: str = ""
    generation_method: str = "native"
    skill_style: str | None = None
    report_brief: ReportBrief = Field(default_factory=ReportBrief)
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    audience: str | None
    tone: Tone
    page_count: int
    page_count_mode: PageCountMode = "fixed"
    theme_id: str
    theme_overrides: dict[str, Any] = Field(default_factory=dict)
    layout_mode: LayoutMode = "flex"
    content_density: ContentDensity = "medium"
    status: ProjectStatus
    created_at: datetime
    updated_at: datetime

    @computed_field
    @property
    def presentation(self) -> PresentationCapabilities | None:
        profile = presentation_catalog().get(self.generation_method)
        if profile is None:
            return None
        return PresentationCapabilities(
            name=profile.name, sample_required=profile.sample_required, max_pages=profile.max_pages
        )


class ProjectDetail(ProjectPublic):
    travel_conditions: TravelConditions | None = None
    sources: list[SourcePublic]
    skill_session: dict[str, Any] = Field(default_factory=dict)


class TextSourceCreate(BaseModel):
    kind: Literal["topic", "text"]
    content: str = Field(min_length=1, max_length=200_000)
