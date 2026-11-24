"""Batch selection scopes survive page changes and publish confirmed previews atomically."""

import copy
import json
import uuid
from io import BytesIO

import httpx
import pytest
from langchain_core.messages import AIMessage
from PIL import Image, ImageChops, ImageDraw

from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.infrastructure.llm.skill import create_skill_chat_model
from app.infrastructure.storage.media import load_image, media_key_from_url
from app.modules.agents.models import AgentRun
from app.modules.agents.tasks import execute_agent_run
from app.modules.projects.models import Project
from tests.test_agents import Model
from tests.test_image_deck_chat_edit import call, local_edit_only
from tests.test_image_deck_local_repair import seed
from tests.test_image_decks import client as image_client  # noqa: F401
from tests.test_image_decks import deck, launch
from tests.test_slide_ai_edit_api import _sign_up

client = image_client


def targets(state, *, pages=2, regions=2):
    rectangles = [
        dict(x=58 / 1280, y=648 / 720, width=94 / 1280, height=34 / 720),
        dict(x=70 / 1280, y=70 / 720, width=540 / 1280, height=65 / 720),
    ]
    return [
        {
            "page_id": page["id"],
            "version_id": page["selected_version"],
            "selections": rectangles[:regions],
        }
        for page in state["pages"][:pages]
    ]


def batch_model(requested, *, replace=False, omit_last=False):
    edits = []
    for target in requested:
        for index in range(len(target["selections"]) - int(omit_last)):
            edits.append(
                {
                    "page_id": target["page_id"],
                    "action": "replace" if replace else "erase",
                    "region_ids": [f"selection-{index + 1}"],
                    **({"replacement_text": f"文字{index + 1}"} if replace else {}),
                }
            )
    return Model(
        [
            call("edit_slide_regions", {"edits": edits}, "batch-edit"),
            AIMessage(content="修改已完成"),
        ]
    )


async def apply_batch(client, base, headers, run):
    state = await deck(client, base, headers)
    return await client.post(
        base + "/image-deck/apply-edits",
        headers=headers,
        json={"run_id": run["id"], "revision": state["revision"]},
    )


@pytest.mark.parametrize("replace", [False, True])
async def test_multiple_regions_on_multiple_pages_are_previewed_and_saved_together(
    client, monkeypatch, replace
):
    headers = await _sign_up(client)
    base, original = await seed(client, headers)
    local_edit_only(monkeypatch)
    requested = targets(original)
    run, body = await launch(
        client,
        base,
        headers,
        "edit",
        edit_targets=requested,
        instruction="按编号替换各选区" if replace else "删除全部选区",
    )
    assert run["input"]["edit_targets"] == requested
    repeat = await client.post(base + "/image-deck/generate", headers=headers, json=body)
    assert repeat.status_code == 202 and repeat.json()["id"] == run["id"]
    changed = copy.deepcopy(body)
    changed["edit_targets"][0]["selections"][0]["x"] += 0.001
    assert (
        await client.post(base + "/image-deck/generate", headers=headers, json=changed)
    ).status_code == 409
    await execute_agent_run(
        {"skill_chat_model": batch_model(requested, replace=replace)}, run["id"]
    )
    async with async_session_factory() as session:
        project = await session.get(Project, uuid.UUID(base.split("/")[-1]))
        assert project.image_deck["pages"] == original["pages"]
        job = await session.get(AgentRun, uuid.UUID(run["id"]))
        assert job.status == "completed", job.error
        assert len(job.result["edits"]) == 2 and job.result["manual"] == []
        for preview, target in zip(job.result["edits"], requested, strict=True):
            assert len(preview["operations"]) == len(target["selections"])
            source_key = media_key_from_url(original["pages"][requested.index(target)]["url"])
            before = Image.open(BytesIO(load_image(source_key)))
            after = Image.open(BytesIO(load_image(media_key_from_url(preview["preview_url"]))))
            difference = ImageChops.difference(before, after)
            assert any(high for _, high in difference.getextrema())
            for op in preview["operations"]:
                for x0, y0, x1, y1 in op["regions"]:
                    ImageDraw.Draw(difference).rectangle((x0, y0, x1 - 1, y1 - 1), fill=(0, 0, 0))
            assert not any(high for _, high in difference.getextrema())
    saved = await apply_batch(client, base, headers, run)
    assert saved.status_code == 200, saved.text
    assert all(len(page["versions"]) == 2 for page in saved.json()["pages"][:2])
    assert saved.json()["pages"][2:] == (await deck(client, base, headers))["pages"][2:]
    revision = saved.json()["revision"]
    repeated = await apply_batch(client, base, headers, run)
    assert repeated.status_code == 200 and repeated.json()["revision"] == revision


