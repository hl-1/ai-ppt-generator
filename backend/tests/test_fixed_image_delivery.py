"""Exercise the real DAG and PPTX download with deterministic providers."""

import asyncio
import copy
import uuid
from io import BytesIO

import pytest
from pptx import Presentation
from sqlalchemy import select

from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.modules.agents.delivery_policy import new_delivery
from app.modules.agents.models import AgentDelivery, AgentRun
from app.modules.agents.multi_tasks import execute_multi_agent_run
from app.modules.projects.models import Project
from tests.test_agent_workflow_recovery import ReactModel
from tests.test_image_decks import Images, project
from tests.test_multi_agents import drain
from tests.test_slide_ai_edit_api import _sign_up

pytest_plugins = ["tests.test_multi_agents"]


@pytest.fixture(autouse=True)
def no_live_research(monkeypatch):
    monkeypatch.setattr(get_settings(), "firecrawl_api_key", "")


class FixedModel(ReactModel):
    def bind_tools(self, tools):
        raise AssertionError("Fixed scheduling must not call a tool-selection model")


def test_interactive_timeouts_do_not_inherit_automatic_delivery_reserves(monkeypatch):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from app.modules.agents.delivery_policy import call_timeout

    now = datetime.now(UTC)
    root = SimpleNamespace(
        deadline=now + timedelta(seconds=600),
        input={
            "execution_policy": "fixed-image-v1",
            "text_model_config": {"timeout_seconds": 240},
        },
    )
    run = SimpleNamespace(stage="outline_draft")
    assert call_timeout(run, root) == 240
    root.deadline = now + timedelta(seconds=100)
    assert 99 <= call_timeout(run, root) <= 100
    root.deadline = now + timedelta(seconds=600)
    root.input["delivery_id"] = "automatic"
    assert call_timeout(run, root) == 35
    root.deadline = now + timedelta(seconds=450)
    assert call_timeout(run, root) == 0


async def test_empty_timeout_keeps_the_failure_reason_and_never_claims_an_artifact(
    client, monkeypatch
):
    from langchain_core.runnables import RunnableLambda

    from app.modules.agents.models import AgentEvent

    headers, base, root_id = await start(client, monkeypatch)

    class TimeoutModel(FixedModel):
        def with_structured_output(self, schema, **kwargs):
            if schema.__name__ != "SelectedContentBatch":
                return super().with_structured_output(schema, **kwargs)

            async def invoke(inputs):
                raise TimeoutError()

            return RunnableLambda(invoke)

    images = Images()
    root = await drain(
        root_id, {"skill_chat_model": TimeoutModel(), "skill_image_provider": images}
    )
    assert root.status == "failed"
    assert root.error and "超时" in root.error
    assert root.state["failure"]["code"] == "time_limit"
    assert not images.calls
    children = (await client.get(base + f"/agent-runs/{root_id}/children", headers=headers)).json()
    failed = [c for c in children if c["failure"].get("code") == "time_limit"]
    assert failed and all(c["status"] == "failed" and c["error"] for c in failed)
    async with async_session_factory() as session:
        events = list(
            await session.scalars(
                select(AgentEvent).where(
                    AgentEvent.run_id.in_([uuid.UUID(c["id"]) for c in failed]),
                    AgentEvent.kind == "failed",
                )
            )
        )
    assert len(events) == len(failed)
    assert all(e.data["failure"]["code"] == "time_limit" for e in events)
    assert all("超时" in e.data["message"] and "artifact_id" not in e.data for e in events)


async def start(client, monkeypatch, pages=5, *, admitted=False, relations=None):
    monkeypatch.setattr(get_settings(), "agent_react_enabled", True)
    monkeypatch.setattr(get_settings(), "image_content_pipeline_enabled", True)
    headers = await _sign_up(client)
    base = await project(client, headers)
    async with async_session_factory() as session:
        row = await session.get(Project, uuid.UUID(base.rsplit("/", 1)[1]))
        row.page_count = pages
        row.outline.pages = [
            {
                **copy.deepcopy(row.outline.pages[i % 5]),
                "id": str(uuid.uuid4()),
                "title": f"验证第 {i + 1} 页",
                **({"review_with": relations.get(i + 1, [])} if relations is not None else {}),
            }
            for i in range(pages)
        ]
        delivery, envelope = new_delivery(row)
        if admitted:
            from app.modules.agents.delivery_policy import capacity_plan

            envelope["capacity"] = capacity_plan(pages)
        row.skill_session = {"id": uuid.uuid4().hex, "phase": "started", "delivery": envelope}
        session.add(delivery)
        await session.commit()
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={"request_key": "fixed-deck", "action": "all"},
    )
    assert response.status_code == 202, response.text
    return headers, base, response.json()["id"]


