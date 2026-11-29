import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.skill_catalog import PresentationSkill
from app.modules.image_decks.schemas import ImageEditScope, ImageSelection

SkillName = (
    PresentationSkill
    | Literal[
        "outline-planning",
        "slide-writing",
        "slide-editing",
        "flowchart-generation",
        "deck-review",
        "material-research",
        "visual-assets",
        "travel-planning",
    ]
)


class RunCreate(ImageEditScope):
    skill: SkillName
    execution_mode: Literal["single", "multi"] | None = None
    instruction: str = Field(default="", max_length=2000)
    request_key: str = Field(min_length=1, max_length=100)
    slide_id: uuid.UUID | None = None
    revision: int | None = Field(default=None, ge=0)
    image_action: Literal["sample", "all", "slide", "repair", "edit", "review"] = "all"
    selection: ImageSelection | None = None
    sample_planning: Literal["standard", "combined"] = "standard"
    sample_version_id: str | None = Field(default=None, min_length=1, max_length=64)
    regenerate_all: bool = False
    review_all: bool = False


class RunPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    request_key: str
    execution_mode: str = "single"
    executor_version: str = "single-v1"
    root_run_id: uuid.UUID | None = None
    parent_run_id: uuid.UUID | None = None
    agent_role: str | None = None
    stage: str | None = None
    input_hash: str | None = None
    role_progress: dict = Field(default_factory=dict)
    repair_round: int = 0
    skill_name: str
    loaded_skills: list[str] = Field(default_factory=list)
    execution_started: bool = False
    status: str
    instruction: str
    input: dict
    result: dict | None
    error: str | None
    finish_reason: str | None
    cancel_requested: bool
    event_seq: int
    attempt: int
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None = None
    usage: dict = Field(default_factory=dict)
    limits: dict = Field(default_factory=dict)
    progress: str = ""
    paused_at: datetime | None = None
    paused_seconds: float = 0
    pending_image_decisions: int = 0
    failure: dict = Field(default_factory=dict)


class ImageRepairBudget(BaseModel):
    used: int = Field(ge=0)
    limit: int = Field(ge=0)
    required_images: int = Field(ge=1)
    additional_images: int = Field(ge=0)
    page_ids: list[str]


class RunRecovery(BaseModel):
    run_id: str
    eligible: bool
    code: str
    action: Literal["resume", "restart", "none"]
    message: str
    failure: dict = Field(default_factory=dict)
    no_images_generated: bool
    image_budget: ImageRepairBudget | None = None


class ForceStopResult(BaseModel):
    status: Literal["terminated"] = "terminated"
    runs: int
    jobs: int


class MessagePublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    run_id: uuid.UUID | None
    role: str
    content: str
    details: dict
    created_at: datetime


class ProposalApply(BaseModel):
    revision: int = Field(ge=1)
    request_key: str = Field(min_length=1, max_length=100)
    block_id: str
    side: Literal["before", "after"] = "after"


class InstructionCreate(BaseModel):
    content: str = Field(min_length=1, max_length=2000)
    request_key: str = Field(min_length=1, max_length=100)
