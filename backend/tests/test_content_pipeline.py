"""Versioned content preparation and streaming; providers never leave the process."""

import asyncio
import copy
import json
import uuid
from io import BytesIO

import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from pptx import Presentation
from sqlalchemy import select

from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.modules.agents.models import AgentRun
from app.modules.agents.multi_tasks import execute_multi_agent_run
from app.modules.agents.tasks import execute_agent_run
from app.modules.image_decks import content_center
from app.modules.projects.models import Project
from tests.test_image_decks import Images, project
from tests.test_multi_agents import Model, drain
from tests.test_slide_ai_edit_api import _sign_up

pytest_plugins = ["tests.test_multi_agents"]


@pytest.fixture(autouse=True)
async def close_unfinished_fixture_runs():
    yield
    # Some assertions intentionally stop before dispatch. They must not leak work
    # into later tests which exercise a real ARQ worker on the same isolated DB.
    from app.modules.agents.orchestrator import ACTIVE, cancel_tree, finish_root

    async with async_session_factory() as session:
        roots = (
            await session.scalars(
                select(AgentRun).where(
                    AgentRun.root_run_id.is_(None),
                    AgentRun.input["image_pipeline_version"].as_integer() == 5,
                    AgentRun.status.in_(ACTIVE),
                )
            )
        ).all()
        for root in roots:
            project = await session.get(Project, root.project_id)
            await cancel_tree(session, root)
            await finish_root(session, project, root, "cancelled")
        await session.commit()


class ContentModel(Model):
    def __init__(self, *, gap=False, persistent=False, slow=False):
        super().__init__()
        self.gap, self.persistent, self.slow = gap, persistent, slow
        self.release = asyncio.Event()

    def with_structured_output(self, schema, **kwargs):
        if schema.__name__ not in {
            "ContentBaseline",
            "PreparedContentBatch",
            "SelectedContentBatch",
        }:
            return super().with_structured_output(schema, **kwargs)

        async def invoke(inputs):
            messages = inputs.to_messages() if hasattr(inputs, "to_messages") else inputs
            payload = json.loads(messages[-1].content)
            self.calls.append((schema.__name__, messages))
            if schema.__name__ == "ContentBaseline":
                value = {
                    "core_message": "说明项目目标与依据",
                    "visual_system": "统一米白背景，工程蓝强调，深灰正文，中文黑体标题，"
                    "留白充分，线条一致，正文层级清晰。",
                    "speaking_style": "面向项目团队解释依据",
                    "terminology": [],
                    "facts": [],
                }
            else:
                if self.slow and any("第 4 页" in p["title"] for p in payload["pages"]):
                    await self.release.wait()
                value = {
                    "pages": [
                        {
                            "page_id": p["id"],
                            "visible_text": [p["title"], "提高效率"],
                            "speaker_notes": "解释已有材料中的项目目标。",
                            "composition": "标题位于上部，中央展示项目要点，保留充分留白。",
                            "gaps": ["本页断言缺少依据"]
                            if self.gap
                            and (self.gap != "first" or "第 1 页" in p["title"])
                            and (self.persistent or not payload["feedback"])
                            else [],
                            "evidence": [],
                            "warnings": [],
                        }
                        for p in payload["pages"]
                    ]
                }
            schema.model_validate(value)
            return {
                "raw": AIMessage(
                    content=json.dumps(value, ensure_ascii=False),
                    usage_metadata={"input_tokens": 100, "output_tokens": 100, "total_tokens": 200},
                )
            }

        return RunnableLambda(invoke)


async def context_for(base):
    async with async_session_factory() as session:
        row = await session.get(Project, uuid.UUID(base.rsplit("/", 1)[1]))
        return row.id, content_center.project_context(row)


async def noop():
    pass


async def start(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "image_content_pipeline_enabled", True)
    monkeypatch.setattr(get_settings(), "firecrawl_api_key", "")
    headers = await _sign_up(client)
    base = await project(client, headers, "baoyu-slide-deck")
    async with async_session_factory() as session:
        row = await session.get(Project, uuid.UUID(base.rsplit("/", 1)[1]))
        row.outline.pages = [
            {**p, "key_points": ["提高效率", "解释依据"]} for p in row.outline.pages
        ]
        await session.commit()
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={"request_key": uuid.uuid4().hex, "revision": 0},
    )
    assert response.status_code == 202, response.text
    return headers, base, response.json()


