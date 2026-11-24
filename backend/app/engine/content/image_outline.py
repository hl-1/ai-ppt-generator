"""Content contract for image Skills, independent of native slide planning."""

import copy

from pydantic import BaseModel, Field

from app.engine.content.outline import DeckBlueprint, PageRole

IMAGE_OUTLINE_CONTRACT = "skill-content-v1"


class ImageOutlinePageDraft(BaseModel):
    review_with: list[int] = Field(
        default_factory=list,
        max_length=100,
        description="需要共同核对的其他页面序号，从1开始；普通共用来源无需绑定",
    )
    title: str = Field(min_length=1, max_length=100)
    objective: str = Field(min_length=1, max_length=300)
    key_message: str = Field(default="", max_length=200)
    key_points: list[str] = Field(min_length=2, max_length=5)
    source_refs: list[str] = Field(default_factory=list, max_length=10)
    page_role: PageRole = "content"
    visual: str | None = Field(default=None, max_length=120)


class ImageOutlineDraft(BaseModel):
    pages: list[ImageOutlinePageDraft]
    blueprint: DeckBlueprint = Field(default_factory=DeckBlueprint)


def image_outline_page(page: dict) -> dict:
    """Project legacy storage and frozen inputs onto the Skill content contract.

    Keep page identity for matching design directions. Native renderer fields must
    never become instructions to the Skill's outline or image planners.
    """
    fields = {"id", *ImageOutlinePageDraft.model_fields}
    return {key: copy.deepcopy(value) for key, value in page.items() if key in fields}
