"""Public entry points are a projection of the complete, validated Skill catalog."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.core.skill_catalog import presentation_catalog, skill_catalog


class Invocation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    executor: Literal["image-session", "document"]
    plugin: Literal["auto", "local-files"] | None = None


def capabilities() -> list[dict]:
    from app.modules.agents.skills import load_skill

    result = []
    for identifier, entry in skill_catalog().items():
        load_skill(identifier)  # Validate resources and dependencies, including internal Skills.
        invocation = (
            Invocation.model_validate(entry["invocation"]) if entry.get("invocation") else None
        )
        # Third-party image Skills remain discoverable without a second menu registration.
        if invocation is None and identifier in presentation_catalog():
            invocation = Invocation(name=entry["presentation"]["name"], executor="image-session")
        if (
            invocation
            and invocation.executor == "image-session"
            and identifier not in presentation_catalog()
        ):
            raise ValueError(f"图片执行入口没有制作配置：{identifier}")
        if (
            invocation
            and invocation.executor == "document"
            and identifier not in {"document-workflow", "local-file-workflow"}
        ):
            raise ValueError(f"文档执行入口没有实现：{identifier}")
        result.append(
            {
                "id": identifier,
                "name": invocation.name if invocation else identifier,
                "description": entry["description"],
                "user_invocable": invocation is not None,
                "invocation": invocation.model_dump() if invocation else None,
            }
        )
    return result


def presentation_methods() -> list[dict]:
    return [
        {
            "id": "native",
            "name": "原生可编辑",
            "description": "文字、图表和页面元素可单独编辑。",
            "executor": "native-project",
        },
        *(
            {
                "id": identifier,
                "name": profile.name,
                "description": skill_catalog()[identifier]["description"],
                "executor": "image-session",
            }
            for identifier, profile in presentation_catalog().items()
        ),
    ]
