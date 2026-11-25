"""Read pinned third-party resources; executable tools remain application-owned."""

import hashlib
import json
from functools import lru_cache

from app.core.paths import SHARED_DIR

METHODS = ("baoyu-slide-deck", "codex-ppt")
# These adapters turn supplied material into slide images; topic research belongs to native mode.
INPUT_MODES = {method: ["text", "document"] for method in METHODS}
ROOT = SHARED_DIR / "third-party-skills"
BAOYU_NAMES = {
    "blueprint": "技术蓝图",
    "chalkboard": "黑板教学",
    "corporate": "商务专业",
    "minimal": "极简",
    "sketch-notes": "手绘笔记",
    "hand-drawn-edu": "手绘教学",
    "watercolor": "水彩",
    "dark-atmospheric": "深色氛围",
    "notion": "Notion 清爽",
    "bold-editorial": "大胆杂志",
    "editorial-infographic": "信息图杂志",
    "fantasy-animation": "奇幻动画",
    "intuition-machine": "技术信息图",
    "pixel-art": "像素艺术",
    "scientific": "科学研究",
    "vector-illustration": "矢量插画",
    "vintage": "复古",
}


@lru_cache
def styles(method: str) -> list[dict]:
    if method not in METHODS:
        raise ValueError("未知图片式生成方式")
    directory = ROOT / method / "references"
    if method == "baoyu-slide-deck":
        directory /= "styles"
    return [
        {"id": p.stem, "name": BAOYU_NAMES.get(p.stem, p.stem)}
        for p in sorted(directory.glob("*.md"))
    ]


def selected_style(method: str, style: str | None) -> str:
    default = "blueprint" if method == "baoyu-slide-deck" else "清爽专业风"
    value = style or default
    if value not in {item["id"] for item in styles(method)}:
        raise ValueError("所选风格不属于当前生成方式")
    return value


@lru_cache
def bundle(method: str, style: str | None) -> dict:
    style = selected_style(method, style)
    files = (
        [
            f"references/styles/{style}.md",
            "references/analysis-framework.md",
            "references/outline-template.md",
            "references/layouts.md",
            "references/content-rules.md",
            "references/base-prompt.md",
            "references/design-guidelines.md",
        ]
        if method == "baoyu-slide-deck"
        else [
            f"references/{style}.md",
            "docs/outline-style-and-sample.md",
            "docs/slide-generation-and-subagents.md",
            "docs/user-supplied-assets.md",
            "docs/project-assembly-and-reporting.md",
        ]
    )
    resources = {name: (ROOT / method / name).read_text(encoding="utf-8") for name in files}
    manifest = json.loads((ROOT / "manifest.json").read_text())
    content_hash = hashlib.sha256(json.dumps(resources, sort_keys=True).encode()).hexdigest()
    return {
        "method": method,
        "style": style,
        "commit": manifest["commit"],
        "adapter_version": manifest["adapter_version"],
        "content_hash": content_hash,
        "resources": resources,
        "style_text": resources[files[0]],
    }


def outline_rules(method: str, style: str | None) -> str:
    if method not in METHODS:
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
    """Use relevant design sections; CLI, packaging and dispatch belong to the app."""
    resources = value["resources"]
    if value["method"] == "baoyu-slide-deck":
        names = (
            ["references/analysis-framework.md", "references/content-rules.md"]
            if phase == "outline"
            else [
                "references/analysis-framework.md",
                "references/outline-template.md",
                "references/layouts.md",
                "references/content-rules.md",
                "references/design-guidelines.md",
            ]
        )
        result = {name: resources[name] for name in names if name in resources}
        if phase != "outline" and "references/base-prompt.md" in resources:
            result["references/base-prompt.md"] = resources["references/base-prompt.md"].split(
                "## STYLE_INSTRUCTIONS", 1
            )[0]
        return result
    result = {}
    for name, text in resources.items():
        if name == "docs/outline-style-and-sample.md":
            result[name] = text.split("## Generate One Sample Slide For Approval")[0]
        elif phase != "outline" and name == "docs/slide-generation-and-subagents.md":
            start = text.find("Use a structured visual brief")
            result[name] = (
                text[start:].split("## Parallel Slide Generation")[0] if start >= 0 else text
            )
        elif phase != "outline" and name == "docs/project-assembly-and-reporting.md":
            result[name] = (
                "## Quality Check And Repair"
                + text.split("## Quality Check And Repair", 1)[-1].split("## Assembly")[0]
            )
    return result