async def test_prepared_shards_stream_without_page_design_calls_and_export(client, monkeypatch):
    headers, base, run = await start(client, monkeypatch)
    model, images = ContentModel(), Images()
    done = await drain(run["id"], {"skill_chat_model": model, "skill_image_provider": images})
    assert done.status == "completed", (done.error, done.state)
    assert done.input["image_pipeline_version"] == 5
    names = [name for name, _ in model.calls]
    assert names.count("PreparedContentBatch") == 2
    assert names.count("ReviewReport") == 3  # One global plan + two independent shard audits.
    assert not {"ImageContentDraft", "VisualPagePlan", "DeckVisualSystem"} & set(names)
    assert len(images.calls) == 5
    deck = (await client.get(base + "/image-deck", headers=headers)).json()
    assert deck["delivery"]["pages"] == 5
    exported = await client.get(base + "/image-deck/export", headers=headers)
    assert exported.status_code == 200, exported.text
    ppt = Presentation(BytesIO(exported.content))
    assert len(ppt.slides) == 5
    assert all(s.notes_slide.notes_text_frame.text for s in ppt.slides)


async def test_reprepare_reuses_approved_results_and_ignores_unrelated_sources(client, monkeypatch):
    headers, base, run = await start(client, monkeypatch)
    model = ContentModel()
    worker = {"skill_chat_model": model, "skill_image_provider": Images()}
    assert (await drain(run["id"], worker)).status == "completed"
    async with async_session_factory() as session:
        row = await session.get(Project, uuid.UUID(base.rsplit("/", 1)[1]))
        context = content_center.project_context(row)
    model.calls.clear()
    shared = await content_center.baseline(row.id, context, content_center.chat(model))
    group = content_center.review_groups(context)[0]
    value = await content_center.prepare_group(
        row.id, context, group, shared, content_center.chat(model)
    )
    assert value["acceptable"] and not model.calls
    before = content_center.page_input(context, context["pages"][0])
    context["sources"].append({"ref": "S9:9", "text": "无关材料"})
    assert content_center.page_input(context, context["pages"][0]) == before
    context["sources"][0]["text"] += "真实变更"
    assert content_center.page_input(context, context["pages"][0]) != before


@pytest.mark.parametrize("persistent", [False, True])
async def test_content_repairs_precede_images_and_stop_unresolved_shards(
    client, monkeypatch, persistent
):
    _, _, run = await start(client, monkeypatch)
    model, images = ContentModel(gap=True, persistent=persistent), Images()
    done = await drain(run["id"], {"skill_chat_model": model, "skill_image_provider": images})
    assert done.status == ("failed" if persistent else "completed"), done.error
    assert len(images.calls) == (0 if persistent else 5)


async def test_slow_shard_does_not_block_images_from_approved_shard(client, monkeypatch):
    _, _, run = await start(client, monkeypatch)
    model, images = ContentModel(slow=True), Images()
    worker = {"skill_chat_model": model, "skill_image_provider": images}
    running = {}
    streamed = False

    async def drive():
        nonlocal streamed
        for _ in range(300):
            async with async_session_factory() as session:
                rows = (
                    await session.scalars(
                        select(AgentRun).where(
                            (AgentRun.id == uuid.UUID(run["id"]))
                            | (AgentRun.root_run_id == uuid.UUID(run["id"])),
                            AgentRun.status == "queued",
                        )
                    )
                ).all()
                root = await session.get(AgentRun, uuid.UUID(run["id"]))
            for row in rows:
                if row.id not in running:
                    running[row.id] = asyncio.create_task(
                        execute_multi_agent_run(worker, str(row.id))
                    )
            if images.calls and not model.release.is_set():
                streamed = True
                model.release.set()
            if root.status in {"completed", "failed"}:
                return root
            if running:
                done, _ = await asyncio.wait(
                    running.values(), timeout=0.1, return_when=asyncio.FIRST_COMPLETED
                )
                for key in [key for key, task in running.items() if task in done]:
                    await running.pop(key)
        raise AssertionError("streaming pipeline did not finish")

    try:
        result = await asyncio.wait_for(drive(), timeout=30)
        assert result.status == "completed", result.error
        assert streamed, "the first image waited for the slow content shard"
    finally:
        model.release.set()
        await asyncio.gather(*running.values(), return_exceptions=True)


