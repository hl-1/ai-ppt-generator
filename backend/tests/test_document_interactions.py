import asyncio
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from langchain_core.messages import AIMessage

from app.engine.documents.common import DocumentError
from app.engine.documents.word import word_info
from app.infrastructure.redis.queue import close_arq_pool
from app.main import app
from app.modules.documents.tasks import execute_document_run
from tests.test_document_workflow import BASE, Model, call, fetch, setup_document, signup


@pytest.fixture
def no_renderer(monkeypatch):
    async def unavailable(*args, **kwargs):
        raise DocumentError("测试渲染不可用", "renderer_unavailable")

    monkeypatch.setattr("app.modules.documents.tools.DocumentRenderer.render", unavailable)


async def start(client, owner, **values):
    response = await client.post(
        f"{BASE}/runs",
        headers=owner,
        json={
            "request_key": str(uuid.uuid4()),
            "mode": "create",
            "instruction": "生成文件",
            "file_ids": [],
            **values,
        },
    )
    assert response.status_code == 202, response.text
    return response.json()["id"]


async def test_destination_answer_ownership_idempotency_and_cancel(no_renderer):
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            owner, other = await signup(client), await signup(client)
            identifier = await start(client, owner)
            await execute_document_run(
                {"chat_model": Model(lambda _: AIMessage(content="unused"))}, identifier
            )
            state = await fetch(client, owner, identifier)
            assert state["status"] == "waiting_user"
            question = state["result"]["pending_input"]
            assert question["kind"] == "save_destination"
            body = {
                "request_key": str(uuid.uuid4()),
                "question_id": question["question_id"],
                "option_id": "workspace",
            }
            assert (
                await client.post(f"{BASE}/runs/{identifier}/answer", headers=other, json=body)
            ).status_code == 404
            assert (
                await client.post(
                    f"{BASE}/runs/{identifier}/answer",
                    headers=owner,
                    json={**body, "option_id": "unknown"},
                )
            ).status_code == 422
            responses = await asyncio.gather(
                *[
                    client.post(f"{BASE}/runs/{identifier}/answer", headers=owner, json=body)
                    for _ in range(2)
                ]
            )
            assert all(response.status_code == 202 for response in responses)
            child = responses[0].json()
            assert child["id"] == responses[1].json()["id"]
            assert child["request"]["save_destination"] == "workspace"
            assert child["request"]["parent_run_id"] == identifier
            assert "pending_input" not in (await fetch(client, owner, identifier))["result"]
            assert (
                await client.post(
                    f"{BASE}/runs/{identifier}/answer",
                    headers=owner,
                    json={**body, "option_id": "mac"},
                )
            ).status_code == 409
            waiting = await start(client, owner)
            await execute_document_run(
                {"chat_model": Model(lambda _: AIMessage(content="unused"))}, waiting
            )
            question = (await fetch(client, owner, waiting))["result"]["pending_input"]
            await client.post(f"{BASE}/runs/{waiting}/cancel", headers=owner)
            assert (
                await client.post(
                    f"{BASE}/runs/{waiting}/answer",
                    headers=owner,
                    json={**body, "question_id": question["question_id"]},
                )
            ).status_code == 409
    finally:
        await close_arq_pool()


async def test_agent_question_checkpoints_and_resumes_existing_file(no_renderer):
    def first(messages):
        if not messages:
            return call(
                "create_document",
                {
                    "filename": "成果.docx",
                    "content": {
                        "blocks": [{"kind": "paragraph", "text": "已生成的内容"}],
                    },
                },
            )
        return call(
            "request_user_input",
            {
                "prompt": "还需要附加说明吗？",
                "options": [
                    {"id": "no", "label": "按当前内容交付"},
                    {"id": "yes", "label": "补充说明", "input": {"type": "text", "label": "说明"}},
                ],
            },
        )

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            owner = await signup(client)
            identifier = await start(client, owner, save_destination="workspace")
            await execute_document_run({"chat_model": Model(first)}, identifier)
            state = await fetch(client, owner, identifier)
            assert state["status"] == "waiting_user", state
            file_id = state["result"]["files"][0]["file_id"]
            question = state["result"]["pending_input"]
            response = await client.post(
                f"{BASE}/runs/{identifier}/answer",
                headers=owner,
                json={
                    "request_key": str(uuid.uuid4()),
                    "question_id": question["question_id"],
                    "option_id": "no",
                },
            )
            assert response.status_code == 202, response.text
            child = response.json()
            assert file_id in child["request"]["file_ids"]
            await execute_document_run(
                {"chat_model": Model(lambda _: AIMessage(content="按当前内容交付。"))}, child["id"]
            )
            final = await fetch(client, owner, child["id"])
            assert final["status"] in {"completed", "partial"}, final
            assert final["result"]["files"][0]["file_id"] == file_id
            assert not any(event.get("tool") == "create_document" for event in final["events"])
    finally:
        await close_arq_pool()


