"""Automatic corrections remain candidates until independently reviewed."""

import copy
import hashlib
import json
import uuid
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image, ImageChops
from sqlalchemy import select

from app.infrastructure.database.session import async_session_factory
from app.infrastructure.storage.media import media_url, store_image
from app.modules.agents.models import AgentRun
from app.modules.agents.runtime import ExecutionContext, execution_context
from app.modules.image_decks import auto_text_repair, edit_apply, edit_tools, review_tools
from app.modules.projects.models import Project
from tests.test_local_citation_repair import citation_png
from tests.test_multi_agents import Images, Model, completed_image_deck, drain

pytest_plugins = ["tests.test_multi_agents"]


def test_an_older_noop_can_use_updated_repair_policy_once():
    from app.modules.image_decks.review_jobs import needs_text_repair

    previous = SimpleNamespace(status="completed", input={}, result={"repaired": False})
    state = {"local_text_repairs": {"page": "previous"}}
    assert needs_text_repair(state, "page", {"previous": previous})
    previous.input["text_repair_policy_version"] = 2
    assert not needs_text_repair(state, "page", {"previous": previous})
    previous.input = {}
    previous.result = {"repaired": True}
    assert not needs_text_repair(state, "page", {"previous": previous})


@pytest.mark.parametrize(
    "case",
    [
        "success",
        "normalized_ocr",
        "anchored_code",
        "unapproved",
        "unknown_region",
        "source",
        "low_confidence",
    ],
)
async def test_text_repair_uses_verified_regions_and_keeps_approved_copy(monkeypatch, case):
    data = citation_png()
    stored = {"original": data}
    monkeypatch.setattr(edit_tools, "load_image", lambda _: data)
    monkeypatch.setattr(
        edit_apply, "load_image", lambda url: stored["preview"] if "preview" in url else data
    )
    monkeypatch.setattr(
        edit_tools, "store_image", lambda **kw: stored.update(preview=kw["data"]) or "preview"
    )
    ocr = [
        {
            "text": '(task_ids="id1,id2")' if case == "normalized_ocr" else "(tack_ids=“id1,id2”)",
            "confidence": 0.5 if case == "low_confidence" else 0.99,
            "box": [0.045, 0.89, 0.37, 0.95],
        }
    ]
    if case == "anchored_code":
        ocr[0].update(text='（tack_ids="id1,id2"）', confidence=0.5)
        ocr.append(
            {"text": "wait_async_results", "confidence": 1, "box": [0.045, 0.83, 0.37, 0.88]}
        )
    monkeypatch.setattr(edit_tools, "recognize_slide", lambda _: ocr)
    monkeypatch.setattr(edit_apply, "recognize_slide", lambda _: [])
    calls = []

    async def allowed(run, name):
        calls.append(name)

    monkeypatch.setattr("app.modules.agents.multi_tasks.require_tool", allowed)
    original = {
        "id": "original",
        "url": "/api/v1/media/original",
        "sha256": hashlib.sha256(data).hexdigest(),
        "width": 1280,
        "height": 720,
        "visible_text": ['wait_async_results(task_ids="id1,id2")'],
        "prompt": "Approved design",
    }
    run = SimpleNamespace(
        project_id=uuid.uuid4(),
        input={
            "page_id": "page",
            "original": original,
            "review": {"acceptable": False, "source_review": {"acceptable": case != "source"}},
        },
    )

    async def complete(schema, **kwargs):
        region = next(
            r["region_id"] for r in json.loads(kwargs["user"])["regions"] if "ids" in r["text"]
        )
        return schema(
            corrections=[
                {
                    "region_id": "invented" if case == "unknown_region" else region,
                    "replacement_text": "unapproved text"
                    if case == "unapproved"
                    else '(task_ids="id1,id2")',
                }
            ]
        )

    context = ExecutionContext(skill=None)
    token = execution_context.set(context)
    try:
        result = await auto_text_repair.repair_candidate(
            run,
            SimpleNamespace(input={"user_id": str(uuid.uuid4())}),
            SimpleNamespace(complete=complete),
        )
    finally:
        execution_context.reset(token)
    assert result["repaired"] == (case in {"success", "normalized_ocr", "anchored_code"})
    if case not in {"success", "normalized_ocr", "anchored_code"}:
        assert "preview" not in stored
        return
    candidate = result["candidate"]
    assert candidate["visible_text"] == original["visible_text"]
    assert candidate["repair"]["operations"][0]["replacement_text"] == '(task_ids="id1,id2")'
    assert not candidate["repair"].get("confirmed_by_user")
    assert calls == ["inspect_slide_text", "edit_slide_regions"]
    a, b = (Image.open(BytesIO(value)) for value in (data, stored["preview"]))
    difference = ImageChops.difference(a, b)
    assert difference.getbbox()
    for region in candidate["repair"]["regions"]:
        difference.paste(0, tuple(region))
    assert difference.getbbox() is None


