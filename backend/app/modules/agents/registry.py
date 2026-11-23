"""Freeze trusted role specifications; Skill dependencies never expand authority."""

import hashlib
import json
from functools import lru_cache

from pydantic import BaseModel

from app.core.paths import SHARED_DIR
from app.modules.agents.skills import Skill, load_skill


class AgentSpec(BaseModel):
    role: str
    version: str
    instructions: str
    skills: dict[str, Skill]
    allowed_tools: list[str]
    can_commit_project: bool = False
    content_hash: str = ""

    def tools_for(self, skill: Skill) -> set[str]:
        def declared(item):
            return set(item.tools).union(*(declared(dep) for dep in item.dependencies.values()))

        return set(self.allowed_tools) & declared(skill)


@lru_cache
def load_agent(role: str) -> AgentSpec:
    catalog = json.loads((SHARED_DIR / "agents/catalog.json").read_text())
    if role not in catalog:
        raise ValueError(f"未知角色：{role}")
    data = dict(catalog[role])
    data["skills"] = {name: load_skill(name) for name in data["skills"]}
    spec = AgentSpec(
        role=role, instructions=(SHARED_DIR / "agents" / role / "AGENT.md").read_text(), **data
    )
    spec.content_hash = hashlib.sha256(spec.model_dump_json().encode()).hexdigest()
    return spec
