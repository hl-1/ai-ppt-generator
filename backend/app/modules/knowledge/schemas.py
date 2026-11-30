import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SpaceInput(Input):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)


class Scope(Input):
    all_owned: bool = False
    space_ids: list[uuid.UUID] = Field(default_factory=list, max_length=30)
    item_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)
    version_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def explicit_scope(self):
        if (
            sum(bool(v) for v in (self.all_owned, self.space_ids, self.item_ids, self.version_ids))
            != 1
        ):
            raise ValueError("请选择一种资料范围：知识库、条目或固定版本")
        return self


class KnowledgeOptions(Input):
    mode: Literal["auto", "required", "off"] = "auto"
    scope: Scope | None = None


class ImportInput(Input):
    request_key: uuid.UUID
    space_id: uuid.UUID
    file_id: uuid.UUID | None = None
    source_id: uuid.UUID | None = None
    text: str | None = Field(default=None, min_length=1, max_length=2_000_000)
    title: str = Field(default="", max_length=240)
    item_id: uuid.UUID | None = None
    tags: list[str] = Field(default_factory=list, max_length=20)
    retention: Literal["managed", "linked"] = "managed"

    @model_validator(mode="after")
    def one_input(self):
        if sum(v is not None for v in (self.file_id, self.source_id, self.text)) != 1:
            raise ValueError("请选择一个文件、项目材料或文本")
        if any(len(tag) > 60 for tag in self.tags):
            raise ValueError("标签不能超过 60 个字符")
        return self


class SearchInput(Input):
    query: str = Field(min_length=1, max_length=2000)
    scope: Scope
    limit: int = Field(default=5, ge=1, le=20)
    formats: list[str] = Field(default_factory=list, max_length=20)
    tags: list[str] = Field(default_factory=list, max_length=20)


class QueryInput(SearchInput):
    request_key: uuid.UUID
    mode: Literal["answer", "summary", "compare"] = "answer"
    workbench_conversation_id: uuid.UUID | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class ReadInput(Input):
    scope: Scope
    version_id: uuid.UUID
    parse_id: uuid.UUID | None = None
    node_id: str | None = Field(default=None, max_length=160)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=30, ge=1, le=100)
    cursor: dict | None = None
    max_characters: int = Field(default=14000, ge=512, le=80000)


class ItemInput(Input):
    title: str | None = Field(default=None, min_length=1, max_length=240)
    tags: list[str] | None = Field(default=None, max_length=20)