@pytest.mark.parametrize("always_truncated", [False, True])
async def test_review_truncation_retries_with_more_space_once_and_keeps_completed_work(
    client, monkeypatch, always_truncated
):
    from langchain_core.messages import AIMessage
    from langchain_core.runnables import RunnableLambda

    from app.modules.agents.models import AgentArtifact, AgentCall
    from app.modules.agents.runtime import execution_context

    class TruncatedReviewModel(FixedModel):
        def __init__(self):
            super().__init__()
            self.review_limits = []

        def model_copy(self, *, update=None, **kwargs):
            value = copy.copy(self)
            value.__dict__.update(update or {})
            return value

        def with_structured_output(self, schema, **kwargs):
            normal = super().with_structured_output(schema, **kwargs)

            async def invoke(inputs):
                stage = execution_context.get().durable_run.stage
                if schema.__name__ == "ReviewReport" and stage == "content_plan_review":
                    self.review_limits.append(self.max_tokens)
                    if always_truncated or len(self.review_limits) == 1:
                        return {
                            "raw": AIMessage(
                                content='{"issues":[',
                                response_metadata={
                                    "status": "incomplete",
                                    "incomplete_details": {"reason": "max_output_tokens"},
                                },
                                usage_metadata={
                                    "input_tokens": 100,
                                    "output_tokens": self.max_tokens,
                                    "total_tokens": 100 + self.max_tokens,
                                    "output_token_details": {"reasoning": self.max_tokens},
                                },
                            )
                        }
                return await normal.ainvoke(inputs)

            return RunnableLambda(invoke)

    headers, base, root_id = await start(client, monkeypatch)
    model, images = TruncatedReviewModel(), Images()
    root = await drain(root_id, {"skill_chat_model": model, "skill_image_provider": images})
    assert model.review_limits == [65_536, 131_072]
    async with async_session_factory() as session:
        children = list(
            (
                await session.scalars(
                    select(AgentRun).where(AgentRun.root_run_id == uuid.UUID(root_id))
                )
            ).all()
        )
        preparation = [c for c in children if c.stage in {"content_baseline", "visual_system"}]
        assert len(preparation) == 2
        assert all(c.status == "completed" and c.attempt == 1 for c in preparation)
        review = next(c for c in children if c.stage == "content_plan_review")
        calls = list(
            (
                await session.scalars(
                    select(AgentCall)
                    .where(AgentCall.run_id == review.id, AgentCall.kind == "model")
                    .order_by(AgentCall.created_at)
                )
            ).all()
        )
        assert len(calls) == 2
        assert all(c.status == "completed" for c in calls)
        assert calls[0].actual_tokens == 65_636
        assert calls[0].data["result"] == {
            "output_limit": 65_536,
            "input_tokens": 100,
            "output_tokens": 65_536,
            "reasoning_tokens": 65_536,
            "status": "incomplete",
            "incomplete_reason": "max_output_tokens",
        }
        if always_truncated:
            assert root.status == "failed"
            assert root.state["failure"]["reason"] == "max_output_tokens"
            assert root.state["failure"]["output_limit"] == 131_072
            assert not images.calls
            assert not (
                await session.scalars(
                    select(AgentArtifact).where(AgentArtifact.run_id == review.id)
                )
            ).all()
        else:
            assert root.status == "completed", root.error
    if not always_truncated:
        download = await client.get(base + "/image-deck/export", headers=headers)
        assert download.status_code == 200
        assert len(Presentation(BytesIO(download.content)).slides) == 5
        assert len(images.calls) == 5


@pytest.mark.parametrize("pages", [5, 20])
async def test_fixed_deck_has_no_coordination_calls_and_downloads_complete_pptx(
    client, monkeypatch, pages
):
    headers, base, root_id = await start(client, monkeypatch, pages)
    model, images = FixedModel(), Images()
    root = await drain(root_id, {"skill_chat_model": model, "skill_image_provider": images})
    assert root.status == "completed", (root.error, root.state)
    assert len(images.calls) == pages
    download = await client.get(base + "/image-deck/export", headers=headers)
    assert download.status_code == 200, download.text[:100] if download.status_code != 200 else ""
    assert len(Presentation(BytesIO(download.content)).slides) == pages
    async with async_session_factory() as session:
        children = list(
            await session.scalars(select(AgentRun).where(AgentRun.root_run_id == root.id))
        )
        assert not any(c.stage == "react_coordinate" for c in children)
        assert all(len(c.input["page_ids"]) <= 3 for c in children if c.stage == "content_batch")
        assert all(c.deadline == root.deadline for c in children)
        ledger = await session.get(AgentDelivery, uuid.UUID(root.input["delivery_id"]))
        assert ledger.state["usage"]["images"] == pages


