"""The project's design Agent edits candidates; publishing is a separate versioned action."""

import asyncio
import copy
import uuid
from io import BytesIO
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage
from PIL import Image, ImageChops
from pydantic import ValidationError

from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.infrastructure.storage.media import load_image, media_key_from_url
from app.modules.agents.models import AgentRun
from app.modules.agents.runtime import ExecutionContext, execution_context
from app.modules.agents.tasks import execute_agent_run
from app.modules.image_decks import edit_apply, edit_tools
from app.modules.image_decks.local_repair import edit_regions
from app.modules.image_decks.schemas import ImageSelection
from app.modules.projects.models import Project
from tests.test_agents import Model
from tests.test_image_deck_local_repair import seed
from tests.test_image_decks import client as image_client  # noqa: F401
from tests.test_image_decks import deck, launch
from tests.test_local_citation_repair import BOX, citation_line, citation_png, recognize_fixture
from tests.test_slide_ai_edit_api import _sign_up

client = image_client


def call(name, args, key):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": key}])


def model(*, selection=False, replacement=None):
    key = "selection" if selection else "text-0-0-0-6"
    responses = [] if selection else [call("inspect_slide_text", {"query": "[S1:3]"}, "inspect")]
    responses.append(
        call(
            "edit_slide_regions",
            {
                "edits": [
                    {
                        "region_ids": [key],
                        "action": "erase" if replacement is None else "replace",
                        **({} if replacement is None else {"replacement_text": replacement}),
                    }
                ]
            },
            "change",
        )
    )
    return Model([*responses, AIMessage(content="预览已准备好")])


def local_edit_only(monkeypatch):
    monkeypatch.setattr(get_settings(), "skill_image_api_key", "")
    monkeypatch.setattr(get_settings(), "multi_agent_enabled", True)
    monkeypatch.setattr(edit_tools, "recognize_slide", recognize_fixture)
    monkeypatch.setattr(edit_apply, "recognize_slide", recognize_fixture)

    def forbidden(*args, **kwargs):
        raise AssertionError("Local chat edits must never call an image provider")

    monkeypatch.setattr("app.modules.image_decks.tasks.SlideImageProvider", forbidden)


async def apply(client, base, headers, run, *, revision=None):
    state = await deck(client, base, headers)
    return await client.post(
        base + f"/image-deck/pages/{run['input']['slide_id']}/apply-edit",
        headers=headers,
        json={"revision": state["revision"] if revision is None else revision, "run_id": run["id"]},
    )


@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
def test_chinese_replacement_preserves_every_pixel_outside_selection(mode):
    source = Image.open(BytesIO(citation_png())).convert(mode)
    stream = BytesIO()
    source.save(stream, format="PNG")
    result = edit_regions(stream.getvalue(), [BOX], replacement_text="新文字")
    after = Image.open(BytesIO(result))
    diff = ImageChops.difference(source, after)
    assert any(high for _, high in diff.getextrema())
    diff.paste(0, BOX)
    assert not any(high for _, high in diff.getextrema())
    assert after.crop(BOX).convert("L").getextrema()[0] < 150
    with pytest.raises(ValueError, match="放不进"):
        edit_regions(stream.getvalue(), [BOX], replacement_text="A" * 500)


def test_selection_rejects_out_of_bounds_and_large_regions():
    for value in [dict(x=0.9, y=0.9, width=0.2, height=0.1), dict(x=0, y=0, width=1, height=1)]:
        with pytest.raises(ValidationError):
            ImageSelection(**value)
    assert edit_tools.selection_box(dict(x=0.1, y=0.2, width=0.2, height=0.1), (1000, 500)) == (
        100,
        100,
        301,
        151,
    )


