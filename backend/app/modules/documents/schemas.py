import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator

from app.modules.knowledge.schemas import KnowledgeOptions

Mode = Literal["read", "create", "edit", "convert", "pdf", "render"]
Plugin = Literal["auto", "documents", "pdf", "spreadsheets", "presentations", "local-files"]
Status = Literal["queued", "running", "completed", "partial", "failed", "cancelled", "waiting_user"]
ACTIVE = ("queued", "running")
LOCAL_DELETE_PATH = "local_delete_path"
TOOLS = {
    "read": {"read_document"},
    "create": {
        "read_document",
        "create_document",
        "edit_document",
        "convert_document",
        "check_document",
        "render_document",
    },
    "edit": {
        "read_document",
        "edit_document",
        "convert_document",
        "check_document",
        "render_document",
    },
    "convert": {"read_document", "convert_document", "check_document", "render_document"},
    "pdf": {"read_document", "process_pdf", "check_document", "render_document"},
    "render": {"render_document"},
}

for _tools in TOOLS.values():
    _tools.add("request_user_input")


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    request_key: uuid.UUID
    mode: Mode | Literal["auto"]
    plugin: Plugin = "auto"
    local_permission: Literal["ask", "auto", "full"] = "ask"
    knowledge: KnowledgeOptions | None = Field(default=None, exclude_if=lambda value: value is None)
    archive_to_knowledge: bool = Field(default=False, exclude_if=lambda value: not value)
    save_destination: Literal["workspace", "mac", "custom_path"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    destination_path: str | None = Field(
        default=None, max_length=4000, exclude_if=lambda value: value is None
    )
    parent_run_id: uuid.UUID | None = None
    workbench_conversation_id: uuid.UUID | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    context_task_ids: list[uuid.UUID] = Field(
        default_factory=list, max_length=8, exclude_if=lambda value: not value
    )
    reply_to: uuid.UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    instruction: str = Field(max_length=12000)
    file_ids: list[uuid.UUID] = Field(default_factory=list, max_length=12)
    template_id: uuid.UUID | None = None
    template_version: int | None = Field(default=None, ge=1)
    conversion_target: Literal["docx", "pdf"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    route_token: str | None = Field(default=None, exclude_if=lambda value: value is None)

    @field_validator("instruction")
    @classmethod
    def reject_null(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("要求包含无效字符")
        return value


def awaiting_delete_path(result: dict) -> bool:
    return (
        result.get("pending_input", {}).get("kind") == LOCAL_DELETE_PATH
        or result.get("local_clarification") == "delete_path"
    )


class FileInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    root_id: uuid.UUID
    parent_id: uuid.UUID | None
    version: int
    filename: str
    format: str
    size: int
    created_at: datetime

    @computed_field
    @property
    def download(self) -> str:
        return f"/documents/files/{self.id}/download"


class CheckOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_headings: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(
        default_factory=list, max_length=40
    )
    expected_text: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        default_factory=list, max_length=20
    )
    min_tables: int | None = Field(default=None, ge=0, le=80)
    expected_pages: int | None = Field(default=None, ge=1, le=160)


class RunInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: Status
    request: dict
    result: dict
    events: list[dict]
    created_at: datetime
    updated_at: datetime


class ConversationRunInfo(RunInfo):
    removed_artifact_file_ids: list[uuid.UUID] = Field(default_factory=list)


class ConversationInfo(BaseModel):
    id: uuid.UUID
    run_id: uuid.UUID
    title: str
    status: Status
    updated_at: datetime


class TemplateCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$")
    file_id: uuid.UUID


class TemplateRevision(TemplateCreate):
    expected_version: int = Field(ge=1)


class TemplateInfo(TemplateCreate):
    model_config = ConfigDict(from_attributes=True)

    template_id: uuid.UUID
    version: int
    created_at: datetime


class OperationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_key: uuid.UUID
    operation: Literal[
        "read_document",
        "create_document",
        "edit_document",
        "convert_document",
        "process_pdf",
        "check_document",
        "render_document",
    ]
    arguments: dict = Field(max_length=12)
    file_ids: list[uuid.UUID] = Field(default_factory=list, max_length=12)
    template_id: uuid.UUID | None = None
    template_version: int | None = Field(default=None, ge=1)


class BatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_key: uuid.UUID
    workbench_conversation_id: uuid.UUID | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    items: list[RunRequest | OperationRequest] = Field(min_length=1, max_length=8)


class BatchInfo(BaseModel):
    id: uuid.UUID
    status: Status
    runs: list[RunInfo]
    created_at: datetime


class BatchSummary(BaseModel):
    id: uuid.UUID
    title: str
    created_at: datetime
