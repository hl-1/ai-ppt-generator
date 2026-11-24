"""Batch repair uses persistence and local pixels without any model credentials."""

import asyncio
import copy
import hashlib
import uuid

import pytest

from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.infrastructure.storage.media import load_image, media_key_from_url, media_url, store_image
from app.modules.agents.adapters import build_tools
from app.modules.agents.models import AgentRun
from app.modules.agents.runtime import ExecutionContext, execution_context
from app.modules.agents.tasks import execute_agent_run
from app.modules.image_decks import local_repair, repair_jobs, repair_tools
from app.modules.image_decks.service import signature
from app.modules.projects.models import Project
from tests.test_image_decks import client as image_client  # noqa: F401
from tests.test_image_decks import deck, launch, project
from tests.test_local_citation_repair import citation_png, recognize_fixture
from tests.test_slide_ai_edit_api import _sign_up

client = image_client


async def seed(client, headers, *, method="codex-ppt", complex_page=False, review="completed"):
    base = await project(client, headers, method)
    async with async_session_factory() as session:
        row = await session.get(Project, uuid.UUID(base.split("/")[-1]))
        pages = []
        for index, outline in enumerate(row.outline.pages):
            data = citation_png(complex_background=complex_page and index == 1)
            key = store_image(user_id=row.user_id, project_id=row.id, data=data, extension=".png")
            version = {
                "id": uuid.uuid4().hex,
                "url": media_url(key),
                "sha256": hashlib.sha256(data).hexdigest(),
                "model": "old-image-model",
                "prompt": "Original slide" + (" Footer: [S1:3]" if index < 2 else ""),
                "visible_text": [outline["title"]] + (["[S1:3]"] if index < 2 else []),
                "speaker_notes": "Keep these notes",
                "width": 1280,
                "height": 720,
                "review": {"acceptable": True},
                "source_review": {"acceptable": True},
                "source_entries": [{"ref": "S1:3"}],
            }
            pages.append(
                {
                    "id": outline["id"],
                    "position": index + 1,
                    "title": outline["title"],
                    "url": version["url"],
                    "selected_version": version["id"],
                    "versions": [version],
                    "status": "ready",
                    "stage": "ready",
                    "prompt": version["prompt"],
                    "visible_text": version["visible_text"],
                    "speaker_notes": "Keep these notes",
                }
            )
        sample_version = pages[0]["selected_version"]
        state = {
            "pages": pages,
            "revision": 3,
            "signature": signature(row),
            "phase": "ready",
            "sample_id": pages[0]["id"] if method == "codex-ppt" else None,
            "sample_approved": method == "codex-ppt",
            "approved_sample_version": sample_version,
            "design_sample_version": sample_version,
            "workflow_review": {"status": review, "run_id": "original-workflow"},
        }
        row.image_deck = state
        await session.commit()
    return base, copy.deepcopy(state)


