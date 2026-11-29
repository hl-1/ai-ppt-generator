"""Durable questions shared by document planning and continuation requests."""

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.engine.documents.common import DocumentError
from app.modules.agents.runtime import RunCancelled


class InputField(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["text", "path", "number"] = "text"
    label: str = Field(default="补充信息", max_length=200)
    placeholder: str = Field(default="", max_length=200)
    required: bool = True
    min: int | None = None
    max: int | None = None
    max_length: int = Field(default=4000, ge=1, le=4000)


class InputOption(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=80, pattern=r"^[\w-]+$")
    label: str = Field(min_length=1, max_length=200)
    disabled: bool = False
    reason: str | None = Field(default=None, max_length=300)
    input: InputField | None = None


class PendingInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    revision: int = 1
    kind: Literal["clarification", "save_destination", "local_delete_path", "local_path"]
    prompt: str = Field(min_length=1, max_length=500)
    description: str = Field(default="", max_length=1000)
    options: list[InputOption] = Field(default_factory=list, max_length=20)
    input: InputField | None = None

    @model_validator(mode="after")
    def unique_options(self):
        if len({option.id for option in self.options}) != len(self.options):
            raise ValueError("选项 ID 不得重复")
        if self.options and self.input:
            raise ValueError("输入框须放在对应选项下")
        if not self.options and self.input is None:
            self.input = InputField()
        return self


class AnswerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_key: uuid.UUID
    question_id: uuid.UUID
    revision: int = Field(default=1, ge=1)
    option_id: str | None = Field(default=None, max_length=80)
    text: str | None = Field(default=None, max_length=4000)


class DocumentInputRequired(RunCancelled):
    """Control signal: leave the tool loop without treating a question as a failure."""

    def __init__(self, question: PendingInput):
        self.question = question


def validate_answer(question: PendingInput, answer: AnswerRequest) -> dict:
    field = question.input
    label = ""
    if question.options:
        option = next((item for item in question.options if item.id == answer.option_id), None)
        if option is None or option.disabled:
            raise DocumentError("请选择当前问题的有效选项", "invalid_answer")
        field, label = option.input, option.label
    elif answer.option_id is not None:
        raise DocumentError("当前问题需要输入内容", "invalid_answer")
    value = answer.text or ""
    if any(ord(char) < 32 and char not in "\n\t" for char in value):
        raise DocumentError("输入包含无效字符", "invalid_answer")
    if field:
        if (field.required and not value) or len(value) > field.max_length:
            raise DocumentError(
                f"请填写{field.label}（最多 {field.max_length} 字）", "invalid_answer"
            )
        if field.type == "number" and value:
            try:
                number = int(value)
            except ValueError as error:
                raise DocumentError("请输入整数", "invalid_answer") from error
            if (field.min is not None and number < field.min) or (
                field.max is not None and number > field.max
            ):
                raise DocumentError("输入数字超出允许范围", "invalid_answer")
    elif value:
        raise DocumentError("该选项无需附加输入", "invalid_answer")
    return {"option_id": answer.option_id, "text": value or None, "label": label}


def destination_question(root: str | None) -> PendingInput:
    field = InputField(type="path", label="保存目录", placeholder=root or "已授权目录内的路径")
    return PendingInput(
        kind="save_destination",
        prompt="这份文件要保存到哪里？",
        description="本地保存时会列出最终文件路径。" if root else "当前环境可保存到工作台。",
        options=[
            InputOption(id="workspace", label="工作台"),
            InputOption(
                id="mac",
                label="Mac 本地",
                disabled=not root,
                reason=None if root else "当前环境未启用本地目录",
                input=field,
            ),
            InputOption(
                id="custom_path",
                label="其他，输入路径",
                disabled=not root,
                reason=None if root else "需要已授权的本地目录",
                input=field,
            ),
        ],
    )