async def edit(client, owner, file_id, old="第一版标题", new="修订标题"):
    response = await client.post(
        f"{BASE}/operations",
        headers=owner,
        json={
            "request_key": str(uuid.uuid4()),
            "operation": "edit_document",
            "file_ids": [file_id],
            "arguments": {
                "file_id": file_id,
                "expected_version": 1 if old == "第一版标题" else 2,
                "operations": [{"target_id": "p1", "old_text": old, "new_text": new}],
            },
        },
    )
    assert response.status_code == 202, response.text
    identifier = response.json()["id"]
    await execute_document_run({}, identifier)
    state = await fetch(client, owner, identifier)
    assert state["status"] == "completed", state
    return state


async def test_file_change_diff_and_undo_preserves_history_and_rejects_stale(no_renderer):
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            owner, other = await signup(client), await signup(client)
            original, file_id = await setup_document(client, owner)
            state = await edit(client, owner, file_id)
            finished_at = state["result"]["execution_finished_at"]
            change = state["result"]["file_changes"][0]
            assert change["before_file_id"] == file_id
            assert change["action"] == "edited" and change["undo"]["available"]
            url = f"{BASE}/runs/{state['id']}/file-changes/{change['change_id']}"
            assert (await client.get(url, headers=other)).status_code == 404
            detail = (await client.get(url, headers=owner)).json()
            assert detail["items"][0]["before"] == "第一版标题"
            assert detail["items"][0]["after"] == "修订标题"
            body = {"request_key": str(uuid.uuid4()), "expected_file_id": change["after_file_id"]}
            assert (await client.post(url + "/undo", headers=other, json=body)).status_code == 404
            undo = await client.post(url + "/undo", headers=owner, json=body)
            assert undo.status_code == 202, undo.text
            assert (
                await client.post(
                    url + "/undo", headers=owner, json={**body, "request_key": str(uuid.uuid4())}
                )
            ).json()["id"] == undo.json()["id"]
            await execute_document_run({}, undo.json()["id"])
            restored = await fetch(client, owner, undo.json()["id"])
            assert restored["status"] == "completed", restored
            restored_change = restored["result"]["file_changes"][0]
            restored_detail = (
                await client.get(
                    f"{BASE}/runs/{restored['id']}/file-changes/{restored_change['change_id']}",
                    headers=owner,
                )
            ).json()
            assert restored_detail["items"][0]["before"] == "修订标题"
            assert restored_detail["items"][0]["after"] == "第一版标题"
            assert (await fetch(client, owner, state["id"]))["result"][
                "execution_finished_at"
            ] == finished_at
            file = restored["result"]["files"][0]
            assert file["version"] == 3
            data = (
                await client.get(f"{BASE}/files/{file['file_id']}/download", headers=owner)
            ).content
            assert data == original
            data = (
                await client.get(f"{BASE}/files/{change['after_file_id']}/download", headers=owner)
            ).content
            assert word_info(data)["blocks"][0]["text"] == "修订标题"
            assert (await fetch(client, owner, state["id"]))["result"]["file_changes"][0]["undo"][
                "status"
            ] == "done"
            _, original_id = await setup_document(client, owner)
            first = await edit(client, owner, original_id)
            first_change = first["result"]["file_changes"][0]
            await edit(client, owner, first_change["after_file_id"], "修订标题", "后续修改")
            response = await client.post(
                f"{BASE}/runs/{first['id']}/file-changes/{first_change['change_id']}/undo",
                headers=owner,
                json={
                    "request_key": str(uuid.uuid4()),
                    "expected_file_id": first_change["after_file_id"],
                },
            )
            assert response.status_code == 409
    finally:
        await close_arq_pool()