async def fake_repair(run, root, chat):
    original = run.input["original"]
    output = citation_png()
    key = store_image(
        user_id=uuid.UUID(root.input["user_id"]),
        project_id=run.project_id,
        data=output,
        extension=".png",
    )
    return {
        "repaired": True,
        "candidate": {
            **copy.deepcopy(original),
            "id": uuid.uuid4().hex,
            "url": media_url(key),
            "sha256": hashlib.sha256(output).hexdigest(),
            "repair": {
                "method": "automatic-text-repair-v1",
                "original_version": original["id"],
                "outside_pixels_unchanged": True,
                "regions": [[58, 648, 152, 682]],
            },
        },
    }


@pytest.mark.parametrize("mode", ["accepted", "rejected", "unrepairable", "source_error"])
async def test_review_repairs_automatically_and_only_promotes_accepted_candidate(
    client, monkeypatch, mode
):
    headers, base, _ = await completed_image_deck(client)
    before = (await client.get(base + "/image-deck", headers=headers)).json()
    repairs = []

    async def repair(run, root, chat):
        repairs.append(run.input["page_id"])
        if mode == "unrepairable":
            return {"repaired": False, "reason": "无法可靠定位"}
        return await fake_repair(run, root, chat)

    monkeypatch.setattr(auto_text_repair, "repair_candidate", repair)
    original_review = review_tools.image_workflow.review_image

    async def audit(chat, snapshot, candidate, design):
        if (
            candidate.get("repair", {}).get("method") == "automatic-text-repair-v1"
            and snapshot["saved_candidates"][repairs[0]]["version"]["id"] != candidate["id"]
        ):
            async with async_session_factory() as session:
                project = await session.get(Project, uuid.UUID(base.split("/")[-1]))
                page = next(p for p in project.image_deck["pages"] if p["id"] == repairs[0])
                assert page["url"] != candidate["url"]
                assert not any(v["id"] == candidate["id"] for v in page["versions"])
            if mode == "rejected":
                return {
                    "acceptable": False,
                    "issues": ["仍有错误引号"],
                    "repair_instruction": "改用英文直引号",
                    "version_id": candidate["id"],
                }
        return await original_review(chat, snapshot, candidate, design)

    monkeypatch.setattr(review_tools.image_workflow, "review_image", audit)
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={
            "request_key": "automatic-audit",
            "action": "review",
            "review_all": True,
            "revision": before["revision"],
        },
    )
    assert response.status_code == 202, response.text
    images = Images()
    root = await drain(
        response.json()["id"],
        {
            "skill_chat_model": Model(
                image_bad_once=mode != "source_error", repair=mode == "source_error"
            ),
            "skill_image_provider": images,
        },
    )
    assert root.status == ("completed" if mode == "accepted" else "failed"), root.error
    assert not images.calls
    assert len(repairs) == (0 if mode == "source_error" else 1)
    assert root.result["attempted"] == 5
    after = (await client.get(base + "/image-deck", headers=headers)).json()
    changed = [
        p for p, old in zip(after["pages"], before["pages"], strict=True) if p["url"] != old["url"]
    ]
    assert len(changed) == (1 if mode == "accepted" else 0)
    assert all(
        p["visible_text"] == old["visible_text"]
        for p, old in zip(after["pages"], before["pages"], strict=True)
    )
    if mode == "accepted":
        # A later audit can recover the immutable automatic repair lineage.
        next_review = await client.post(
            base + "/image-deck/generate",
            headers=headers,
            json={
                "request_key": "audit-repaired-copy",
                "action": "review",
                "review_all": True,
                "revision": after["revision"],
            },
        )
        assert next_review.status_code == 202, next_review.text
        assert next_review.json()["input"]["page_count"] == 5
        repeated = await drain(next_review.json()["id"], {"skill_chat_model": Model()})
        assert repeated.status == "completed", repeated.error
    else:
        assert root.state["failure"]["code"] == "review_rejected"
        assert root.state["failure"]["page_details"][0]["issues"]
        assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 409
        # Reconciliation/replay cannot start an endless repair loop.
        repeated = await drain(str(root.id), {"skill_chat_model": Model()})
        assert repeated.status == "failed" and len(repairs) <= 1
    async with async_session_factory() as session:
        rows = list(await session.scalars(select(AgentRun).where(AgentRun.root_run_id == root.id)))
    assert len([r for r in rows if r.stage == "auto_text_repair"]) <= 1