def local_only(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Local repair must never create or call a model")

    monkeypatch.setattr(get_settings(), "skill_image_api_key", "")
    monkeypatch.setattr(get_settings(), "skill_llm_api_key", "")
    monkeypatch.setattr(get_settings(), "multi_agent_enabled", True)
    monkeypatch.setattr("app.modules.image_decks.service.api_key", lambda: "")
    monkeypatch.setattr("app.modules.image_decks.service.skill_api_key", lambda: "")
    monkeypatch.setattr(repair_jobs, "available", lambda: True)
    monkeypatch.setattr(local_repair, "recognize", recognize_fixture)
    monkeypatch.setattr("app.modules.agents.tasks.create_skill_chat_model", forbidden)
    monkeypatch.setattr("app.modules.agents.tasks.create_chat_model", forbidden)
    monkeypatch.setattr("app.modules.image_decks.tasks.SlideImageProvider", forbidden)
    monkeypatch.setattr("app.infrastructure.llm.client.StructuredChatClient.complete", forbidden)


@pytest.mark.parametrize("method", ["codex-ppt", "baoyu-slide-deck"])
async def test_batch_repair_keeps_history_sample_approval_and_never_calls_models(
    client, monkeypatch, method
):
    headers = await _sign_up(client)
    base, original = await seed(client, headers, method=method)
    local_only(monkeypatch)
    unchanged_pages = (await deck(client, base, headers))["pages"][2:]
    run, body = await launch(client, base, headers, "repair")
    assert run["execution_mode"] == "single"
    repeated = await client.post(base + "/image-deck/generate", headers=headers, json=body)
    assert repeated.status_code == 202 and repeated.json()["id"] == run["id"]
    conflict = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={
            **body,
            "request_key": uuid.uuid4().hex,
        },
    )
    assert conflict.status_code == 409
    await execute_agent_run({}, run["id"])
    state = await deck(client, base, headers)
    assert state["repair_page_ids"] == []
    assert state["pages"][2:] == unchanged_pages
    assert state["workflow_review"] == original["workflow_review"]
    for before, after in zip(original["pages"][:2], state["pages"][:2], strict=True):
        assert after["status"] == "ready"
        assert after["speaker_notes"] == before["speaker_notes"]
        assert after["versions"][0] == before["versions"][0]
        assert len(after["versions"]) == 2
        version = after["versions"][-1]
        assert version["source_entries"] == before["versions"][0]["source_entries"]
        assert version["repair"]["outside_pixels_unchanged"] is True
        assert recognize_fixture(load_image(media_key_from_url(version["url"]))) == []
    if method == "codex-ppt":
        assert state["sample_approved"] is True
        assert state["approved_sample_version"] == state["pages"][0]["selected_version"]
        assert state["design_sample_version"] == state["approved_sample_version"]
    async with async_session_factory() as session:
        row = await session.get(AgentRun, uuid.UUID(run["id"]))
        assert row.status == "completed", row.error
        assert row.result == {"image_deck": True, "repaired": 2, "manual": []}
        assert row.state.get("usage", {}).get("model_calls", 0) == 0
    assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 200
    stale = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={
            **body,
            "request_key": uuid.uuid4().hex,
        },
    )
    assert stale.status_code == 409
    # A repeated delivery of the durable job cannot create another image version.
    await execute_agent_run({}, run["id"])
    assert (await deck(client, base, headers))["pages"] == state["pages"]


async def test_batch_partial_failure_retains_pixels_and_original_review_gate(client, monkeypatch):
    headers = await _sign_up(client)
    base, original = await seed(client, headers, complex_page=True, review="cancelled")
    local_only(monkeypatch)
    run, _ = await launch(client, base, headers, "repair")
    await execute_agent_run({}, run["id"])
    state = await deck(client, base, headers)
    assert len(state["pages"][0]["versions"]) == 2
    failed = state["pages"][1]
    assert failed["url"] == original["pages"][1]["url"]
    assert failed["versions"] == original["pages"][1]["versions"]
    assert "复杂背景" in failed["error"]
    assert state["workflow_review"] == original["workflow_review"]
    assert state["repair_page_ids"] == [failed["id"]]
    async with async_session_factory() as session:
        row = await session.get(AgentRun, uuid.UUID(run["id"]))
        assert row.result["repaired"] == 1 and len(row.result["manual"]) == 1
    assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 409


@pytest.mark.parametrize("gate", ["visual", "source", "workflow"])
async def test_local_cleanup_never_certifies_unreviewed_originals(client, monkeypatch, gate):
    headers = await _sign_up(client)
    base, original = await seed(
        client, headers, review="cancelled" if gate == "workflow" else "completed"
    )
    async with async_session_factory() as session:
        row = await session.get(Project, uuid.UUID(base.split("/")[-1]))
        state = copy.deepcopy(row.image_deck)
        if gate != "workflow":
            key = "review" if gate == "visual" else "source_review"
            state["pages"][0]["versions"][0][key]["acceptable"] = False
        row.image_deck = state
        await session.commit()
    local_only(monkeypatch)
    run, _ = await launch(client, base, headers, "repair")
    await execute_agent_run({}, run["id"])
    state = await deck(client, base, headers)
    assert state["repair_page_ids"] == []
    if gate != "workflow":
        assert state["pages"][0]["status"] == "awaiting_review"
        assert state["pages"][0]["stage"] == "awaiting_review"
        assert state["pages"][0]["error"] is None
        assert state["pages"][0]["versions"][-1][key]["acceptable"] is False
        # Previously saved cleanup successes are corrected in the API projection too.
        async with async_session_factory() as session:
            row = await session.get(Project, uuid.UUID(base.split("/")[-1]))
            legacy = copy.deepcopy(row.image_deck)
            legacy["pages"][0].update(
                status="failed",
                stage="failed",
                error="编号已清除，原页面仍需完成图片或来源审核",
            )
            row.image_deck = legacy
            await session.commit()
        restored = await deck(client, base, headers)
        assert restored["pages"][0]["status"] == "awaiting_review"
        assert restored["pages"][0]["error"] is None
    assert state["workflow_review"] == original["workflow_review"]
    assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 409