def test_excel_and_ppt_comparisons_include_real_values_and_formats():
    from app.engine.documents.sheets import (
        BookContent,
        BookSheet,
        CellEdit,
        create_sheet,
        edit_sheet,
    )
    from app.engine.documents.slides import (
        SlideContent,
        SlideEdit,
        SlidesContent,
        create_slides,
        edit_slides,
        slides_info,
    )
    from app.modules.documents.changes import compare_versions

    original = create_sheet(BookContent(sheets=[BookSheet(name="预算", rows=[["金额"], [120]])]))
    changed, locators = edit_sheet(
        original,
        [
            CellEdit(
                sheet="预算", cell="A2", expected_value=120, value="=100+50", number_format="0.00"
            )
        ],
    )
    detail = compare_versions("xlsx", original, changed, locators)
    assert detail["items"][0]["before"]["value"] == 120
    assert detail["items"][0]["after"] == {"value": "=100+50", "number_format": "0.00"}
    deck = create_slides(
        SlidesContent(slides=[SlideContent(title="原始标题", bullets=["保留内容"])])
    )
    slide = slides_info(deck)["slides"][0]
    shape = next(item for item in slide["shapes"] if "原始标题" in str(item))
    changed, locators = edit_slides(
        deck,
        [
            SlideEdit(
                slide_id=slide["slide_id"],
                shape_id=shape["shape_id"],
                old_text="原始标题",
                new_text="修订标题",
            )
        ],
    )
    detail = compare_versions("pptx", deck, changed, locators)
    assert detail["items"][0]["page"] == 1
    assert detail["items"][0]["before"]["text"] == "原始标题"
    assert detail["items"][0]["after"]["text"] == "修订标题"


async def test_local_destination_keeps_generated_file_and_uses_existing_approval(
    no_renderer,
    monkeypatch,
    tmp_path,
):
    from app.core.config import get_settings
    from app.infrastructure.database.session import async_session_factory
    from app.modules.auth.models import User
    from app.modules.documents.models import DocumentRun

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            owner = await signup(client)
            identifier = await start(client, owner)
            async with async_session_factory() as session:
                run = await session.get(DocumentRun, uuid.UUID(identifier))
                user = await session.get(User, run.user_id)
                email = user.email
            settings = get_settings()
            monkeypatch.setattr(settings, "local_files_root", str(tmp_path))
            monkeypatch.setattr(settings, "local_files_owner", email)
            monkeypatch.setattr(
                settings, "local_files_backup_root", str(tmp_path.parent / f"backup-{uuid.uuid4()}")
            )
            await execute_document_run(
                {"chat_model": Model(lambda _: AIMessage(content="unused"))}, identifier
            )
            question = (await fetch(client, owner, identifier))["result"]["pending_input"]
            body = {
                "request_key": str(uuid.uuid4()),
                "question_id": question["question_id"],
                "option_id": "custom_path",
                "text": str(tmp_path.parent),
            }
            assert (
                await client.post(f"{BASE}/runs/{identifier}/answer", headers=owner, json=body)
            ).status_code == 422
            response = await client.post(
                f"{BASE}/runs/{identifier}/answer",
                headers=owner,
                json={**body, "text": str(tmp_path)},
            )
            assert response.status_code == 202, response.text
            child = response.json()["id"]

            def create(messages):
                if not messages:
                    return call(
                        "create_document",
                        {
                            "filename": "本地交付.docx",
                            "content": {
                                "blocks": [{"kind": "paragraph", "text": "生成后再本地保存"}],
                            },
                        },
                    )
                return AIMessage(content="已生成。")

            await execute_document_run({"chat_model": Model(create)}, child)
            result = (await fetch(client, owner, child))["result"]
            assert result["files"] and len(result["delivery_run_ids"]) == 1
            saving = result["delivery_run_ids"][0]
            await execute_document_run({}, saving)
            approval = await fetch(client, owner, saving)
            assert approval["status"] == "waiting_user", approval
            assert approval["result"]["local_action"]["path"] == str(tmp_path / "本地交付.docx")
            assert not (tmp_path / "本地交付.docx").exists()
            await client.post(
                f"{BASE}/local-files/runs/{saving}/decision", headers=owner, json={"approve": False}
            )
            assert (
                await client.get(
                    f"{BASE}/files/{result['files'][0]['file_id']}/download", headers=owner
                )
            ).status_code == 200
    finally:
        await close_arq_pool()