@pytest.mark.parametrize("local_accepted", [True, False])
async def test_generation_uses_local_correction_before_paid_redraw(
    client, monkeypatch, local_accepted
):
    from tests.test_fixed_image_delivery import FixedModel, start

    monkeypatch.setattr(auto_text_repair, "repair_candidate", fake_repair)
    _, base, root_id = await start(client, monkeypatch)
    original_review = review_tools.image_workflow.review_image

    async def audit(chat, snapshot, candidate, design):
        report = await original_review(chat, snapshot, candidate, design)
        if (
            not local_accepted
            and candidate.get("repair", {}).get("method") == "automatic-text-repair-v1"
        ):
            report.update(acceptable=False, issues=["需要重新调整构图"])
        return report

    monkeypatch.setattr(review_tools.image_workflow, "review_image", audit)
    model, images = FixedModel(), Images()
    model.image_bad_once = True
    root = await drain(root_id, {"skill_chat_model": model, "skill_image_provider": images})
    assert root.status == "completed", (root.error, root.state)
    assert len(images.calls) == (5 if local_accepted else 6)
    async with async_session_factory() as session:
        rows = list(await session.scalars(select(AgentRun).where(AgentRun.root_run_id == root.id)))
        project = await session.get(Project, uuid.UUID(base.split("/")[-1]))
        repaired = [
            p
            for p in project.image_deck["pages"]
            if p["versions"][-1].get("repair", {}).get("method") == "automatic-text-repair-v1"
        ]
    assert len(repaired) == (1 if local_accepted else 0)
    if repaired:
        assert repaired[0]["selected_version"] == repaired[0]["versions"][-1]["id"]
    assert len([r for r in rows if r.stage == "auto_text_repair"]) == 1


async def test_legacy_rejected_review_resumes_repair_instead_of_reauditing_same_image(
    client, monkeypatch
):
    from app.modules.agents.multi_tasks import execute_multi_agent_run

    headers, base, _ = await completed_image_deck(client)
    before = (await client.get(base + "/image-deck", headers=headers)).json()
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={
            "request_key": "legacy-review",
            "action": "review",
            "review_all": True,
            "revision": before["revision"],
        },
    )
    root_id = response.json()["id"]
    await execute_multi_agent_run({}, root_id)
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(root_id))
        children = list(
            await session.scalars(select(AgentRun).where(AgentRun.root_run_id == root.id))
        )
        for i, child in enumerate(children):
            child.status = "completed"
            child.result = {
                "acceptable": i != 0,
                "source_review": {"acceptable": True},
                "visual_review": {"acceptable": i != 0},
                "issues": [],
            }
        bad = children[0]
        issue = {
            "page_id": bad.input["page_id"],
            "severity": "error",
            "owner": "design",
            "message": "参数拼写错误",
            "acceptance": '显示 task_ids="id1,id2"',
        }
        bad.result = {**bad.result, "issues": [issue]}
        root.status, root.error = "failed", "复核结果：4 页通过；第 1 页审核不通过"
        root.result = {"rejected": 1, "review": {"issues": [issue]}, "execution_failures": []}
        project = await session.get(Project, root.project_id)
        project.image_deck = {
            **project.image_deck,
            "workflow_review": {"run_id": root_id, "status": "failed"},
        }
        await session.commit()
    recovery = (await client.get(base + f"/agent-runs/{root_id}/recovery", headers=headers)).json()
    assert recovery["code"] == "automatic_text_repair" and recovery["eligible"]
    assert recovery["failure"]["code"] == "review_rejected"
    assert recovery["failure"]["page_details"][0]["issues"][0]["message"] == "参数拼写错误"
    monkeypatch.setattr(auto_text_repair, "repair_candidate", fake_repair)
    retry = await client.post(
        base + f"/agent-runs/{root_id}/retry",
        headers=headers,
        json={"request_key": "continue-automatic"},
    )
    assert retry.status_code == 202, retry.text
    root = await drain(root_id, {"skill_chat_model": Model()})
    assert root.status == "completed", root.error
    async with async_session_factory() as session:
        rows = list(await session.scalars(select(AgentRun).where(AgentRun.root_run_id == root.id)))
    assert len([r for r in rows if r.stage == "saved_review"]) == 6
    assert len([r for r in rows if r.stage == "auto_text_repair"]) == 1