def test_strong_page_dependencies_stay_in_one_review_shard():
    context = {"pages": [{"id": str(i), "review_with": [5] if i == 1 else []} for i in range(1, 7)]}
    groups = content_center.review_groups(context)
    assert any({"1", "5"} <= set(group) for group in groups)
    assert sorted(sid for group in groups for sid in group) == [str(i) for i in range(1, 7)]


async def test_outline_prepares_final_copy_and_generation_reuses_it(client, monkeypatch):
    from app.engine.content.outline import OutlineDraft, OutlinePageDraft
    from app.modules.outlines.inputs import project_input_signature
    from app.modules.outlines.tasks import generate_outline

    monkeypatch.setattr(get_settings(), "image_content_pipeline_enabled", True)
    headers = await _sign_up(client)
    base = await project(client, headers, "baoyu-slide-deck")
    identity = uuid.UUID(base.rsplit("/", 1)[1])
    async with async_session_factory() as session:
        row = await session.get(Project, identity)
        seed_pages = copy.deepcopy(row.outline.pages)
        for page in seed_pages:
            page["key_points"] = ["提高效率", "解释依据"]
        row.outline.status, row.outline.job_id = "generating", "v5-outline-fixture"
        await session.commit()

    class OutlineGenerator:
        async def generate(self, payload):
            return OutlineDraft(pages=[OutlinePageDraft.model_validate(p) for p in seed_pages])

    model = ContentModel()
    await generate_outline(
        {"skill_outline_generator": OutlineGenerator(), "skill_chat_model": model},
        str(identity),
        "v5-outline-fixture",
    )
    outline = (await client.get(base + "/outline", headers=headers)).json()
    assert outline["status"] == "draft", outline
    assert outline["content_preparation"]["prepared_pages"] == 5
    assert len(outline["content_preparation"]["pages"]) == 5
    # Use the normal confirm endpoint: revision changes must preserve cache identity.
    async with async_session_factory() as session:
        row = await session.get(Project, identity)
        row.outline.input_signature = project_input_signature(row)
        await session.commit()
    assert (
        await client.post(
            base + "/outline/confirm", headers=headers, json={"revision": outline["revision"]}
        )
    ).status_code == 200
    model.calls.clear()
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={"request_key": uuid.uuid4().hex, "revision": 0},
    )
    assert response.status_code == 202, response.text
    images = Images()
    result = await drain(
        response.json()["id"], {"skill_chat_model": model, "skill_image_provider": images}
    )
    assert result.status == "completed", result.error
    assert {name for name, _ in model.calls} == {"SlideVisualReview"}
    assert len(images.calls) == 5


@pytest.mark.parametrize("capped", [False, True])
async def test_agent_outline_budgets_all_pages_and_reports_exhaustion(client, monkeypatch, capped):
    from app.engine.content.outline import OutlineDraft, OutlinePageDraft
    from app.modules.agents.runtime import execution_context

    settings = get_settings()
    monkeypatch.setattr(settings, "image_content_pipeline_enabled", True)
    if capped:
        monkeypatch.setattr(settings, "agent_budget_max_tokens", 70_000)
    headers = await _sign_up(client)
    base = await project(client, headers, "baoyu-slide-deck")
    identity = uuid.UUID(base.rsplit("/", 1)[1])
    async with async_session_factory() as session:
        row = await session.get(Project, identity)
        template = row.outline.pages[0]
        seed_pages = [
            {
                **template,
                "title": f"验证第 {i} 页",
                "key_points": ["提高效率", "解释依据"],
            }
            for i in range(1, 17)
        ]
        row.page_count = 16
        row.outline.status = "failed"
        row.outline.pages = [
            {**page, "key_points": ["提高效率", "解释依据"]} for page in row.outline.pages
        ]
        await session.commit()

    usage = {"input_tokens": 34_000, "output_tokens": 1_000, "total_tokens": 35_000}

    class OutlineGenerator:
        async def generate(self, payload):
            current = execution_context.get()
            assert current.timeout_seconds == settings.skill_deck_timeout_seconds
            await current.before_model(40_000)
            await current.after_model(AIMessage(content="大纲", usage_metadata=usage), 40_000)
            return OutlineDraft(pages=[OutlinePageDraft.model_validate(p) for p in seed_pages])

    class MeteredContentModel(ContentModel):
        def with_structured_output(self, schema, **kwargs):
            chain = super().with_structured_output(schema, **kwargs)

            async def invoke(inputs):
                value = await chain.ainvoke(inputs)
                value["raw"].usage_metadata = usage.copy()
                return value

            return RunnableLambda(invoke)

    response = await client.post(base + "/outline/generate", headers=headers)
    assert response.status_code == 202, response.text
    async with async_session_factory() as session:
        run = await session.scalar(select(AgentRun).where(AgentRun.project_id == identity))
    model = MeteredContentModel()
    await execute_agent_run(
        {"skill_outline_generator": OutlineGenerator(), "skill_chat_model": model}, str(run.id)
    )
    async with async_session_factory() as session:
        done = await session.get(AgentRun, run.id)
    outline = (await client.get(base + "/outline", headers=headers)).json()
    assert done.state["usage"]["tokens"] > 64_000
    if capped:
        assert done.status == "budget_exhausted", done.error
        assert outline["status"] == "failed"
        execution = outline["execution"]
        assert execution["failure"]["code"] == "budget_exhausted"
        assert execution["failure"]["stage"] == "validate"
        assert not execution["failure"]["retryable"]
        assert execution["retry_at"] is None and execution["finished_at"]
        assert all(step["status"] != "retrying" for step in execution["stages"])
        assert not any(name == "PreparedContentBatch" for name, _ in model.calls)
    else:
        assert done.status == "completed", done.error
        assert outline["status"] == "draft", outline
        assert len(outline["pages"]) == 16
        assert outline["content_preparation"]["prepared_pages"] == 16
        assert len(outline["content_preparation"]["pages"]) == 16