async def test_lookup_cannot_split_shared_word_or_escape_user_selection(monkeypatch):
    data = citation_png()
    monkeypatch.setattr(edit_tools, "load_image", lambda _: data)
    line = citation_line(
        text="Title[S1:3]", characters=[{"text": "Title[S1:3]", "box": [0.1, 0.9, 0.2, 0.95]}]
    )
    monkeypatch.setattr(edit_tools, "recognize_slide", lambda _: [line])
    run = SimpleNamespace(
        input={"image_action": "edit", "original": {"url": "", "width": 1280, "height": 720}}
    )
    token = execution_context.set(ExecutionContext(skill=None))
    try:
        inspect, erase, _ = edit_tools.build_image_edit_tools(run)
        result = await inspect.ainvoke({"query": "[S1:3]"})
        assert result["matches"] == []
        assert not (await erase.ainvoke({"region_ids": ["made-up-coordinate"]}))["ok"]
        run.input["selection"] = dict(x=0, y=0, width=0.2, height=0.1)
        inspect, _, _ = edit_tools.build_image_edit_tools(run)
        assert (await inspect.ainvoke({"query": ""}))["matches"] == []
    finally:
        execution_context.reset(token)


@pytest.mark.parametrize("selection", [False, True])
async def test_design_agent_preview_then_versioned_idempotent_save(client, monkeypatch, selection):
    headers = await _sign_up(client)
    base, original = await seed(client, headers)
    local_edit_only(monkeypatch)
    region = dict(x=58 / 1280, y=648 / 720, width=94 / 1280, height=34 / 720)
    run, body = await launch(
        client,
        base,
        headers,
        "edit",
        slide_id=original["pages"][0]["id"],
        instruction="删除所选内容" if selection else "删除 [S1:3]",
        **({"selection": region} if selection else {}),
    )
    assert run["execution_mode"] == "single"
    repeated = await client.post(base + "/image-deck/generate", headers=headers, json=body)
    assert repeated.status_code == 202 and repeated.json()["id"] == run["id"]
    agent_model = model(selection=selection)
    await execute_agent_run({"skill_chat_model": agent_model}, run["id"])
    assert {tool.name for tool in agent_model.tools} == {
        "inspect_slide_text",
        "edit_slide_regions",
    }
    before_apply = await deck(client, base, headers)
    assert (
        content_pages(before_apply)
        == (await deck_original(client, base, headers, original))["pages"]
    )
    async with async_session_factory() as session:
        job = await session.get(AgentRun, uuid.UUID(run["id"]))
        assert job.status == "completed", job.error
        assert job.agent_role == "design" and job.agent_spec["role"] == "design"
        assert job.result["local_edit"] and job.result["preview_url"]
        if selection:
            assert "[S1:3]" in job.result["operations"][0]["original_texts"]
        assert set(job.state["image_edit_batch"]["pages"][run["input"]["slide_id"]]["regions"]) >= (
            {"selection"} if selection else {"text-0-0-0-6"}
        )
    response = await apply(client, base, headers, run)
    assert response.status_code == 200, response.text
    saved = response.json()
    page = saved["pages"][0]
    assert len(page["versions"]) == 2
    assert content_pages(saved)[0]["versions"][0] == original["pages"][0]["versions"][0]
    assert page["versions"][-1]["repair"]["outside_pixels_unchanged"]
    assert recognize_fixture(load_image(media_key_from_url(page["url"]))) == []
    assert saved["workflow_review"] == original["workflow_review"]
    assert saved["approved_sample_version"] == page["selected_version"]
    again = await apply(client, base, headers, run, revision=body["revision"])
    assert again.status_code == 200 and again.json()["revision"] == saved["revision"]


async def test_agent_custom_replacement_and_clarification_without_implicit_save(
    client, monkeypatch
):
    headers = await _sign_up(client)
    base, original = await seed(client, headers)
    local_edit_only(monkeypatch)
    run, _ = await launch(
        client,
        base,
        headers,
        "edit",
        slide_id=original["pages"][0]["id"],
        instruction="把 [S1:3] 改成新文字",
    )
    await execute_agent_run({"skill_chat_model": model(replacement="新文字")}, run["id"])
    saved = await apply(client, base, headers, run)
    assert saved.status_code == 200, saved.text
    version = saved.json()["pages"][0]["versions"][-1]
    assert "新文字" in version["visible_text"]
    assert version["source_review"] is None
    second, _ = await launch(
        client, base, headers, "edit", slide_id=original["pages"][0]["id"], instruction="修改内容"
    )
    await execute_agent_run(
        {
            "skill_chat_model": Model(
                [AIMessage(content="请框选需要修改的内容，并告诉我要替换成什么。")]
            )
        },
        second["id"],
    )
    async with async_session_factory() as session:
        job = await session.get(AgentRun, uuid.UUID(second["id"]))
        assert job.status == "completed", job.error
        assert "请框选" in job.result["message"] and not job.result.get("preview_url")
    assert (await apply(client, base, headers, second)).status_code == 409
    assert len((await deck(client, base, headers))["pages"][0]["versions"]) == 2