@pytest.mark.parametrize("persistent", [False, True])
async def test_copy_repair_is_local_bounded_and_does_not_block_other_pages(
    client, monkeypatch, persistent
):
    headers, base, root_id = await start(client, monkeypatch)
    model, images = FixedModel(), Images()
    model.gap, model.persistent = "first", persistent
    root = await drain(root_id, {"skill_chat_model": model, "skill_image_provider": images})
    assert root.status == ("failed" if persistent else "completed"), (root.error, root.state)
    assert len(images.calls) == (4 if persistent else 5)
    async with async_session_factory() as session:
        drafts = list(
            await session.scalars(
                select(AgentRun).where(
                    AgentRun.root_run_id == root.id, AgentRun.stage == "content_batch"
                )
            )
        )
        assert all(len(r.input["page_ids"]) == 1 for r in drafts if ":repair:" in r.task_key)
        assert len(drafts) <= 4
        from app.modules.image_decks.content_models import ContentCheckpoint

        strategies = list(
            await session.scalars(
                select(ContentCheckpoint).where(
                    ContentCheckpoint.project_id == root.project_id,
                    ContentCheckpoint.kind == "repair_strategy",
                )
            )
        )
        assert bool(strategies) is not persistent


async def test_unresolved_copy_does_not_discard_related_candidates_and_explains_recovery(
    client, monkeypatch
):
    headers, base, root_id = await start(client, monkeypatch, relations={1: [2], 2: [3]})
    model, images = FixedModel(), Images()
    model.gap, model.persistent = "first", True
    root = await drain(root_id, {"skill_chat_model": model, "skill_image_provider": images})
    assert root.status == "failed", (root.error, root.state)
    first, second, third, fourth, fifth = [p["id"] for p in root.input["pages"]]
    assert root.state["copy_blocked_pages"] == [first]
    assert set(root.state["image"]) == {second, third, fourth, fifth}
    assert len(images.calls) == 4
    assert "review_task" not in root.state
    deck = (await client.get(base + "/image-deck", headers=headers)).json()
    statuses = {page["id"]: page["status"] for page in deck["pages"]}
    assert statuses == {
        first: "failed",
        second: "awaiting_review",
        third: "awaiting_review",
        fourth: "ready",
        fifth: "ready",
    }
    assessment = (
        await client.get(base + f"/agent-runs/{root_id}/recovery", headers=headers)
    ).json()
    assert assessment["code"] == "needs_changes" and not assessment["eligible"]
    assert assessment["action"] == "none"
    detail = assessment["failure"]["page_details"][0]
    assert detail["page_id"] == first and detail["page_number"] == 1
    assert detail["issues"][0]["message"] == "本页断言缺少依据"
    assert deck["review_page_count"] == 0
    assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 409
    async with async_session_factory() as session:
        historical = await session.get(AgentRun, root.id)
        historical.state = {k: v for k, v in historical.state.items() if k != "copy_policy_version"}
        await session.commit()
    assessment = (
        await client.get(base + f"/agent-runs/{root_id}/recovery", headers=headers)
    ).json()
    assert assessment["code"] == "needs_changes" and assessment["action"] == "restart"


async def test_visual_redraw_only_affects_rejected_page(client, monkeypatch):
    _, _, root_id = await start(client, monkeypatch)
    model, images = FixedModel(), Images()
    model.image_bad_once = True
    root = await drain(root_id, {"skill_chat_model": model, "skill_image_provider": images})
    assert root.status == "completed", (root.error, root.state)
    assert len(images.calls) == 6


async def test_deadline_is_not_reset_by_new_root(client, monkeypatch):
    from datetime import UTC, datetime, timedelta

    _, _, root_id = await start(client, monkeypatch)
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(root_id))
        root.deadline = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()
    images = Images()
    await execute_multi_agent_run(
        {"skill_chat_model": FixedModel(), "skill_image_provider": images}, root_id
    )
    assert not images.calls


async def test_interactive_sample_and_full_deck_use_the_same_fixed_policy(client, monkeypatch):
    for name in (
        "agent_react_enabled",
        "image_content_pipeline_enabled",
        "skill_fixed_image_enabled",
    ):
        monkeypatch.setattr(get_settings(), name, True)
    headers = await _sign_up(client)
    base = await project(client, headers)
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={
            "request_key": "interactive-sample",
            "action": "sample",
        },
    )
    assert response.status_code == 202, response.text
    images = Images()
    worker = {"skill_chat_model": FixedModel(), "skill_image_provider": images}
    sample = await drain(response.json()["id"], worker)
    assert sample.status == "completed", sample.error
    state = (await client.get(base + "/image-deck", headers=headers)).json()
    approved = await client.post(
        base + "/image-deck/approve-sample",
        headers=headers,
        json={
            "revision": state["revision"],
            "version_id": state["sample_candidate_version_id"],
        },
    )
    assert approved.status_code == 200, approved.text
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={
            "request_key": "interactive-all",
            "action": "all",
            "revision": approved.json()["revision"],
        },
    )
    assert response.status_code == 202, response.text
    done = await drain(response.json()["id"], worker)
    assert done.status == "completed", (done.error, done.state)
    assert done.input["execution_policy"] == sample.input["execution_policy"] == "fixed-image-v1"
    assert len(images.calls) == 5
    download = await client.get(base + "/image-deck/export", headers=headers)
    assert download.status_code == 200
    assert len(Presentation(BytesIO(download.content)).slides) == 5


