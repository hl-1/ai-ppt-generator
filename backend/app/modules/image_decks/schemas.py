import uuid
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class ImageSelection(BaseModel):
    x: float = Field(ge=0, lt=1)
    y: float = Field(ge=0, lt=1)
    width: float = Field(gt=0, le=1)
    height: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def fits(self):
        if self.x + self.width > 1.000001 or self.y + self.height > 1.000001:
            raise ValueError("选区超出图片边界")
        if self.width * self.height > 0.15:
            raise ValueError("选区过大，请分成较小区域修改")
        return self


class ImageEditTarget(BaseModel):
    page_id: uuid.UUID
    version_id: str = Field(min_length=1, max_length=64)
    selections: list[ImageSelection] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def area(self):
        if sum(rect.width * rect.height for rect in self.selections) > 0.15:
            raise ValueError("本页选区总面积过大，请分批修改")
        return self


class ImageEditScope(BaseModel):
    edit_targets: list[ImageEditTarget] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def unique_targets(self):
        if len({target.page_id for target in self.edit_targets}) != len(self.edit_targets):
            raise ValueError("同一页的选区请合并提交")
        if sum(len(target.selections) for target in self.edit_targets) > 60:
            raise ValueError("一次最多提交 60 个选区")
        return self


class GenerateRequest(ImageEditScope):
    request_key: str = Field(min_length=1, max_length=100)
    action: Literal["sample", "all", "slide", "repair", "edit", "review"] = "all"
    slide_id: uuid.UUID | None = None
    revision: int = Field(default=0, ge=0)
    instruction: str = Field(default="", max_length=2000)
    regenerate_all: bool = False
    review_all: bool = False
    sample_planning: Literal["standard", "combined"] = "standard"
    sample_version_id: str | None = Field(default=None, min_length=1, max_length=64)
    selection: ImageSelection | None = None


class ApplyImageEditRequest(BaseModel):
    revision: int = Field(ge=1)
    run_id: uuid.UUID


class ApproveRequest(BaseModel):
    revision: int = Field(ge=1)
    version_id: str


class SelectVersionRequest(BaseModel):
    revision: int = Field(ge=1)
    version_id: str


class NotesRequest(BaseModel):
    revision: int = Field(ge=1)
    speaker_notes: str = Field(max_length=20000)


class VisualSlidePlan(BaseModel):
    prompt: str = Field(min_length=20, max_length=16000)
    visible_text: list[str] = Field(min_length=1, max_length=20)
    speaker_notes: str = Field(default="", max_length=12000)


class SlideDirection(BaseModel):
    page_id: str
    role: str = Field(min_length=1, max_length=60)
    key_message: str = Field(min_length=1, max_length=300)
    composition: str = Field(min_length=10, max_length=2000)


class DeckVisualSystem(BaseModel):
    core_message: str = Field(min_length=1, max_length=600)
    visual_system: str = Field(min_length=30, max_length=6000)
    speaking_style: str = Field(min_length=1, max_length=600)


class DeckDesignPlan(DeckVisualSystem):
    # Streaming workflows add page directions as each page is planned.
    slides: list[SlideDirection] = Field(default_factory=list, max_length=100)


class SlideDirectionBatch(BaseModel):
    slides: list[SlideDirection] = Field(min_length=1, max_length=100)


class VisualPromptPlan(BaseModel):
    prompt: str = Field(min_length=20, max_length=16000)


class VisualPagePlan(VisualPromptPlan):
    direction: SlideDirection


class SampleSlidePlan(BaseModel):
    core_message: str = Field(min_length=1, max_length=600)
    visual_system: str = Field(min_length=30, max_length=6000)
    speaking_style: str = Field(min_length=1, max_length=600)
    direction: SlideDirection
    visible_text: list[str] = Field(min_length=1, max_length=20)
    speaker_notes: str = Field(default="", max_length=12000)
    prompt: str = Field(min_length=20, max_length=16000)
    gaps: list[str] = Field(default_factory=list, max_length=20)
    conflicts: list[str] = Field(default_factory=list, max_length=20)


class SampleVisualStyle(BaseModel):
    visual_system: str = Field(min_length=30, max_length=6000)


class SlideVisualReview(BaseModel):
    acceptable: bool
    issues: list[str] = Field(default_factory=list, max_length=12)
    repair_instruction: str = Field(default="", max_length=2000)