def content_pages(state):
    pages = copy.deepcopy(state["pages"])
    for page in pages:
        page.pop("display_assets", None)
        for version in page.get("versions", []):
            version.pop("display_assets", None)
    return pages


async def deck_original(client, base, headers, original):
    # Public views mark citation-bearing pages failed; preview must preserve raw state.
    async with async_session_factory() as session:
        project = await session.get(Project, uuid.UUID(base.split("/")[-1]))
        assert project.image_deck["pages"] == original["pages"]
    from app.modules.image_decks.citations import invalidate_internal_ref_images

    public = copy.deepcopy(original)
    invalidate_internal_ref_images(public)
    return public


@pytest.mark.parametrize("gate", ["visual", "source", "workflow"])
async def test_save_preserves_unresolved_review_gates(client, monkeypatch, gate):
    headers = await _sign_up(client)
    base, original = await seed(
        client, headers, review="cancelled" if gate == "workflow" else "completed"
    )
    if gate != "workflow":
        async with async_session_factory() as session:
            project = await session.get(Project, uuid.UUID(base.split("/")[-1]))
            state = copy.deepcopy(project.image_deck)
            state["pages"][0]["versions"][0]["review" if gate == "visual" else "source_review"][
                "acceptable"
            ] = False
            project.image_deck = state
            await session.commit()
    local_edit_only(monkeypatch)
    run, _ = await launch(
        client,
        base,
        headers,
        "edit",
        slide_id=original["pages"][0]["id"],
        instruction="删除 [S1:3]",
    )
    await execute_agent_run({"skill_chat_model": model()}, run["id"])
    response = await apply(client, base, headers, run)
    assert response.status_code == 200, response.text
    state = response.json()
    assert state["phase"] != "ready"
    if gate != "workflow":
        assert state["pages"][0]["status"] == "awaiting_review"
        assert state["pages"][0]["error"] is None
    assert state["workflow_review"] == original["workflow_review"]
    assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 409


async def test_stale_apply_and_cancelled_agent_leave_original_untouched(client, monkeypatch):
    headers = await _sign_up(client)
    base, original = await seed(client, headers)
    local_edit_only(monkeypatch)
    run, body = await launch(
        client,
        base,
        headers,
        "edit",
        slide_id=original["pages"][0]["id"],
        instruction="删除 [S1:3]",
    )
    await execute_agent_run({"skill_chat_model": model()}, run["id"])
    assert (await apply(client, base, headers, run, revision=body["revision"])).status_code == 409
    entered, release = asyncio.Event(), asyncio.Event()

    async def controlled(function, *args, **kwargs):
        entered.set()
        await release.wait()
        return function(*args, **kwargs)

    monkeypatch.setattr(edit_tools, "asyncio", SimpleNamespace(to_thread=controlled))
    second, _ = await launch(
        client,
        base,
        headers,
        "edit",
        slide_id=original["pages"][0]["id"],
        instruction="删除 [S1:3]",
    )
    task = asyncio.create_task(execute_agent_run({"skill_chat_model": model()}, second["id"]))
    await asyncio.wait_for(entered.wait(), 5)
    assert (
        await client.post(base + f"/agent-runs/{second['id']}/cancel", headers=headers)
    ).status_code == 200
    release.set()
    await task
    async with async_session_factory() as session:
        project = await session.get(Project, uuid.UUID(base.split("/")[-1]))
        assert project.image_deck["pages"] == original["pages"]
        job = await session.get(AgentRun, uuid.UUID(second["id"]))
        assert job.status == "cancelled"
    assert (await apply(client, base, headers, second)).status_code == 409