async def test_cross_page_repair_rechecks_exact_versions(client, monkeypatch):
    import json

    from langchain_core.messages import AIMessage
    from langchain_core.runnables import RunnableLambda

    from app.modules.agents.runtime import execution_context

    _, _, root_id = await start(client, monkeypatch)
    async with async_session_factory() as session:
        row = await session.get(AgentRun, uuid.UUID(root_id))
        pages = copy.deepcopy(row.input["pages"])
        pages[0]["review_with"] = [2]
        row.input = {**row.input, "pages": pages}
        await session.commit()

    class CrossModel(FixedModel):
        cross_calls = 0

        def with_structured_output(self, schema, **kwargs):
            original = super().with_structured_output(schema, **kwargs)
            if schema.__name__ == "SelectedContentBatch":

                async def draft(inputs):
                    result = await original.ainvoke(inputs)
                    if execution_context.get().durable_run.input.get("feedback"):
                        value = json.loads(result["raw"].content)
                        for page in value["pages"]:
                            page["speaker_notes"] += "跨页对比沿用相同的项目目标。"
                        result["raw"].content = json.dumps(value)
                    return result

                return RunnableLambda(draft)
            if schema.__name__ != "ReviewReport":
                return original

            async def invoke(inputs):
                run = execution_context.get().durable_run
                if run.stage != "dependency_review":
                    return await original.ainvoke(inputs)
                self.cross_calls += 1
                issues = (
                    []
                    if self.cross_calls > 1
                    else [
                        {
                            "issue_id": "model-generated-id",
                            "severity": "error",
                            "owner": "content",
                            "page_id": run.input["page_ids"][0],
                            "message": "核对跨页关系",
                            "acceptance": "关系一致",
                            "rule_code": "relation",
                            "anchor_id": "page",
                        }
                    ]
                )
                return {"raw": AIMessage(content=json.dumps({"issues": issues}))}

            return RunnableLambda(invoke)

    model, images = CrossModel(), Images()
    root = await drain(root_id, {"skill_chat_model": model, "skill_image_provider": images})
    assert root.status == "completed", (root.error, root.state)
    assert model.cross_calls == 2
    assert len(images.calls) == 5
    from app.modules.agents.contracts import fingerprint

    async with async_session_factory() as session:
        checks = list(
            await session.scalars(
                select(AgentRun).where(
                    AgentRun.root_run_id == root.id, AgentRun.stage == "dependency_review"
                )
            )
        )
    for check in checks:
        # The immutable task fingerprint includes the exact versions it reviewed.
        deps = list(
            dict.fromkeys([root.state["plan_review_task"], *check.input["approval_runs"].values()])
        )
        assert check.input_hash == fingerprint(
            {"root": root.input_hash, "key": check.task_key, "data": check.input, "deps": deps}
        )


async def continuous_drain(root_id, worker):
    """Dispatch every ready job as soon as a predecessor finishes, like ARQ."""
    jobs, scheduled = set(), set()
    try:
        for _ in range(200):
            async with async_session_factory() as session:
                root = await session.get(AgentRun, uuid.UUID(root_id))
                rows = list(
                    await session.scalars(
                        select(AgentRun).where(
                            (AgentRun.id == root.id) | (AgentRun.root_run_id == root.id),
                            AgentRun.status == "queued",
                        )
                    )
                )
            for row in rows:
                if row.id not in scheduled:
                    scheduled.add(row.id)
                    jobs.add(asyncio.create_task(execute_multi_agent_run(worker, str(row.id))))
            if root.status in {"completed", "failed", "budget_exhausted"}:
                return root
            assert jobs, root.state
            done, jobs = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        raise AssertionError("DAG did not terminate")
    finally:
        for task in jobs:
            task.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)