async def test_edited_page_reuses_unchanged_drafts_and_background_prepares(client, monkeypatch):
    from app.modules.image_decks.preparation_jobs import prepare_outline_content

    headers, base, run = await start(client, monkeypatch)
    model = ContentModel()
    assert (
        await drain(run["id"], {"skill_chat_model": model, "skill_image_provider": Images()})
    ).status == "completed"
    identity, context = await context_for(base)
    model.calls.clear()
    response = await client.post(base + "/outline/unconfirm", headers=headers, json={"revision": 2})
    assert response.status_code == 200, response.text
    outline = response.json()
    pages = outline["pages"]
    for p in pages:
        p["key_points"] = ["提高效率", "解释依据"]
    # Establish canonical pages before measuring a one-page edit.
    patched = await client.patch(
        base + "/outline", headers=headers, json={"revision": outline["revision"], "pages": pages}
    )
    assert patched.status_code == 200, patched.text
    await prepare_outline_content(
        {"skill_chat_model": model}, str(identity), patched.json()["revision"]
    )
    outline = (await client.get(base + "/outline", headers=headers)).json()
    model.calls.clear()
    pages = outline["pages"]
    pages[0]["title"] = "更新后的第一页"
    patched = await client.patch(
        base + "/outline", headers=headers, json={"revision": outline["revision"], "pages": pages}
    )
    assert patched.status_code == 200, patched.text
    await prepare_outline_content(
        {"skill_chat_model": model}, str(identity), patched.json()["revision"]
    )
    updated = (await client.get(base + "/outline", headers=headers)).json()
    assert updated["content_preparation"]["status"] == "ready", updated
    drafts = [
        json.loads(messages[-1].content)
        for name, messages in model.calls
        if name == "PreparedContentBatch"
    ]
    assert len(drafts) == 1 and [p["id"] for p in drafts[0]["pages"]] == [pages[0]["id"]]


async def test_concurrent_preparation_singleflights_model_calls(client, monkeypatch):
    _, base, _ = await start(client, monkeypatch)
    identity, context = await context_for(base)
    model = ContentModel()
    first, second = await asyncio.gather(
        *[
            content_center.prepare_outline(identity, context, content_center.chat(model), noop)
            for _ in range(2)
        ]
    )
    assert first == second and first["prepared_pages"] == 5
    names = [name for name, _ in model.calls]
    assert names.count("ContentBaseline") == 1
    assert names.count("PreparedContentBatch") == 2
    assert names.count("ReviewReport") == 3


