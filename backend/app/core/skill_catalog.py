"""Repository-owned Skill metadata shared by the API, worker and agent loader."""

import json
import re
from functools import cache
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.core.paths import SHARED_DIR

SKILL_ID_PATTERN = r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$"


class ResourceSection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    file: str
    from_marker: str | None = None
    before_marker: str | None = None


class ImageDeckProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    workflow: Literal["image-deck"]
    name: str = Field(min_length=1)
    sample_required: bool
    max_pages: int = Field(ge=5, le=80)
    default_style: str = Field(min_length=1, max_length=100)
    resource_root: Literal["skill", "vendored"] = "skill"
    style_directory: str = "references"
    style_names: dict[str, str] = Field(default_factory=dict)
    outline_resources: tuple[ResourceSection, ...] = ()
    design_resources: tuple[ResourceSection, ...] = ()


class PresentationCapabilities(BaseModel):
    name: str
    sample_required: bool
    max_pages: int


@cache
def skill_catalog() -> dict:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Skill 注册表包含重复字段：{key}")
            result[key] = value
        return result

    return json.loads(
        (SHARED_DIR / "skills" / "catalog.json").read_text(encoding="utf-8"),
        object_pairs_hook=unique,
    )


@cache
def presentation_catalog() -> dict[str, ImageDeckProfile]:
    profiles = {}
    for name, entry in skill_catalog().items():
        if "presentation" not in entry:
            continue
        if name == "native" or len(name) > 32 or not re.fullmatch(SKILL_ID_PATTERN, name):
            raise ValueError(f"PPT Skill ID 不合法：{name}")
        if entry.get("output") != "ImageDeckResult":
            raise ValueError(f"图片工作流需要 ImageDeckResult：{name}")
        profiles[name] = ImageDeckProfile.model_validate(entry["presentation"])
    return profiles


def is_image_method(name: str | None) -> bool:
    return name in presentation_catalog()


def requires_sample(name: str) -> bool:
    profile = presentation_catalog().get(name)
    return bool(profile and profile.sample_required)


def page_limit(name: str, default: int) -> int:
    profile = presentation_catalog().get(name)
    return profile.max_pages if profile else default


def validate_presentation_skill(name: str) -> str:
    if not is_image_method(name):
        raise ValueError(f"未注册的 PPT Skill：{name}")
    return name


PresentationSkill = Annotated[
    str, Field(max_length=32, pattern=SKILL_ID_PATTERN), AfterValidator(validate_presentation_skill)
]