async def test_ten_images_overlap_and_slow_copy_does_not_block_other_pages(client, monkeypatch):
    import json

    from langchain_core.runnables import RunnableLambda

    _, _, root_id = await start(client, monkeypatch, pages=20)
    first_image, ten_images, release_copy, release_images = (asyncio.Event() for _ in range(4))

    class SlowCopy(FixedModel):
        def with_structured_output(self, schema, **kwargs):
            original = super().with_structured_output(schema, **kwargs)
            if schema.__name__ != "SelectedContentBatch":
                return original

            async def invoke(inputs):
                payload = json.loads(inputs.to_messages()[-1].content)
                if any("第 4 页" in p["title"] for p in payload["pages"]):
                    await release_copy.wait()
                return await original.ainvoke(inputs)

            return RunnableLambda(invoke)

    class WaitingImages(Images):
        active = peak = 0

        async def generate(self, prompt, references=None):
            self.active += 1
            self.peak = max(self.peak, self.active)
            first_image.set()
            if self.active == 10:
                ten_images.set()
            try:
                await release_images.wait()
                return await super().generate(prompt, references)
            finally:
                self.active -= 1

    images = WaitingImages()
    task = asyncio.create_task(
        continuous_drain(
            root_id,
            {
                "skill_chat_model": SlowCopy(),
                "skill_image_provider": images,
            },
        )
    )
    try:
        await asyncio.wait_for(first_image.wait(), 15)
        assert not release_copy.is_set()  # An independent page is already generating.
        await asyncio.wait_for(ten_images.wait(), 15)
        release_copy.set()
        release_images.set()
        root = await asyncio.wait_for(task, 25)
        assert root.status == "completed", root.error
        assert images.peak == 10
        assert len(images.calls) == 20
    finally:
        release_copy.set()
        release_images.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_duplicate_parallel_upload_is_idempotent(client):
    headers = await _sign_up(client)
    created = await client.post(
        "/api/v1/skill-sessions",
        headers=headers,
        json={
            "skill": "codex-ppt",
            "request_key": uuid.uuid4().hex,
        },
    )
    base = "/api/v1/projects/" + created.json()["id"]

    async def upload():
        return await client.post(
            base + "/sources/upload",
            headers=headers,
            files={"file": ("material.txt", "材料正文用于验证上传恢复".encode(), "text/plain")},
        )

    results = await asyncio.gather(upload(), upload())
    assert all(r.status_code == 201 for r in results), [r.text for r in results]
    assert results[0].json()["id"] == results[1].json()["id"]
    assert len((await client.get(base, headers=headers)).json()["sources"]) == 1