async def test_single_executor_uses_same_content_gate_and_exports(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "multi_agent_enabled", False)
    headers, base, run = await start(client, monkeypatch)
    assert run["execution_mode"] == "single"
    model, images = ContentModel(), Images()
    await execute_agent_run({"skill_chat_model": model, "skill_image_provider": images}, run["id"])
    async with async_session_factory() as session:
        done = await session.get(AgentRun, uuid.UUID(run["id"]))
    assert done.status == "completed", done.error
    assert len(images.calls) == 5
    exported = await client.get(base + "/image-deck/export", headers=headers)
    assert exported.status_code == 200, exported.text
    assert len(Presentation(BytesIO(exported.content)).slides) == 5


@pytest.mark.parametrize("field", ["visible_text", "speaker_notes", "composition", "approval_hash"])
async def test_altered_plan_never_reaches_paid_image_provider(client, monkeypatch, field):
    from app.modules.agents import multi_tasks

    _, _, run = await start(client, monkeypatch)
    original = multi_tasks._perform

    async def tampered(child, root, refs, worker):
        kind, value = await original(child, root, refs, worker)
        if kind == "visual_plan":
            value[field] = ["未经审核的文字"] if field == "visible_text" else "未经审核的修改"
        return kind, value

    monkeypatch.setattr(multi_tasks, "_perform", tampered)
    images = Images()
    done = await drain(
        run["id"], {"skill_chat_model": ContentModel(), "skill_image_provider": images}
    )
    assert done.status == "failed", done.error
    assert images.calls == []


async def test_bad_shard_only_blocks_related_pages_and_activates_research(client, monkeypatch):
    _, _, run = await start(client, monkeypatch)
    images = Images()
    done = await drain(
        run["id"],
        {
            "skill_chat_model": ContentModel(gap="first", persistent=True),
            "skill_image_provider": images,
        },
    )
    assert done.status == "failed", done.error
    assert len(images.calls) == 2
    async with async_session_factory() as session:
        children = (
            await session.scalars(select(AgentRun).where(AgentRun.root_run_id == done.id))
        ).all()
    research = [r for r in children if r.stage == "content_research"]
    assert len(research) == 1 and research[0].status == "completed"
    assert research[0].agent_role == "researcher" and research[0].skill_name == "material-research"


@pytest.mark.parametrize("multi", [True, False])
async def test_delivery_retry_reuses_images_and_audits(client, monkeypatch, multi):
    from app.modules.image_decks import delivery

    monkeypatch.setattr(get_settings(), "multi_agent_enabled", multi)
    headers, base, run = await start(client, monkeypatch)
    original = delivery.prepare_delivery

    def fail_delivery(*args):
        raise ValueError("模拟PPTX装配失败")

    monkeypatch.setattr(delivery, "prepare_delivery", fail_delivery)
    model, images = ContentModel(), Images()

    async def execute(identity):
        worker = {"skill_chat_model": model, "skill_image_provider": images}
        if multi:
            return await drain(identity, worker)
        await execute_agent_run(worker, identity)
        async with async_session_factory() as session:
            return await session.get(AgentRun, uuid.UUID(identity))

    done = await execute(run["id"])
    assert done.status == "failed" and len(images.calls) == 5
    deck = (await client.get(base + "/image-deck", headers=headers)).json()
    assert all(p["url"] for p in deck["pages"])
    assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 409
    monkeypatch.setattr(delivery, "prepare_delivery", original)
    retry = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={
            "request_key": uuid.uuid4().hex,
            "revision": deck["revision"],
        },
    )
    assert retry.status_code == 202, retry.text
    model.calls.clear()
    images.calls.clear()
    done = await execute(retry.json()["id"])
    assert done.status == "completed", done.error
    assert not images.calls and not any(name == "PreparedContentBatch" for name, _ in model.calls)
    assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 200


async def test_frozen_research_permissions_cannot_expand(client, monkeypatch):
    _, base, _ = await start(client, monkeypatch)
    identity, context = await context_for(base)
    context["role_specs"]["researcher"]["allowed_tools"] = []
    with pytest.raises(ValueError, match="未授权"):
        await content_center.research_sources(
            identity, context, [context["pages"][0]["id"]], [{"message": "缺少证据"}]
        )


