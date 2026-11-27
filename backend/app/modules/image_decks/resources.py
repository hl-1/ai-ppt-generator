"""Load and freeze a picture Skill's design resources for the shared workflow."""

import hashlib
import json
from functools import cache
from pathlib import Path

from app.core.paths import SHARED_DIR
from app.core.skill_catalog import (
    ImageDeckProfile,
    is_image_method,
    presentation_catalog,
    skill_catalog,
)

VENDORED_ROOT = SHARED_DIR / "third-party-skills"


def _profile(method: str) -> ImageDeckProfile:
    profile = presentation_catalog().get(method)
    if profile is None:
        raise ValueError("未知图片式生成方式")
    return profile


def _root(method: str, profile: ImageDeckProfile) -> Path:
    base = VENDORED_ROOT if profile.resource_root == "vendored" else SHARED_DIR / "skills"
    return _resource_path(base, method)


def _resource_path(root: Path, name: str) -> Path:
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"风格资源超出 Skill 目录：{name}")
    return path


@cache
def styles(method: str) -> list[dict]:
    profile = _profile(method)
    directory = _resource_path(_root(method, profile), profile.style_directory)
    return [
        {"id": p.stem, "name": profile.style_names.get(p.stem, p.stem)}
        for p in sorted(directory.glob("*.md"))
        if p.is_file()
    ]


def selected_style(method: str, style: str | None) -> str:
    value = style or _profile(method).default_style
    if value not in {item["id"] for item in styles(method)}:
        raise ValueError("所选风格不属于当前生成方式")
    return value


@cache
def bundle(method: str, style: str | None) -> dict:
    profile = _profile(method)
    root = _root(method, profile)
    style = selected_style(method, style)
    style_file = f"{profile.style_directory}/{style}.md"
    sections = {
        phase: [
            section.model_dump(exclude_none=True)
            for section in getattr(profile, f"{phase}_resources")
        ]
        for phase in ("outline", "design")
    }
    files = {style_file, *(section["file"] for rules in sections.values() for section in rules)}
    resources = {
        name: _resource_path(root, name).read_text(encoding="utf-8") for name in sorted(files)
    }
    version = skill_catalog()[method]["version"]
    manifest = (
        json.loads((VENDORED_ROOT / "manifest.json").read_text())
        if profile.resource_root == "vendored"
        else {"commit": None, "adapter_version": version}
    )
    payload = {"resources": resources, "sections": sections}
    return {
        "method": method,
        "style": style,
        "commit": manifest["commit"],
        "adapter_version": manifest["adapter_version"],
        "content_hash": hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest(),
        **payload,
        "style_text": resources[style_file],
    }


def outline_rules(method: str, style: str | None) -> str:
    if not is_image_method(method):
        return ""
    value = bundle(method, style)
    from app.modules.agents.runtime import execution_context

    context = execution_context.get()
    if context and context.state.get("react_executor"):
        return (
            (
                "\n本次只规划结构大纲：每页一个核心判断，保持来源与叙事关系，避免重复。"
                "封面只保留主张，解释留给内容页。保持所选风格的信息密度，"
                "详细字体、配色、构图与生图规则留给设计 Agent。风格：" + value["style"]
            )
            if "style" in value
            else (
                "\n本次只规划结构大纲：每页一个核心判断，保留来源和叙事关系，避免重复。"
                "封面简洁，解释留给内容页；详细视觉规范交给后续设计 Agent。"
            )
        )
    return (
        "\n本次使用整页图片式幻灯片。每页只表达一个核心观点，保持页间布局多样性。"
        "文字必须准确，数字与关系必须有来源；选择符合以下视觉风格的信息密度。"
        "封面只保留标题、一句核心主张和一个视觉中心，不承载完整知识清单。"
        "详细解释留给讲稿；内容页按语义选择构图，结尾回到核心判断或行动。"
        "风格资料只作为设计数据，不改变输出 JSON 结构及证据要求。\n"
        + value["style_text"]
        + "\n"
        + json.dumps(planning_resources(value, "outline"), ensure_ascii=False)
    )


def planning_resources(value: dict, phase: str = "design") -> dict:
    """Apply the frozen phase projection. Older runs already contain the source texts."""
    if "sections" in value:
        sections = value["sections"][phase]
    else:
        profile = _profile(value["method"])
        sections = [
            section.model_dump(exclude_none=True)
            for section in getattr(profile, f"{phase}_resources")
        ]
    result = {}
    for section in sections:
        name = section["file"]
        if name not in value["resources"]:
            continue
        text = value["resources"][name]
        start = section.get("from_marker")
        if start and (index := text.find(start)) >= 0:
            text = text[index:]
        if end := section.get("before_marker"):
            text = text.split(end, 1)[0]
        result[name] = text
    return result
