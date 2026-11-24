"""Reuse completed planning artifacts only for matching, versioned project inputs."""

import copy

from sqlalchemy import select

from app.infrastructure.database.session import async_session_factory
from app.modules.agents.contracts import fingerprint
from app.modules.agents.models import AgentArtifact, AgentRun
from app.modules.agents.runtime import execution_context
from app.modules.image_decks.citations import image_has_internal_refs

STAGES = {"evidence", "content", "visual_plan", "sample_bundle"}


def cache_key(run, root, refs):
    if run.input.get("reuse_saved"):
        return None
    if root.input.get("image_pipeline_version", 1) < 2 or run.stage not in STAGES:
        return None
    if run.input.get("feedback") or run.input.get("round", 0):
        return None
    sid = run.input.get("page_id")
    page = next((p for p in root.input["pages"] if p["id"] == sid), None)
    payloads = {r["kind"]: copy.deepcopy(r["payload"]) for r in refs}
    # Target admission is enforced by the root, and does not change the confirmed brief.
    if "deck_plan" in payloads:
        payloads["deck_plan"].pop("targets", None)
    if run.stage == "visual_plan" and root.input.get("image_pipeline_version", 1) >= 3:
        # Directions are page outputs in v3; the page planner reads only the common system.
        payloads.get("visual_system", {}).pop("slides", None)
        payloads.pop("content_review", None)  # Admission is rechecked, never cached by a run ID.
    value = {
        "schema_version": 2,
        "pipeline_version": root.input.get("image_pipeline_version", 1),
        "stage": run.stage,
        "skill": run.skill,
        "agent_spec": run.agent_spec,
        "model": root.input["text_model_config"],
        "instruction": root.instruction,
        "title": root.input["title"],
        "audience": root.input.get("audience"),
        "tone": root.input.get("tone"),
        "sources": root.input["sources"],
        "page": page,
        "inputs": payloads,
    }
    if run.stage in {"visual_plan", "sample_bundle"}:
        value.update(
            bundle=root.input["bundle"],
            sample_version=root.input.get("sample_version"),
            sample_key=root.input.get("sample_key"),
            image_model=root.input["model_config"],
        )
    if run.stage == "sample_bundle":
        value.update(pages=root.input["pages"], design_plan=root.input.get("design_plan"))
    return fingerprint(value)


async def lookup(run, root, refs):
    key = cache_key(run, root, refs)
    if key is None:
        return None
    context = execution_context.get()
    context.state["cache_key"] = key
    async with async_session_factory() as session:
        artifact = await session.scalar(
            select(AgentArtifact)
            .join(AgentRun, AgentRun.id == AgentArtifact.run_id)
            .where(
                AgentRun.project_id == root.project_id,
                AgentRun.status == "completed",
                AgentRun.stage == run.stage,
                AgentArtifact.data["cache_key"].astext == key,
            )
            .order_by(AgentArtifact.created_at.desc())
            .limit(1)
        )
    if artifact is None:
        return None
    if artifact.data.get("content_hash") != fingerprint(artifact.data["payload"]):
        return None
    payload = artifact.data["payload"]
    if any(
        image_has_internal_refs(part)
        for part in [payload, payload.get("content", {}), payload.get("visual_plan", {})]
    ):
        return None
    context.state["reused_artifact_id"] = str(artifact.id)
    await context.emit("cache_hit", {"message": "已复用同版本的规划结果"})
    return artifact.kind, copy.deepcopy(artifact.data["payload"])