@pytest.mark.parametrize("fallback_has_output", [True, False])
async def test_empty_stream_retries_three_region_deletion_without_streaming(
    client, monkeypatch, fallback_has_output
):
    headers = await _sign_up(client)
    base, original = await seed(client, headers)
    local_edit_only(monkeypatch)
    monkeypatch.setattr(get_settings(), "skill_llm_streaming", True)
    monkeypatch.setattr(get_settings(), "skill_llm_base_url", "https://text.example/v1")
    requested = targets(original, pages=1)
    requested[0]["selections"].append(dict(x=0.3, y=0.5, width=0.05, height=0.05))
    run, _ = await launch(client, base, headers, "edit", edit_targets=requested, instruction="删除")
    selection_ids = ["selection-1", "selection-2", "selection-3"]
    payloads = []

    def respond(request):
        assert request.url.path == "/v1/responses"
        payload = json.loads(request.content)
        payloads.append(payload)
        if payload["stream"]:
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, content="data: [DONE]\n\n"
            )
        if not fallback_has_output:
            output = []
        elif len(payloads) == 2:
            output = [
                {
                    "id": "fc_edit",
                    "type": "function_call",
                    "call_id": "call_edit",
                    "name": "edit_slide_regions",
                    "arguments": json.dumps(
                        {
                            "edits": [
                                {
                                    "page_id": requested[0]["page_id"],
                                    "action": "erase",
                                    "region_ids": selection_ids,
                                }
                            ]
                        }
                    ),
                    "status": "completed",
                }
            ]
        else:
            assert any(item["type"] == "function_call_output" for item in payload["input"])
            output = [
                {
                    "id": "msg_done",
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": "预览已生成", "annotations": []}],
                }
            ]
        return httpx.Response(
            200,
            json={
                "id": f"resp_{len(payloads)}",
                "object": "response",
                "created_at": 0,
                "model": payload["model"],
                "status": "completed",
                "output": output,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        model = create_skill_chat_model(http_async_client=transport)
        await execute_agent_run({"skill_chat_model": model}, run["id"])

    assert [payload["stream"] for payload in payloads] == (
        [True, False, False] if fallback_has_output else [True, False]
    )
    assert payloads[0]["tools"] == payloads[1]["tools"]
    assert payloads[0]["input"] == payloads[1]["input"]
    async with async_session_factory() as session:
        job = await session.get(AgentRun, uuid.UUID(run["id"]))
        project = await session.get(Project, job.project_id)
        assert project.image_deck["pages"] == original["pages"]
        assert job.state["usage"]["model_calls"] == len(payloads)
        assert job.state["usage"]["tool_calls"] == int(fallback_has_output)
        if fallback_has_output:
            assert job.status == "completed", job.error
            assert job.result["manual"] == []
            (preview,) = job.result["edits"]
            assert preview["preview_url"]
            (operation,) = preview["operations"]
            assert operation["selection_ids"] == selection_ids
        else:
            assert job.status == "failed"
            assert job.error == "模型未返回修改方案，请重新发送。原图已保留。"
            assert job.result is None


async def test_one_stale_page_rejects_entire_batch_save(client, monkeypatch):
    headers = await _sign_up(client)
    base, original = await seed(client, headers)
    local_edit_only(monkeypatch)
    requested = targets(original, regions=1)
    run, _ = await launch(
        client, base, headers, "edit", edit_targets=requested, instruction="删除全部选区"
    )
    await execute_agent_run({"skill_chat_model": batch_model(requested)}, run["id"])
    async with async_session_factory() as session:
        project = await session.get(Project, uuid.UUID(base.split("/")[-1]))
        state = copy.deepcopy(project.image_deck)
        version = {**state["pages"][1]["versions"][-1], "id": uuid.uuid4().hex}
        state["pages"][1]["versions"].append(version)
        state["pages"][1]["selected_version"] = version["id"]
        state["revision"] += 1
        project.image_deck = state
        await session.commit()
    response = await apply_batch(client, base, headers, run)
    assert response.status_code == 409
    async with async_session_factory() as session:
        project = await session.get(Project, uuid.UUID(base.split("/")[-1]))
        assert project.image_deck["pages"][0] == original["pages"][0]
        job = await session.get(AgentRun, uuid.UUID(run["id"]))
        assert not job.result.get("applied_versions")


async def test_missing_region_is_reported_and_never_saved_as_complete(client, monkeypatch):
    headers = await _sign_up(client)
    base, original = await seed(client, headers)
    local_edit_only(monkeypatch)
    requested = targets(original, pages=1)
    run, _ = await launch(
        client, base, headers, "edit", edit_targets=requested, instruction="删除全部选区"
    )
    await execute_agent_run({"skill_chat_model": batch_model(requested, omit_last=True)}, run["id"])
    async with async_session_factory() as session:
        job = await session.get(AgentRun, uuid.UUID(run["id"]))
        assert job.result["edits"] == []
        assert "selection-2" in job.result["manual"][0]["message"]
    assert (await apply_batch(client, base, headers, run)).status_code == 409


async def test_failed_page_keeps_original_while_successful_preview_can_be_saved(
    client, monkeypatch
):
    headers = await _sign_up(client)
    base, original = await seed(client, headers, complex_page=True)
    local_edit_only(monkeypatch)
    requested = targets(original, regions=1)
    # Narrow second-page scope leaves the blue background line in the sampling ring.
    requested[1]["selections"] = [dict(x=60 / 1280, y=650 / 720, width=90 / 1280, height=30 / 720)]
    changes = []
    for target in requested:
        changes.append(
            {"page_id": target["page_id"], "region_ids": ["selection-1"], "action": "erase"}
        )
    responses = [
        call("edit_slide_regions", {"edits": changes}, "batch-edit"),
        AIMessage(content="背景复杂，请缩小选区或指定背景色"),
    ]
    run, _ = await launch(
        client, base, headers, "edit", edit_targets=requested, instruction="删除全部选区"
    )
    await execute_agent_run({"skill_chat_model": Model(responses)}, run["id"])
    async with async_session_factory() as session:
        job = await session.get(AgentRun, uuid.UUID(run["id"]))
        assert len(job.result["edits"]) == 1
        assert job.result["manual"][0]["position"] == 2
        assert "复杂背景" in job.result["manual"][0]["message"]
    saved = await apply_batch(client, base, headers, run)
    assert saved.status_code == 200, saved.text
    async with async_session_factory() as session:
        project = await session.get(Project, uuid.UUID(base.split("/")[-1]))
        assert len(project.image_deck["pages"][0]["versions"]) == 2
        assert project.image_deck["pages"][1] == original["pages"][1]


async def test_batch_scope_validation_refuses_duplicates_stale_versions_and_other_pages(
    client, monkeypatch
):
    headers = await _sign_up(client)
    base, original = await seed(client, headers)
    local_edit_only(monkeypatch)
    requested = targets(original, pages=1, regions=1)
    for bad, status in [
        ([requested[0], requested[0]], 422),
        ([{**requested[0], "version_id": "outdated"}], 409),
        ([{**requested[0], "page_id": str(uuid.uuid4())}], 409),
        (
            [
                {
                    **requested[0],
                    "selections": [
                        dict(x=0, y=0, width=0.5, height=0.2),
                        dict(x=0.5, y=0, width=0.5, height=0.2),
                    ],
                }
            ],
            422,
        ),
    ]:
        response = await client.post(
            base + "/image-deck/generate",
            headers=headers,
            json={
                "request_key": uuid.uuid4().hex,
                "revision": original["revision"],
                "action": "edit",
                "instruction": "删除",
                "edit_targets": bad,
            },
        )
        assert response.status_code == status, response.text


async def test_saved_image_without_selected_version_can_join_and_save_batch(client, monkeypatch):
    headers = await _sign_up(client)
    base, original = await seed(client, headers)
    local_edit_only(monkeypatch)
    requested = targets(original, regions=1)
    async with async_session_factory() as session:
        project = await session.get(Project, uuid.UUID(base.split("/")[-1]))
        state = copy.deepcopy(project.image_deck)
        for page in state["pages"][:2]:
            page.pop("selected_version", None)
            page["status"] = "failed"
        project.image_deck = state
        await session.commit()
    run, _ = await launch(
        client, base, headers, "edit", edit_targets=requested, instruction="删除所有选区"
    )
    await execute_agent_run({"skill_chat_model": batch_model(requested)}, run["id"])
    response = await apply_batch(client, base, headers, run)
    assert response.status_code == 200, response.text
    for page in response.json()["pages"][:2]:
        assert len(page["versions"]) == 2 and page["selected_version"] == page["versions"][-1]["id"]