@pytest.fixture
def registered_image_skill(monkeypatch, tmp_path):
    import json

    from app.core import skill_catalog
    from app.modules.agents import skills
    from app.modules.image_decks import resources

    name = "training-image-deck"
    catalog = copy.deepcopy(skill_catalog.skill_catalog())
    catalog[name] = {
        "description": "按培训材料制作图片式幻灯片。",
        "version": "1.0.0",
        "tools": catalog["codex-ppt"]["tools"],
        "output": "ImageDeckResult",
        "presentation": {
            "workflow": "image-deck",
            "name": "培训演示",
            "sample_required": True,
            "max_pages": 20,
            "default_style": "training",
            "design_resources": [{"file": "design.md", "before_marker": "## Appendix"}],
        },
    }
    skill_root = tmp_path / "skills"
    skill_root.mkdir()
    for existing in catalog.keys() - {name}:
        (skill_root / existing).symlink_to(skills.SHARED_DIR / "skills" / existing)
    (skill_root / "catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
    directory = skill_root / name
    (directory / "references").mkdir(parents=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Training test\n---\n按已确认材料制作培训演示。\n",
        encoding="utf-8",
    )
    (directory / "references" / "training.md").write_text("使用简洁的培训风格。", encoding="utf-8")
    (directory / "design.md").write_text("培训版式\n## Appendix\n附录", encoding="utf-8")

    caches = (
        skill_catalog.skill_catalog,
        skill_catalog.presentation_catalog,
        skills.load_skill,
        resources.styles,
        resources.bundle,
    )
    with monkeypatch.context() as patch:
        for module in (skill_catalog, skills, resources):
            patch.setattr(module, "SHARED_DIR", tmp_path)
        for function in caches:
            function.cache_clear()
        try:
            yield name
        finally:
            for function in caches:
                function.cache_clear()


@pytest.mark.parametrize("skill", ["codex-ppt", "baoyu-slide-deck", "training-image-deck"])
async def test_submission_to_download_keeps_one_delivery_clock(client, monkeypatch, request, skill):
    from datetime import UTC, datetime

    from app.engine.content.outline import OutlineDraft, OutlinePageDraft
    from tests.test_outlines_api import _pages

    if skill == "training-image-deck":
        assert request.getfixturevalue("registered_image_skill") == skill
        options = (await client.get("/api/v1/design/generation-methods")).json()
        option = next(item for item in options if item["id"] == skill)
        assert option["name"] == "培训演示"
        assert option["sample_required"] and option["max_pages"] == 20
        assert option["default_style"] == "training"
        assert option["styles"] == [{"id": "training", "name": "training"}]

    class OutlineProvider:
        async def generate(self, payload):
            return OutlineDraft(
                pages=[
                    OutlinePageDraft.model_validate(
                        {
                            **_pages()[i % 5],
                            "id": str(uuid.uuid4()),
                            "title": f"交付页 {i + 1}",
                            "review_with": {0: [2], 3: [5]}.get(i, []),
                        }
                    )
                    for i in range(payload.page_count)
                ]
            )

    monkeypatch.setattr(get_settings(), "agent_react_enabled", True)
    monkeypatch.setattr(get_settings(), "image_content_pipeline_enabled", True)
    monkeypatch.setattr(
        "app.infrastructure.llm.factory.create_outline_generator",
        lambda *a, **k: OutlineProvider(),
    )
    headers = await _sign_up(client)
    body = {
        "skill": skill,
        "request_key": uuid.uuid4().hex,
        "auto_generate": True,
        "page_count": 20,
        "instruction": "项目目标是提高效率。依据：每周节省三小时。",
        "submitted_at": datetime.now(UTC).isoformat(),
    }
    if skill == "codex-ppt":
        body.pop("auto_generate")
        body["instruction"] = "自动生成整稿，20 页，清爽专业风。" + body["instruction"]
    created = await client.post("/api/v1/skill-sessions", headers=headers, json=body)
    assert created.status_code == 201, created.text
    if skill == "training-image-deck":
        assert created.json()["skill_style"] == "training"
        assert created.json()["presentation"] == {
            "name": "培训演示",
            "sample_required": True,
            "max_pages": 20,
        }
    replay = await client.post("/api/v1/skill-sessions", headers=headers, json=body)
    assert replay.status_code == 201
    assert replay.json()["skill_session"] == created.json()["skill_session"]
    base = "/api/v1/projects/" + created.json()["id"]
    submitted = await client.post(base + "/skill-session/submit", headers=headers)
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["skill_session"]["delivery"]["capacity"]["eligible"]
    replay = await client.post(base + "/skill-session/submit", headers=headers)
    assert replay.status_code == 200
    async with async_session_factory() as session:
        roots = list(
            await session.scalars(
                select(AgentRun).where(
                    AgentRun.project_id == uuid.UUID(created.json()["id"]),
                    AgentRun.root_run_id.is_(None),
                )
            )
        )
        assert len(roots) == 1
        outline_id = str(roots[0].id)
    worker = {"skill_chat_model": FixedModel(), "skill_image_provider": Images()}
    outline = await drain(outline_id, worker)
    assert outline.status == "completed", (outline.error, outline.state)
    async with async_session_factory() as session:
        images = await session.scalar(
            select(AgentRun).where(
                AgentRun.project_id == outline.project_id,
                AgentRun.root_run_id.is_(None),
                AgentRun.id != outline.id,
            )
        )
        assert images is not None
        assert images.deadline == outline.deadline
        assert images.input["delivery_id"] == outline.input["delivery_id"]
        image_id = str(images.id)
        assert images.skill_name == skill
        assert images.input["execution_policy"] == "fixed-image-v1"
        if skill == "training-image-deck":
            from app.modules.image_decks.resources import planning_resources

            assert planning_resources(images.input["bundle"]) == {"design.md": "培训版式\n"}
    done = await drain(image_id, worker)
    assert done.status == "completed", (done.error, done.state)
    async with async_session_factory() as session:
        children = list(
            await session.scalars(select(AgentRun).where(AgentRun.root_run_id == done.id))
        )
    cross_checks = [c for c in children if c.stage == "dependency_review"]
    assert len(cross_checks) == 1
    assert len(cross_checks[0].input["approval_runs"]) == 4
    assert not any(c.stage in {"sample_review", "sample_bundle"} for c in children)
    project_data = (await client.get(base, headers=headers)).json()
    delivery = project_data["skill_session"]["delivery"]
    assert delivery["status"] == "available"
    assert 0 < delivery["elapsed_seconds"] <= 600
    assert (await client.get(base + "/outline", headers=headers)).json()["status"] == "confirmed"
    download = await client.get(base + "/image-deck/export", headers=headers)
    assert download.status_code == 200
    assert len(Presentation(BytesIO(download.content)).slides) == 20
    assert (await client.get(base + "/image-deck/export")).status_code == 401


async def test_presentation_registry_controls_limits_and_manual_samples(
    client, registered_image_skill
):
    headers = await _sign_up(client)
    for fields in [
        {"generation_method": registered_image_skill, "page_count": 21},
        {"generation_method": registered_image_skill, "skill_style": "other-style"},
        {"generation_method": "unregistered"},
    ]:
        rejected = await client.post(
            "/api/v1/projects", headers=headers, json={"title": "培训", **fields}
        )
        assert rejected.status_code == 422, rejected.text
    invalid = await client.post(
        "/api/v1/skill-sessions",
        headers=headers,
        json={"skill": "slide-content", "request_key": "internal-only"},
    )
    assert invalid.status_code == 422, invalid.text
    base = await project(client, headers, method=registered_image_skill)
    state = (await client.get(base + "/image-deck", headers=headers)).json()
    assert state["sample_required"]
    rejected = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={"action": "all", "request_key": "needs-sample", "revision": state["revision"]},
    )
    assert rejected.status_code == 409
    assert "请先生成并确认" in rejected.json()["detail"]


