import uuid
from typing import Literal

from pydantic import BaseModel, Field


class GenerateRequest(BaseModel):
    request_key: str = Field(min_length=1, max_length=100)
    action: Literal["sample", "all", "slide"] = "all"
    slide_id: uuid.UUID | None = None
    revision: int = Field(default=0, ge=0)
    instruction: str = Field(default="", max_length=2000)
    regenerate_all: bool = False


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


class DeckDesignPlan(BaseModel):
    core_message: str = Field(min_length=1, max_length=600)
    visual_system: str = Field(min_length=30, max_length=6000)
    speaking_style: str = Field(min_length=1, max_length=600)
    slides: list[SlideDirection] = Field(min_length=1, max_length=100)


class SampleVisualStyle(BaseModel):
    visual_system: str = Field(min_length=30, max_length=6000)


class SlideVisualReview(BaseModel):
    acceptable: bool
    issues: list[str] = Field(default_factory=list, max_length=12)
    repair_instruction: str = Field(default="", max_length=2000)