async def test_cancellation_during_ocr_cannot_publish_or_change_sample_pointer(client, monkeypatch):
    headers = await _sign_up(client)
    base, original = await seed(client, headers)
    local_only(monkeypatch)
    entered, release = asyncio.Event(), asyncio.Event()

    async def controlled(func, *args, **kwargs):
        if func is not repair_tools.repair_image:
            return func(*args, **kwargs)
        entered.set()
        await release.wait()
        return func(*args, **kwargs)

    monkeypatch.setattr(repair_tools.asyncio, "to_thread", controlled)
    run, _ = await launch(client, base, headers, "repair")
    task = asyncio.create_task(execute_agent_run({}, run["id"]))
    await asyncio.wait_for(entered.wait(), 5)
    response = await client.post(base + f"/agent-runs/{run['id']}/cancel", headers=headers)
    assert response.status_code == 200
    release.set()
    await task
    async with async_session_factory() as session:
        row = await session.get(Project, uuid.UUID(base.split("/")[-1]))
        assert row.image_deck["approved_sample_version"] == original["approved_sample_version"]
        for before, after in zip(original["pages"], row.image_deck["pages"], strict=True):
            assert after["versions"] == before["versions"]
            assert after["url"] == before["url"]
        job = await session.get(AgentRun, uuid.UUID(run["id"]))
        assert job.status == "cancelled"


async def test_recovery_skips_already_checkpointed_local_results(client, monkeypatch):
    headers = await _sign_up(client)
    base, _ = await seed(client, headers, complex_page=True)
    local_only(monkeypatch)
    run, _ = await launch(client, base, headers, "repair")
    async with async_session_factory() as session:
        job = await session.get(AgentRun, uuid.UUID(run["id"]))
    calls = 0
    actual = repair_tools.repair_image

    def count(data):
        nonlocal calls
        calls += 1
        return actual(data)

    monkeypatch.setattr(repair_tools, "repair_image", count)
    token = execution_context.set(ExecutionContext(skill=None))
    try:
        first = await repair_jobs.execute_batch_repair(job)
        second = await repair_jobs.execute_batch_repair(job)
    finally:
        execution_context.reset(token)
    assert calls == 2
    assert first == second
    assert first["repaired"] == 1 and len(first["manual"]) == 1
    state = await deck(client, base, headers)
    assert len(state["pages"][0]["versions"]) == 2


async def test_repair_tool_has_only_frozen_page_authority_and_is_reusable(client, monkeypatch):
    headers = await _sign_up(client)
    base, original = await seed(client, headers)
    local_only(monkeypatch)
    body = {
        "skill": "codex-ppt",
        "image_action": "repair",
        "execution_mode": "multi",
        "request_key": uuid.uuid4().hex,
        "revision": original["revision"],
    }
    response = await client.post(base + "/agent-runs", headers=headers, json=body)
    assert response.status_code == 202, response.text
    run = response.json()
    repeated = await client.post(base + "/agent-runs", headers=headers, json=body)
    assert repeated.status_code == 202 and repeated.json()["id"] == run["id"]
    async with async_session_factory() as session:
        job = await session.get(AgentRun, uuid.UUID(run["id"]))
    tools = build_tools(job, {})
    assert [tool.name for tool in tools] == ["repair_internal_citations"]
    assert "repair_internal_citations" in job.skill["tools"]
    token = execution_context.set(ExecutionContext(skill=None))
    try:
        denied = await tools[0].ainvoke({"page_id": original["pages"][2]["id"]})
        assert not denied["ok"] and "授权" in denied["message"]
        result = await tools[0].ainvoke({"page_id": original["pages"][0]["id"]})
        assert result["ok"] and result["regions"]
        again = await tools[0].ainvoke({"page_id": original["pages"][0]["id"]})
        assert again["ok"] and again["cached"]
    finally:
        execution_context.reset(token)
    state = await deck(client, base, headers)
    assert len(state["pages"][0]["versions"]) == 2
    assert state["pages"][2]["versions"] == original["pages"][2]["versions"]