async def test_capacity_rejection_keeps_sources_and_never_enqueues_a_run(client, monkeypatch):
    from datetime import datetime

    monkeypatch.setattr(get_settings(), "skill_delivery_image_concurrency", 1)
    headers = await _sign_up(client)
    created = await client.post(
        "/api/v1/skill-sessions",
        headers=headers,
        json={
            "skill": "codex-ppt",
            "request_key": uuid.uuid4().hex,
            "auto_generate": True,
            "page_count": 20,
            "instruction": "项目目标是提高效率。",
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["skill_session"]["delivery"]["deadline"] is None
    base = "/api/v1/projects/" + created.json()["id"]
    assert (await client.post(base + "/outline/generate", headers=headers)).status_code == 409
    direct = await client.post(
        base + "/agent-runs",
        headers=headers,
        json={"skill": "outline-planning", "request_key": "bypass-capacity"},
    )
    assert direct.status_code == 409
    rejected = await client.post(base + "/skill-session/submit", headers=headers)
    assert rejected.status_code == 409
    assert "当前并发" in rejected.json()["detail"]
    preserved = (await client.get(base, headers=headers)).json()
    assert preserved["skill_session"]["phase"] == "receiving"
    assert len(preserved["sources"]) == 1
    async with async_session_factory() as session:
        assert (
            await session.scalar(
                select(AgentRun.id).where(AgentRun.project_id == uuid.UUID(created.json()["id"]))
            )
            is None
        )
    monkeypatch.setattr(get_settings(), "skill_delivery_image_concurrency", 10)
    response = await client.post(base + "/skill-session/submit", headers=headers)
    assert response.status_code == 200, response.text
    delivery = response.json()["skill_session"]["delivery"]
    assert (
        datetime.fromisoformat(delivery["deadline"])
        - datetime.fromisoformat(delivery["submitted_at"])
    ).total_seconds() == 600

    # The first deck claimed all ten slots. A concurrent submission must not
    # be evaluated as if those same slots were still idle.
    other = await client.post(
        "/api/v1/skill-sessions",
        headers=headers,
        json={
            "skill": "baoyu-slide-deck",
            "request_key": uuid.uuid4().hex,
            "page_count": 5,
            "auto_generate": True,
            "instruction": "根据材料生成项目目标。",
        },
    )
    assert other.status_code == 201, other.text
    other_base = f"/api/v1/projects/{other.json()['id']}"
    busy = await client.post(other_base + "/skill-session/submit", headers=headers)
    assert busy.status_code == 503, busy.text
    assert "容量正忙" in busy.json()["detail"]


async def test_unknown_image_leaves_independent_pages_running(client, monkeypatch):
    from app.modules.agents.runtime import execution_context

    headers, base, root_id = await start(client, monkeypatch, admitted=True)
    # Two image slots ensure some pages still need scheduling after the unknown result.
    monkeypatch.setattr(get_settings(), "skill_delivery_image_concurrency", 2)

    class OneUnknown(Images):
        def __init__(self):
            super().__init__()
            self.lost = False
            self.requests = 0

        async def generate(self, *args, **kwargs):
            self.requests += 1
            child = execution_context.get().durable_run
            if child.input["page_position"] == 1 and not self.lost:
                self.lost = True
                raise TimeoutError()
            return await super().generate(*args, **kwargs)

    images = OneUnknown()
    worker = {"skill_chat_model": FixedModel(), "skill_image_provider": images}
    run = await drain(root_id, worker)
    assert run.status == "waiting_user", (run.error, run.state)
    assert run.state["pending_image_decisions"] == 1
    assert not run.state.get("paused_at")
    assert images.requests == 5
    deck = (await client.get(base + "/image-deck", headers=headers)).json()
    assert sum(page["status"] == "ready" for page in deck["pages"]) == 4
    assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 409

    path = base + f"/agent-runs/{root_id}"
    children = (await client.get(path + "/children", headers=headers)).json()
    child = next(row for row in children if row["status"] == "waiting_user")
    decision = await client.post(
        path + "/decisions",
        headers=headers,
        json={
            "child_run_id": child["id"],
            "request_key": "confirm-only-one",
            "expected_hash": run.input_hash,
        },
    )
    assert decision.status_code == 200, decision.text
    done = await drain(root_id, worker)
    assert done.status == "completed", (done.error, done.state)
    assert done.deadline == run.deadline
    assert images.requests == 6


async def test_automatic_drafts_overlap_planning_review_without_sending_images_early(
    client, monkeypatch
):
    from langchain_core.runnables import RunnableLambda

    from app.modules.agents.runtime import execution_context

    _, _, root_id = await start(client, monkeypatch, admitted=True)
    release_review, draft_started = asyncio.Event(), asyncio.Event()

    class GatedReview(FixedModel):
        def with_structured_output(self, schema, **kwargs):
            original = super().with_structured_output(schema, **kwargs)

            async def invoke(inputs):
                stage = execution_context.get().durable_run.stage
                if stage == "content_plan_review":
                    await release_review.wait()
                elif stage == "content_batch":
                    draft_started.set()
                return await original.ainvoke(inputs)

            return RunnableLambda(invoke)

    images = Images()
    task = asyncio.create_task(
        continuous_drain(
            root_id, {"skill_chat_model": GatedReview(), "skill_image_provider": images}
        )
    )
    try:
        await asyncio.wait_for(draft_started.wait(), 10)
        assert not images.calls
        release_review.set()
        done = await asyncio.wait_for(task, 20)
        assert done.status == "completed", (done.error, done.state)
        assert len(images.calls) == 5
    finally:
        release_review.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_interactive_visual_repairs_use_previous_image_and_can_resume_one_page(
    client, monkeypatch
):
    import json
    from collections import defaultdict

    from langchain_core.messages import AIMessage
    from langchain_core.runnables import RunnableLambda
    from PIL import Image

    from app.modules.agents.runtime import execution_context

    headers, base, root_id = await start(client, monkeypatch)
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(root_id))
        root.input = {k: v for k, v in root.input.items() if k != "delivery_id"}
        root.state = {**root.state, "limits": {**root.state["limits"], "images": 12}}
        bad_pages = {p["id"] for p in root.input["pages"][:2]}
        await session.commit()

    class Reviews(FixedModel):
        def with_structured_output(self, schema, **kwargs):
            if schema.__name__ != "SlideVisualReview":
                return super().with_structured_output(schema, **kwargs)

            async def invoke(inputs):
                sid = execution_context.get().durable_run.input["page_id"]
                bad = sid in bad_pages
                return {
                    "raw": AIMessage(
                        content=json.dumps(
                            {
                                "acceptable": not bad,
                                "issues": ["箭头方向错误"] if bad else [],
                                "repair_instruction": "翻转右侧箭头，保留其他节点" if bad else "",
                            }
                        ),
                        usage_metadata={
                            "input_tokens": 100,
                            "output_tokens": 100,
                            "total_tokens": 200,
                        },
                    )
                }

            return RunnableLambda(invoke)

    class RepairImages(Images):
        def __init__(self):
            super().__init__()
            self.by_page = defaultdict(list)

        async def generate(self, prompt, references=None):
            sid = execution_context.get().durable_run.input["page_id"]
            previous = self.by_page[sid]
            if previous:
                assert references[0] == previous[-1]
                assert "翻转右侧箭头，保留其他节点" in prompt
                assert "Reference image 1 is the exact previous candidate" in prompt
            data = BytesIO()
            Image.new("RGB", (1280, 720), (len(previous) * 50, 0, 0)).save(data, format="PNG")
            previous.append(data.getvalue())
            self.calls.append((sid, prompt))
            return previous[-1]

    images = RepairImages()
    worker = {"skill_chat_model": Reviews(), "skill_image_provider": images}
    root = await drain(root_id, worker)
    assert root.status == "failed", (root.error, root.state)
    assert len(root.state["fixed_failures"]) == 2
    assert all(len(images.by_page[sid]) == 3 for sid in bad_pages)
    assert len(images.calls) == 9
    path = base + f"/agent-runs/{root_id}"
    recovery = (await client.get(path + "/recovery", headers=headers)).json()
    assert recovery["eligible"] and recovery["code"] == "visual_repair", recovery
    assert all(
        p["issues"][0]["message"] == "箭头方向错误" and p["repair_instruction"]
        for p in recovery["failure"]["page_details"]
    )
    ready = (await client.get(base + "/image-deck", headers=headers)).json()["pages"]
    ready_versions = {p["id"]: p["selected_version"] for p in ready if p["status"] == "ready"}
    first, second = sorted(bad_pages)
    bad_pages.remove(first)
    retry = await client.post(
        path + "/retry", headers=headers, json={"request_key": "repair-one", "page_id": first}
    )
    assert retry.status_code == 202, retry.text
    root = await drain(root_id, worker)
    assert root.status == "failed" and set(root.state["fixed_failures"]) == {second}
    assert len(images.by_page[first]) == 4 and len(images.by_page[second]) == 3
    assert len(images.calls) == 10
    bad_pages.remove(second)
    retry = await client.post(path + "/retry", headers=headers, json={"request_key": "repair-rest"})
    assert retry.status_code == 202, retry.text
    root = await drain(root_id, worker)
    assert root.status == "completed", (root.error, root.state)
    assert len(images.calls) == 11
    pages = (await client.get(base + "/image-deck", headers=headers)).json()["pages"]
    assert all(p["status"] == "ready" for p in pages)
    assert all(
        p["selected_version"] == ready_versions[p["id"]] for p in pages if p["id"] in ready_versions
    )
    assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 200
