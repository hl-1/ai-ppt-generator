import shutil
import uuid
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from langchain_core.messages import AIMessage, ToolMessage
from sqlalchemy import select

from app.core.config import get_settings
from app.engine.documents.common import DocumentError
from app.engine.documents.pdf import open_pdf
from app.engine.documents.word import Block, WordContent, create_word, word_info
from app.infrastructure.database.session import async_session_factory
from app.infrastructure.redis.queue import close_arq_pool, get_arq_pool
from app.infrastructure.storage import get_storage
from app.main import app
from app.modules.documents.models import DocumentFile, DocumentRun
from app.modules.documents.storage import preview_key
from app.modules.documents.tasks import execute_document_run, reconcile_document_runs

BASE = "/api/v1/documents"


class Model:
    def __init__(self, decide):
        self.decide = decide
        self.tools = set()

    def bind_tools(self, tools):
        self.tools = {tool.name for tool in tools}
        return self

    async def ainvoke(self, messages, **_):
        return self.decide([message for message in messages if isinstance(message, ToolMessage)])


def call(name, args):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": uuid.uuid4().hex}])


async def signup(client):
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": f"document-{uuid.uuid4().hex}@example.com",
            "password": "test-password-123",
        },
    )
    assert response.status_code == 201
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def setup_document(client, headers):
    original = create_word(
        WordContent(
            blocks=[
                Block(kind="heading", text="第一版标题"),
                Block(kind="paragraph", text="保留内容"),
            ]
        )
    )
    response = await client.post(
        f"{BASE}/files",
        headers=headers,
        files={
            "file": ("部门巡查.docx", original),
        },
    )
    assert response.status_code == 201, response.text
    return original, response.json()["id"]


async def submit(client, headers, mode, instruction, files, *, key=None):
    response = await client.post(
        f"{BASE}/runs",
        headers=headers,
        json={
            "request_key": key or str(uuid.uuid4()),
            "mode": mode,
            "save_destination": "workspace",
            "instruction": instruction,
            "file_ids": files,
        },
    )
    assert response.status_code == 202, response.text
    return response.json()["id"]


async def fetch(client, headers, identifier):
    response = await client.get(f"{BASE}/runs/{identifier}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize(
    ("source_name", "source_text", "target"),
    [
        ("sample.markdown", "# Conversion heading\n\nDocument content", "docx"),
        ("sample.htm", "<h1>Conversion heading</h1><p>Document content</p>", "pdf"),
        ("sample.latex", r"\section{Conversion heading} Document content", "docx"),
    ],
)
async def test_pandoc_conversation_delivers_a_file_and_preview_without_models(
    source_name, source_text, target
):
    settings = get_settings()
    tools = (
        settings.document_pandoc,
        settings.preview_soffice or "soffice",
        settings.preview_pdftoppm,
    )
    if not all(shutil.which(binary) for binary in tools):
        pytest.skip("requires Pandoc, LibreOffice, and Poppler")

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            owner = await signup(client)
            uploaded = await client.post(
                f"{BASE}/files", headers=owner, files={"file": (source_name, source_text.encode())}
            )
            assert uploaded.status_code == 201, uploaded.text
            source = uploaded.json()
            request = {
                "request_key": str(uuid.uuid4()),
                "mode": "convert",
                "instruction": "",
                "file_ids": [source["id"]],
                "conversion_target": target,
                "save_destination": "workspace",
            }
            invalid = await client.post(
                f"{BASE}/runs", headers=owner, json={**request, "file_ids": []}
            )
            assert invalid.status_code == 422
            submitted = await client.post(f"{BASE}/runs", headers=owner, json=request)
            assert submitted.status_code == 202, submitted.text
            run_id = submitted.json()["id"]
            await execute_document_run({}, run_id)
            repeated = await client.post(f"{BASE}/runs", headers=owner, json=request)
            assert repeated.status_code == 202 and repeated.json()["id"] == run_id
            state = await fetch(client, owner, run_id)
            assert state["status"] == "completed", state["result"]
            assert state["request"]["conversion_target"] == target
            assert not any(event["type"] == "model_started" for event in state["events"])
            (file,) = state["result"]["files"]
            assert file["filename"] == f"sample.{target}" and file["check"]["passed"]
            downloaded = await client.get(f"{BASE}/files/{file['file_id']}/download", headers=owner)
            assert downloaded.status_code == 200
            if target == "docx":
                assert "Document content" in [
                    block["text"] for block in word_info(downloaded.content)["blocks"]
                ]
            else:
                assert "Document content" in open_pdf(downloaded.content).pages[0].extract_text()
            (preview,) = state["result"]["previews"]
            assert preview["pages"] == [1] and preview["visual_status"] == "unavailable"
            image = await client.get(
                f"{BASE}/runs/{run_id}/previews/{file['file_id']}/1", headers=owner
            )
            assert image.status_code == 200 and image.content.startswith(b"\x89PNG")
    finally:
        await close_arq_pool()