async def test_reorder_preserves_declared_page_dependencies(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "image_content_pipeline_enabled", True)
    headers = await _sign_up(client)
    base = await project(client, headers, "baoyu-slide-deck")
    async with async_session_factory() as session:
        row = await session.get(Project, uuid.UUID(base.rsplit("/", 1)[1]))
        pages = [{**p, "key_points": ["提高效率", "解释依据"]} for p in row.outline.pages]
        pages[0]["review_with"] = [5]
        row.outline.pages, row.outline.status = pages, "draft"
        await session.commit()
    response = await client.patch(
        base + "/outline", headers=headers, json={"revision": 2, "pages": pages[::-1]}
    )
    assert response.status_code == 200, response.text
    assert response.json()["pages"][-1]["review_with"] == [1]
    pages = response.json()["pages"]
    pages[0]["review_with"] = [99]
    refused = await client.patch(
        base + "/outline",
        headers=headers,
        json={"revision": response.json()["revision"], "pages": pages},
    )
    assert refused.status_code == 422, refused.text


async def test_background_rejects_superseded_inputs_and_recovers_lost_enqueue(client, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from app.modules.image_decks.preparation_jobs import (
        prepare_outline_content,
        reconcile_content_preparation,
    )

    _, base, _ = await start(client, monkeypatch)
    identity, _ = await context_for(base)
    async with async_session_factory() as session:
        row = await session.get(Project, identity)
        row.outline.content_preparation = {"status": "stale"}
        row.outline.updated_at = datetime.now(UTC) - timedelta(minutes=1)
        revision = row.outline.revision
        await session.commit()

    class Queue:
        calls = []

        async def enqueue_job(self, *args, **kwargs):
            self.calls.append((args, kwargs))

    queue = Queue()
    await reconcile_content_preparation({"redis": queue})
    assert any(
        args == ("prepare_outline_content", str(identity), revision) for args, _ in queue.calls
    )
    original = content_center.prepare_outline

    async def changed(project_id, context, chat, checkpoint):
        async with async_session_factory() as session:
            row = await session.get(Project, project_id)
            row.outline.pages = [{**p, "title": "新的大纲"} for p in row.outline.pages]
            row.outline.content_preparation = {"status": "preparing"}
            row.outline.revision += 1
            await session.commit()
        return await original(project_id, context, chat, checkpoint)

    monkeypatch.setattr(content_center, "prepare_outline", changed)
    model = ContentModel()
    await prepare_outline_content({"skill_chat_model": model}, str(identity), revision)
    assert not model.calls
    async with async_session_factory() as session:
        row = await session.get(Project, identity)
    assert row.outline.content_preparation["status"] == "preparing"


async def test_saved_text_override_is_independently_reviewed_before_reuse(client, monkeypatch):
    _, base, run = await start(client, monkeypatch)
    model = ContentModel()
    assert (
        await drain(run["id"], {"skill_chat_model": model, "skill_image_provider": Images()})
    ).status == "completed"
    identity, context = await context_for(base)
    shared = await content_center.baseline(identity, context, content_center.chat(model))
    ids = content_center.review_groups(context)[0]
    approved = await content_center.prepare_group(
        identity, context, ids, shared, content_center.chat(model)
    )
    previous = copy.deepcopy(approved["pages"])
    previous[ids[0]]["visible_text"] = ["用户已修改过的文案"]
    model.calls.clear()
    refreshed = await content_center.prepare_group(
        identity, context, ids, shared, content_center.chat(model), previous_pages=previous
    )
    assert refreshed["key"] != approved["key"]
    assert refreshed["pages"][ids[0]]["visible_text"] == ["用户已修改过的文案"]
    assert [name for name, _ in model.calls] == ["ReviewReport"]


async def test_research_skill_selects_project_evidence_and_preserves_quotes(client, monkeypatch):
    _, base, _ = await start(client, monkeypatch)
    identity, context = await context_for(base)
    context["sources"].append({"ref": "S2:1", "text": "效率提升来自重复文案复用与并行审核。"})
    ids = [context["pages"][0]["id"]]
    report = await content_center.research_sources(
        identity, context, ids, [{"message": "缺少效率提升的依据"}]
    )
    assert report["entries"] == [context["sources"][-1]]
    assert (
        report["skill_hash"]
        == context["role_specs"]["researcher"]["skills"]["material-research"]["content_hash"]
    )
    from app.engine.content.outline import EvidenceItem

    content_center.validate_evidence(
        [EvidenceItem(source_ref="S2:1", quote="重复文案复用")], report["entries"]
    )
    with pytest.raises(Exception, match="真实存在"):
        content_center.validate_evidence(
            [EvidenceItem(source_ref="S2:1", quote="效率提高50%")], report["entries"]
        )