async def test_document_task_tool_scope_versions_and_result(monkeypatch):
    async def renderer_unavailable(*_, **__):
        raise DocumentError("当前 Worker 未安装渲染程序", "renderer_unavailable", retryable=True)

    monkeypatch.setattr("app.modules.documents.tools.DocumentRenderer.render", renderer_unavailable)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            owner, other = await signup(client), await signup(client)
            original, file_id = await setup_document(client, owner)
            response = await client.get(f"{BASE}/files/{file_id}/download", headers=other)
            assert response.status_code == 404
            response = await client.post(
                f"{BASE}/runs",
                headers=other,
                json={
                    "request_key": str(uuid.uuid4()),
                    "mode": "read",
                    "instruction": "读取",
                    "file_ids": [file_id],
                },
            )
            assert response.status_code == 404

            def read(messages):
                if not messages:
                    return call("read_document", {"file_id": file_id})
                assert "第一版标题" in messages[0].content
                return AIMessage(content="标题见《部门巡查.docx》第 1 段。")

            model = Model(read)
            key = str(uuid.uuid4())
            reading = await submit(client, owner, "read", "总结", [file_id], key=key)
            assert await submit(client, owner, "read", "总结", [file_id], key=key) == reading
            await execute_document_run({"chat_model": model}, reading)
            state = await fetch(client, owner, reading)
            assert model.tools == {"read_document", "request_user_input"}
            assert state["status"] == "completed" and "第 1 段" in state["result"]["message"]
            assert [e["tool"] for e in state["events"] if e["type"] == "tool_completed"] == [
                "read_document"
            ]
            events = state["events"]
            assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
            assert any(
                e["type"] == "skill_loaded" and e["skill"] == "document-workflow" for e in events
            )
            started = [e["call_id"] for e in events if e["type"] == "model_started"]
            completed = [e["call_id"] for e in events if e["type"] == "model_completed"]
            assert len(started) == 2 and started == completed and len(set(started)) == 2
            assert any(e["type"] == "decision" for e in events)

            def edit(messages):
                if not messages:
                    return call("read_document", {"file_id": file_id})
                if len(messages) == 1:
                    return call(
                        "edit_document",
                        {
                            "file_id": file_id,
                            "expected_version": 1,
                            "operations": [
                                {"target_id": "p1", "old_text": "第一版", "new_text": "第二版"}
                            ],
                        },
                    )
                return AIMessage(content="已修改标题。")

            job = await submit(client, owner, "edit", "修改标题", [file_id])
            await execute_document_run({"chat_model": Model(edit)}, job)
            state = await fetch(client, owner, job)
            assert state["status"] == "partial", state
            result = state["result"]["files"][0]
            assert result["version"] == 2 and result["check"]["passed"]
            calls = [e["tool"] for e in state["events"] if e["type"] == "tool_completed"]
            assert calls == ["read_document", "edit_document", "check_document", "render_document"]
            revised = await client.get(f"{BASE}/files/{result['file_id']}/download", headers=owner)
            assert word_info(revised.content)["blocks"][0]["text"] == "第二版标题"
            old = await client.get(f"{BASE}/files/{file_id}/download", headers=owner)
            assert old.content == original

            stale = await submit(client, owner, "edit", "修改标题", [file_id])
            await execute_document_run({"chat_model": Model(edit)}, stale)
            assert (await fetch(client, owner, stale))["result"]["code"] == "version_conflict"
    finally:
        await close_arq_pool()


async def test_cancel_and_reconcile_remove_only_pending_task_files(monkeypatch):
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            headers = await signup(client)
            old, file_id = await setup_document(client, headers)
            run_id = await submit(client, headers, "render", "", [file_id])
            response = await client.post(f"{BASE}/runs/{run_id}/cancel", headers=headers)
            assert response.json()["status"] == "cancelled"
            async with async_session_factory() as session:
                row = await session.get(DocumentRun, uuid.UUID(run_id), with_for_update=True)
                abandoned = preview_key(row.user_id, row.id, uuid.UUID(file_id), 1)
                row.pending_keys = [abandoned]
                await session.commit()
            storage = get_storage()
            storage.save(abandoned, b"temporary preview")
            await execute_document_run(SimpleNamespace(), run_id)
            assert (await fetch(client, headers, run_id))["status"] == "cancelled"
            await reconcile_document_runs({"redis": await get_arq_pool()})
            async with async_session_factory() as session:
                result = await session.get(DocumentRun, uuid.UUID(run_id))
                files = list(
                    await session.scalars(
                        select(DocumentFile).where(
                            DocumentFile.user_id == result.user_id,
                        )
                    )
                )
                assert result.pending_keys == [] and [str(row.id) for row in files] == [file_id]
            assert (
                await client.get(f"{BASE}/files/{file_id}/download", headers=headers)
            ).content == old
            assert (
                await client.get(f"{BASE}/runs/{run_id}/previews/{file_id}/1", headers=headers)
            ).status_code == 404
            try:
                storage.load(abandoned)
            except FileNotFoundError:
                pass
            else:
                raise AssertionError("cancelled preview object still exists")
    finally:
        await close_arq_pool()


async def test_text_conversation_keeps_context_and_projects_history():
    class TextModel:
        async def ainvoke(self, messages):
            if "接着" in messages[-1].content:
                assert [message.content for message in messages[-3:]] == [
                    "用一句话介绍图书馆",
                    "图书馆提供阅读空间。",
                    "接着说",
                ]
                return AIMessage(content="也可以借阅图书。")
            return AIMessage(content="图书馆提供阅读空间。")

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            owner, another = await signup(client), await signup(client)
            first = await submit(client, owner, "auto", "用一句话介绍图书馆", [])
            await execute_document_run({"chat_model": TextModel()}, first)
            assert (await fetch(client, owner, first))["result"]["agent"] == "text-assistant"
            second = await client.post(
                f"{BASE}/runs",
                headers=owner,
                json={
                    "request_key": str(uuid.uuid4()),
                    "mode": "auto",
                    "instruction": "接着说",
                    "parent_run_id": first,
                },
            )
            assert second.status_code == 202
            identifier = second.json()["id"]
            await execute_document_run({"chat_model": TextModel()}, identifier)
            thread = await client.get(f"{BASE}/runs/{identifier}/conversation", headers=owner)
            assert [turn["result"]["message"] for turn in thread.json()] == [
                "图书馆提供阅读空间。",
                "也可以借阅图书。",
            ]
            assert (
                await client.get(f"{BASE}/runs/{first}/conversation", headers=another)
            ).status_code == 404
            history = await client.get(f"{BASE}/conversations", headers=owner)
            assert len(history.json()) == 1
            summary = history.json()[0]
            assert (summary["id"], summary["run_id"], summary["title"]) == (
                first,
                identifier,
                "用一句话介绍图书馆",
            )
    finally:
        await close_arq_pool()


@pytest.mark.parametrize("repair_improves", [True, False])
async def test_document_delivery_repairs_and_rechecks_actual_pdf(monkeypatch, repair_improves):
    import json
    import shutil

    from app.engine.documents.pdf import open_pdf
    from app.modules.documents.tools import VisualIssue, VisualReview

    if not shutil.which("soffice") or not shutil.which("pdftoppm"):
        pytest.skip("requires LibreOffice and Poppler")

    class Reviewer:
        def __init__(self):
            self.calls = 0

        async def complete(self, *_args, images, **_kwargs):
            assert images and images[0].startswith(b"\x89PNG")
            self.calls += 1
            return VisualReview(
                issues=(
                    [VisualIssue(page=1, message="排版问题仍存在")]
                    if self.calls == 1 or not repair_improves
                    else []
                ),
            )

    reviewer = Reviewer()
    monkeypatch.setattr("app.modules.documents.tasks.StructuredChatClient", lambda **_: reviewer)
    monkeypatch.setattr("app.modules.documents.tasks.chat_api_key", lambda **_: "fixture")
    monkeypatch.setattr(
        "app.modules.documents.tasks.get_settings",
        lambda: SimpleNamespace(
            document_visual_review=True,
            document_pandoc="pandoc",
            preview_soffice="soffice",
            preview_pdftoppm="pdftoppm",
        ),
    )
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            owner = await signup(client)

            def decide(messages):
                if model.tools == {"read_document", "edit_document"}:
                    if not messages:
                        return call("read_document", {"file_id": first["file_id"]})
                    return call(
                        "edit_document",
                        {
                            "file_id": first["file_id"],
                            "expected_version": 1,
                            "operations": [
                                {"target_id": "p1", "old_text": "OLD", "new_text": "NEW"}
                            ],
                        },
                    )
                if not messages:
                    return call(
                        "create_document",
                        {
                            "content": {"blocks": [{"kind": "paragraph", "text": "OLD"}]},
                            "filename": "Report.docx",
                        },
                    )
                if len(messages) == 1:
                    first.update(json.loads(messages[0].content)["data"])
                    return call(
                        "convert_document",
                        {
                            "file_id": first["file_id"],
                            "target_format": "pdf",
                        },
                    )
                return AIMessage(content="已生成报告和 PDF。")

            first = {}
            model = Model(decide)
            identifier = await submit(client, owner, "create", "生成报告和 PDF。", [])
            await execute_document_run(
                {"chat_model": model, "chat_model_config": {"model": "gpt-5"}}, identifier
            )
            state = await fetch(client, owner, identifier)
            assert state["status"] == ("completed" if repair_improves else "partial"), state
            word, pdf = state["result"]["files"]
            assert word["version"] == (2 if repair_improves else 1)
            assert word["file_id"] == word["check"]["file_id"] == word["visual"]["file_id"]
            assert pdf["summary"]["from"] == word["file_id"]
            repairs = state["result"]["repairs"]
            assert len(repairs) == 1
            assert repairs[0]["status"] == ("accepted" if repair_improves else "rejected")
            content = await client.get(f"{BASE}/files/{pdf['file_id']}/download", headers=owner)
            assert ("NEW" if repair_improves else "OLD") in open_pdf(content.content).pages[
                0
            ].extract_text()
            if not repair_improves:
                assert any("排版问题仍存在" in item for item in state["result"]["issues"])
                assert repairs[0]["revised_file_id"] is None
            assert reviewer.calls == 3
    finally:
        await close_arq_pool()


async def test_template_catalog_pins_revision_and_isolates_users():
    from io import BytesIO

    from docx import Document

    def sample(font):
        document = Document()
        document.styles["Normal"].font.name = font
        output = BytesIO()
        document.save(output)
        return output.getvalue()

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            owner, other = await signup(client), await signup(client)

            async def upload_font(font):
                result = await client.post(
                    f"{BASE}/files", headers=owner, files={"file": ("style.docx", sample(font))}
                )
                assert result.status_code == 201
                return result.json()["id"]

            first, second = await upload_font("Arial"), await upload_font("Helvetica")
            result = await client.post(
                f"{BASE}/templates", headers=owner, json={"name": "Corporate", "file_id": first}
            )
            assert result.status_code == 201, result.text
            template = result.json()["template_id"]
            assert (await client.get(f"{BASE}/templates", headers=other)).json() == []
            revision = {"name": "Corporate", "file_id": second, "expected_version": 1}
            result = await client.post(
                f"{BASE}/templates/{template}/versions", headers=owner, json=revision
            )
            assert result.json()["version"] == 2
            assert (
                await client.post(
                    f"{BASE}/templates/{template}/versions", headers=owner, json=revision
                )
            ).status_code == 409
            request = {
                "request_key": str(uuid.uuid4()),
                "mode": "create",
                "instruction": "按模板制作报告",
                "save_destination": "workspace",
                "template_id": template,
                "template_version": 1,
            }
            assert (
                await client.post(f"{BASE}/runs", headers=other, json=request)
            ).status_code == 404
            result = await client.post(f"{BASE}/runs", headers=owner, json=request)
            assert result.status_code == 202
            identifier = result.json()["id"]
            assert result.json()["request"]["resolved_template_version"] == 1

            def decide(messages):
                if not messages:
                    return call(
                        "create_document",
                        {
                            "content": {"blocks": [{"kind": "paragraph", "text": "Report text"}]},
                            "filename": "report.docx",
                        },
                    )
                return AIMessage(content="已生成。")

            await execute_document_run({"chat_model": Model(decide)}, identifier)
            run = await fetch(client, owner, identifier)
            file_id = run["result"]["files"][0]["file_id"]
            result = await client.get(f"{BASE}/files/{file_id}/download", headers=owner)
            assert Document(BytesIO(result.content)).styles["Normal"].font.name == "Arial"
    finally:
        await close_arq_pool()


async def test_direct_operations_and_batch_are_idempotent_and_cancel_pending():
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            owner, other = await signup(client), await signup(client)
            _, input_id = await setup_document(client, owner)
            tools = await client.get(f"{BASE}/operations", headers=owner)
            assert tools.status_code == 200 and "read_document" in tools.json()
            read = {
                "request_key": str(uuid.uuid4()),
                "operation": "read_document",
                "arguments": {"file_id": input_id},
                "file_ids": [input_id],
            }
            assert (
                await client.post(f"{BASE}/operations", headers=other, json=read)
            ).status_code == 404
            direct = await client.post(f"{BASE}/operations", headers=owner, json=read)
            assert direct.status_code == 202
            direct_id = direct.json()["id"]
            await execute_document_run({}, direct_id)
            run = await fetch(client, owner, direct_id)
            assert run["status"] == "completed", run
            assert run["result"]["data"]["blocks"][0]["text"] == "第一版标题"
            assert (await client.post(f"{BASE}/operations", headers=owner, json=read)).json()[
                "id"
            ] == direct_id
            batch = {
                "request_key": str(uuid.uuid4()),
                "items": [
                    {**read, "request_key": str(uuid.uuid4())},
                    {
                        "request_key": str(uuid.uuid4()),
                        "mode": "read",
                        "instruction": "总结",
                        "file_ids": [input_id],
                    },
                ],
            }
            response = await client.post(f"{BASE}/batches", headers=owner, json=batch)
            assert response.status_code == 202, response.text
            body = response.json()
            batch_id = body["id"]
            assert (await client.post(f"{BASE}/batches", headers=owner, json=batch)).json()[
                "id"
            ] == batch_id
            assert (
                await client.post(
                    f"{BASE}/batches", headers=owner, json={**batch, "items": batch["items"][:1]}
                )
            ).status_code == 409
            assert (
                await client.get(f"{BASE}/batches/{batch_id}", headers=other)
            ).status_code == 404
            await execute_document_run({}, body["runs"][0]["id"])
            response = await client.post(f"{BASE}/batches/{batch_id}/cancel", headers=owner)
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["status"] == "partial"
            assert [item["status"] for item in result["runs"]] == ["completed", "cancelled"]
            assert [
                item["id"] for item in (await client.get(f"{BASE}/batches", headers=owner)).json()
            ] == [batch_id]
            assert (await client.get(f"{BASE}/batches", headers=other)).json() == []
            assert not (await client.get(f"{BASE}/conversations", headers=owner)).json()
    finally:
        await close_arq_pool()
