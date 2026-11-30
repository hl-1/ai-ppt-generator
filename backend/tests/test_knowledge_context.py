"""Real SQL permissions, version freezing, recovery and autonomous tool execution."""

import uuid

import pytest
from fastapi import HTTPException
from langchain_core.messages import AIMessage, ToolMessage
from sqlalchemy import select

from app.infrastructure.database.session import async_session_factory
from app.modules.documents.models import DocumentRun
from app.modules.knowledge.context import collect, get_public, operation, policy_for
from app.modules.knowledge.models import KnowledgeContext
from tests import test_knowledge
from tests.test_knowledge import BASE, ingest, space, user

client = test_knowledge.client


@pytest.fixture(autouse=True)
async def finish_test_owners():
    async with async_session_factory() as session:
        before = set(await session.scalars(select(DocumentRun.id)))
    yield
    async with async_session_factory() as session:
        for row in await session.scalars(
            select(DocumentRun).where(DocumentRun.status == "running")
        ):
            if row.id not in before:
                row.status = "cancelled"
        await session.commit()


class RetrievalModel:
    def __init__(self):
        self.calls = 0

    def bind_tools(self, tools):
        self.tools = {t.name for t in tools}
        return self

    async def ainvoke(self, messages, **kwargs):
        self.calls += 1
        if not any(isinstance(m, ToolMessage) for m in messages):
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "search_knowledge",
                        "args": {"query": "青禾预算", "limit": 5},
                        "id": uuid.uuid4().hex,
                    }
                ],
            )
        return AIMessage(content="已找到所需原文。")


async def setup(client):
    headers = await user(client)
    library = await space(client, headers)
    job, _ = await ingest(client, headers, library, "青禾预算为80万元，计划2026年12月20日上线。")
    response = await client.post(
        "/api/v1/documents/runs",
        headers=headers,
        json={
            "request_key": str(uuid.uuid4()),
            "mode": "auto",
            "instruction": "查询之前青禾预算",
            "file_ids": [],
            "knowledge": {"mode": "auto"},
        },
    )
    assert response.status_code == 202, response.text
    identifier = uuid.UUID(response.json()["id"])
    async with async_session_factory() as s:
        row = await s.get(DocumentRun, identifier)
        row.status = "running"
        uid = row.user_id
        await s.commit()
    return headers, library, job, identifier, uid


async def test_autonomous_search_is_durable_and_owner_scoped(client):
    headers, _, job, identifier, uid = await setup(client)
    model = RetrievalModel()
    data = await collect(uid, "document", identifier, "查询之前青禾预算", model)
    assert data["searches"] == 1
    assert data["evidence"][0]["ref"] == "K1"
    assert "80万元" in data["evidence"][0]["text"]
    before = model.calls
    replay = await collect(uid, "document", identifier, "查询之前青禾预算", model)
    assert replay["evidence"] == data["evidence"]
    assert model.calls == before
    other = await user(client)
    response = await client.get(BASE + f"/contexts/document/{identifier}", headers=other)
    assert response.status_code == 404
    response = await client.get(BASE + f"/contexts/document/{identifier}", headers=headers)
    assert response.json()["evidence"][0]["version_id"] == job["version_id"]


async def test_off_never_calls_model_and_has_no_evidence(client):
    _, _, _, identifier, uid = await setup(client)
    model = RetrievalModel()
    data = await collect(uid, "document", identifier, "只使用这次上传的文件", model)
    assert data["policy"] == "off"
    assert data["evidence"] == []
    assert model.calls == 0


async def test_fixed_version_and_revocation_rechecked(client):
    headers, library, job, identifier, uid = await setup(client)
    data = await collect(uid, "document", identifier, "查询之前青禾预算", RetrievalModel())
    await ingest(client, headers, library, "青禾预算已调整为90万元。", item_id=job["item_id"])
    value = await operation(uuid.UUID(data["id"]), uid, "search_knowledge", {"query": "青禾预算"})
    assert value["matches"][0]["version_id"] == job["version_id"]
    assert "80万元" in value["matches"][0]["text"]
    await client.delete(BASE + "/items/" + job["item_id"], headers=headers)
    public = await get_public(uid, "document", identifier)
    assert public["status"] == "unavailable"
    assert public["evidence"] == []
    with pytest.raises(HTTPException):
        await operation(uuid.UUID(data["id"]), uid, "search_knowledge", {"query": "预算80"})


async def test_limits_survive_retries_and_duplicate_queries_are_cached(client):
    _, _, _, identifier, uid = await setup(client)
    data = await collect(uid, "document", identifier, "之前青禾预算", RetrievalModel())
    cid = uuid.UUID(data["id"])
    for q in ["青禾预算2", "青禾预算3", "青禾预算4"]:
        await operation(cid, uid, "search_knowledge", {"query": q})
    public = await get_public(uid, "document", identifier)
    assert public["searches"] == 3
    value = await operation(cid, uid, "search_knowledge", {"query": "预算5"})
    assert "预算" in value["warnings"][0]
    async with async_session_factory() as s:
        count = len(
            list(
                await s.scalars(
                    select(KnowledgeContext).where(KnowledgeContext.owner_id == identifier)
                )
            )
        )
        assert count == 1


@pytest.mark.parametrize(
    ("text", "options", "mode"),
    [
        ("你好", None, "auto"),
        ("参考之前的项目", None, "required"),
        ("参考之前的项目", {"mode": "off"}, "off"),
        ("只使用本轮上传文件", {"mode": "required"}, "off"),
    ],
)
def test_explicit_user_scope_wins(text, options, mode):
    assert policy_for(text, options).mode == mode


async def test_default_chat_retrieves_and_publishes_real_citation(client):
    from app.modules.documents.tasks import execute_document_run

    headers, _, _, identifier, _ = await setup(client)
    async with async_session_factory() as session:
        row = await session.get(DocumentRun, identifier)
        row.status = "queued"
        await session.commit()

    class AnswerModel(RetrievalModel):
        async def ainvoke(self, messages, **kwargs):
            if "取材准备" in messages[0].content:
                return await super().ainvoke(messages, **kwargs)
            assert "80万元" in str([m.content for m in messages])
            return AIMessage(content="青禾预算为80万元。[K1]")

    await execute_document_run({"chat_model": AnswerModel()}, str(identifier))
    response = await client.get(f"/api/v1/documents/runs/{identifier}", headers=headers)
    assert response.json()["status"] == "completed", response.text
    assert "[K1]" in response.json()["result"]["message"]
    data = await client.get(BASE + f"/contexts/document/{identifier}", headers=headers)
    assert data.json()["cited_refs"] == ["K1"]


async def test_required_missing_evidence_stops_business_model(client):
    from app.modules.documents.tasks import execute_document_run

    headers = await user(client)
    response = await client.post(
        "/api/v1/documents/runs",
        headers=headers,
        json={
            "request_key": str(uuid.uuid4()),
            "mode": "auto",
            "file_ids": [],
            "instruction": "根据之前青禾资料回答预算",
            "knowledge": {"mode": "required"},
        },
    )
    model = RetrievalModel()
    await execute_document_run({"chat_model": model}, response.json()["id"])
    result = await client.get("/api/v1/documents/runs/" + response.json()["id"], headers=headers)
    assert result.json()["status"] == "failed"
    assert result.json()["result"]["code"] == "knowledge_required"
    assert model.calls == 0


@pytest.mark.parametrize("method", ["native", "codex-ppt"])
async def test_all_presentation_methods_share_fixed_project_sources(client, method):
    from app.modules.agents.service import source_snapshot
    from app.modules.knowledge.context import prepare_project
    from app.modules.outlines.inputs import project_input_signature
    from app.modules.projects.models import Project

    headers, _, job, _, _ = await setup(client)
    response = await client.post(
        "/api/v1/projects",
        headers=headers,
        json={
            "title": "之前青禾预算汇报",
            "generation_method": method,
        },
    )
    assert response.status_code == 201, response.text
    project_id = uuid.UUID(response.json()["id"])
    async with async_session_factory() as session:
        project = await session.get(Project, project_id)
        before = project_input_signature(project)
    model = RetrievalModel()
    first = await prepare_project(project_id, model)
    calls = model.calls
    replay = await prepare_project(project_id, model)
    assert replay["id"] == first["id"]
    assert model.calls == calls
    async with async_session_factory() as session:
        project = await session.get(Project, project_id)
        sources = source_snapshot(project)
        assert any(s.get("knowledge", {}).get("version_id") == job["version_id"] for s in sources)
        assert project_input_signature(project) == before
        assert len([s for s in project.sources if s.kind == "knowledge"]) == 1
    public = await client.get(BASE + f"/contexts/project/{project_id}", headers=headers)
    assert public.status_code == 200, public.text
    assert "80万元" in public.json()["evidence"][0]["text"]


async def test_conversation_inherits_document_bytes_and_replays(client):
    from app.engine.documents.word import Block, WordContent, create_word
    from app.modules.knowledge.context import evidence_files

    headers = await user(client)
    blob = create_word(
        WordContent(blocks=[Block(kind="paragraph", text="完整报告特有正文：杉木计划预算72万元。")])
    )
    file = await client.post(
        "/api/v1/documents/files",
        headers=headers,
        files={
            "file": ("杉木报告.docx", blob),
        },
    )
    assert file.status_code == 201, file.text
    first = await client.post(
        "/api/v1/documents/runs",
        headers=headers,
        json={
            "request_key": str(uuid.uuid4()),
            "mode": "auto",
            "instruction": "整理杉木报告",
            "file_ids": [file.json()["id"]],
        },
    )
    first_id = uuid.UUID(first.json()["id"])
    async with async_session_factory() as session:
        row = await session.get(DocumentRun, first_id)
        row.status = "completed"
        row.result = {"message": "已生成。", "files": [{"file_id": file.json()["id"]}]}
        conversation = row.request["workbench_conversation_id"]
        uid = row.user_id
        await session.commit()
    second = await client.post(
        "/api/v1/documents/runs",
        headers=headers,
        json={
            "request_key": str(uuid.uuid4()),
            "mode": "auto",
            "instruction": "把刚才的报告做成PPT",
            "file_ids": [],
            "workbench_conversation_id": conversation,
        },
    )
    identifier = uuid.UUID(second.json()["id"])
    data = await collect(uid, "document", identifier, "把刚才的报告做成PPT", RetrievalModel())
    assert "杉木计划预算72万元" in data["conversation_material"]
    assert str((await evidence_files(data, uid))[0].id) == file.json()["id"]
    replay = await collect(uid, "document", identifier, "把刚才的报告做成PPT", RetrievalModel())
    assert replay["conversation_material"] == data["conversation_material"]


async def test_spreadsheet_retrieval_grants_exact_original_not_just_excerpt(client):
    from io import BytesIO

    from openpyxl import Workbook

    from app.modules.documents.tools import Workspace
    from app.modules.knowledge.context import evidence_files
    from tests.test_knowledge_archive import finish

    headers = await user(client)
    book = Workbook()
    book.active.title = "松鹤销量"
    book.active.append(["松鹤序号", "销量"])
    for number in range(1, 136):
        book.active.append([number, number])
    stream = BytesIO()
    book.save(stream)
    file = await client.post(
        "/api/v1/documents/files",
        headers=headers,
        files={
            "file": ("松鹤销量.xlsx", stream.getvalue()),
        },
    )
    uid = uuid.UUID((await client.get("/api/v1/auth/me", headers=headers)).json()["id"])
    await finish(uid)
    response = await client.post(
        "/api/v1/documents/runs",
        headers=headers,
        json={
            "request_key": str(uuid.uuid4()),
            "mode": "auto",
            "instruction": "计算之前松鹤销量合计",
            "file_ids": [],
        },
    )
    identifier = uuid.UUID(response.json()["id"])

    class SheetModel(RetrievalModel):
        async def ainvoke(self, messages, **kwargs):
            response = await super().ainvoke(messages, **kwargs)
            for call in response.tool_calls:
                call["args"]["query"] = "松鹤销量"
            return response

    data = await collect(uid, "document", identifier, "计算之前松鹤销量合计", SheetModel())
    originals = await evidence_files(data, uid)
    assert [str(f.id) for f in originals] == [file.json()["id"]]
    work = Workspace(uid, identifier, "read", {f.id: f for f in originals}, None)
    offset, total, visited = 0, 0, 0
    while True:
        content = await work.read_document(originals[0].id, sheet_name="松鹤销量", offset=offset)
        for row in content["rows"]:
            for cell in row:
                if cell["cell"].startswith("B") and isinstance(cell["value"], int):
                    total += cell["value"]
                    visited += 1
        if content["next_offset"] is None:
            break
        offset = content["next_offset"]
    assert visited == 135 and total == sum(range(1, 136))


async def test_file_archive_keeps_fixed_knowledge_lineage(client):
    from app.modules.documents.models import DocumentFile
    from app.modules.knowledge.models import KnowledgeIngestEvent

    _, _, job, identifier, uid = await setup(client)
    data = await collect(uid, "document", identifier, "查询之前青禾预算", RetrievalModel())
    key = uuid.uuid4()
    async with async_session_factory() as session:
        run = await session.get(DocumentRun, identifier)
        run.status = "completed"
        run.result = {"knowledge_context_id": data["id"], "files": [{"file_id": str(key)}]}
        session.add(
            DocumentFile(
                id=key,
                root_id=key,
                user_id=uid,
                run_id=identifier,
                version=1,
                filename="结果.txt",
                format="txt",
                size=8,
            )
        )
        await session.commit()
        events = list(
            await session.scalars(
                select(KnowledgeIngestEvent).where(
                    KnowledgeIngestEvent.payload["file_id"].astext == str(key),
                )
            )
        )
        refs = events[-1].payload["source"]["lineage"]
        assert any(
            r.get("version_id") == job["version_id"] and r["kind"] == "knowledge_version"
            for r in refs
        )


async def test_retrieval_model_failure_is_visible_and_required_cannot_continue(client):
    from app.engine.documents.common import DocumentError
    from app.modules.knowledge.context import require_material

    _, _, _, identifier, uid = await setup(client)

    class BrokenModel(RetrievalModel):
        async def ainvoke(self, messages, **kwargs):
            raise TimeoutError()

    data = await collect(uid, "document", identifier, "查询之前青禾预算", BrokenModel())
    assert any("暂不可用" in warning for warning in data["warnings"])
    with pytest.raises(DocumentError, match="历史依据"):
        require_material(data)


async def test_preparation_uses_shared_activity_without_exposing_observations(client):
    _, _, _, identifier, uid = await setup(client)
    events = []

    async def emit(kind, data):
        events.append({"type": kind, **data})

    class ReadModel(RetrievalModel):
        async def ainvoke(self, messages, **kwargs):
            import json

            observations = [m for m in messages if isinstance(m, ToolMessage)]
            if len(observations) == 1:
                hit = json.loads(observations[0].content)["matches"][0]
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "read_knowledge",
                            "id": "read-original",
                            "args": {"version_id": hit["version_id"], "node_id": hit["node_id"]},
                        }
                    ],
                )
            return await super().ainvoke(messages, **kwargs)

    model = ReadModel()
    data = await collect(uid, "document", identifier, "查询之前青禾预算", model, emit=emit)
    assert data["reads"] == 1 and data["original_reads"]
    assert [e["tool"] for e in events if e["type"] == "tool_started"] == [
        "search_knowledge",
        "read_knowledge",
    ]
    for start in [e for e in events if e["type"].endswith("_started")]:
        end = next(
            e
            for e in events
            if e["type"] == start["type"].replace("started", "completed")
            and e["call_id"] == start["call_id"]
        )
        assert end["ok"] is True
    assert all(not {"query", "text", "evidence", "version_id"}.intersection(e) for e in events)
    before = len(events)
    replay = await collect(uid, "document", identifier, "查询之前青禾预算", model, emit=emit)
    assert replay["original_reads"] == data["original_reads"]
    assert len(events) == before  # Cached preparation does not invent new executions.


async def test_long_read_returns_cursor_even_after_previous_character_allowance(client):
    _, _, job, identifier, uid = await setup(client)
    data = await collect(uid, "document", identifier, "查询之前青禾预算", RetrievalModel())
    cid = uuid.UUID(data["id"])
    async with async_session_factory() as session:
        row = await session.get(KnowledgeContext, cid)
        row.state = {**row.state, "read_characters": 23999}
        await session.commit()
    value = await operation(cid, uid, "read_knowledge", {"version_id": job["version_id"]})
    assert value["nodes"]
    assert not any("超过本任务上下文预算" in warning for warning in value.get("warnings", []))


async def test_preparation_timeout_recovers_and_shares_final_answer_budget(client):
    from app.modules.documents.tasks import execute_document_run

    headers, _, _, identifier, _ = await setup(client)
    async with async_session_factory() as session:
        row = await session.get(DocumentRun, identifier)
        row.status = "queued"
        await session.commit()

    class RecoveringModel(RetrievalModel):
        attempts = 0

        async def ainvoke(self, messages, **kwargs):
            if "取材准备" in messages[0].content:
                self.attempts += 1
                if self.attempts == 1:
                    raise TimeoutError("private error body")
                return await super().ainvoke(messages, **kwargs)
            return AIMessage(content="青禾预算为80万元。")

    await execute_document_run({"chat_model": RecoveringModel()}, str(identifier))
    response = await client.get(f"/api/v1/documents/runs/{identifier}", headers=headers)
    run = response.json()
    assert run["status"] == "completed", run["result"]
    events = run["events"]
    assert any(e["type"] == "model_completed" and e.get("code") == "model_timeout" for e in events)
    assert any(e["type"] == "recovery_completed" for e in events)
    budget = run["result"]["execution_budget"]
    assert budget["usage"]["model_calls"] == len(
        [e for e in events if e["type"] == "model_started"]
    )
    assert budget["stage_usage"]["preparation"]["model_calls"] == 3
    assert budget["stage_usage"]["answer"]["model_calls"] == 1
    assert budget["usage"]["tool_calls"] == 1
    assert "private error body" not in str(events)


async def test_local_read_continues_only_after_completion_and_only_once(client, monkeypatch):
    from app.modules.documents import router
    from app.modules.documents.local_agent import continue_read_analysis, is_local_request

    headers = await user(client)
    response = await client.post(
        "/api/v1/documents/runs",
        headers=headers,
        json={
            "request_key": str(uuid.uuid4()),
            "mode": "auto",
            "file_ids": [],
            "instruction": "读取 /reports/分析报告.docx 并总结内容",
            "knowledge": {"mode": "off"},
        },
    )
    identifier = uuid.UUID(response.json()["id"])
    file_id = str(uuid.uuid4())
    async with async_session_factory() as session:
        row = await session.get(DocumentRun, identifier)
        row.status = "waiting_user"
        row.result = {"files": [{"file_id": file_id}], "local_action": {"operation": "read"}}
        uid, request = row.user_id, row.request
        await session.commit()
    dispatched = []

    async def enqueue(queue, key):
        dispatched.append(key)

    monkeypatch.setattr(router, "enqueue", enqueue)
    await continue_read_analysis(identifier, uid, request)
    async with async_session_factory() as session:
        row = await session.get(DocumentRun, identifier)
        assert not row.result.get("continuation_run_id")
        row.status = "completed"
        await session.commit()
    await continue_read_analysis(
        identifier, uid, {**request, "instruction": "读取 /reports/分析报告.docx"}
    )
    assert not dispatched  # The filename itself must not trigger analysis.
    await continue_read_analysis(identifier, uid, request)
    await continue_read_analysis(identifier, uid, request)
    assert len(dispatched) == 1
    async with async_session_factory() as session:
        child = await session.get(DocumentRun, dispatched[0])
        assert child.request["file_ids"] == [file_id]
        assert child.request["knowledge"] == {"mode": "off", "scope": None}
        assert child.request["workbench_conversation_id"] == request["workbench_conversation_id"]
        assert not is_local_request(child.request)


async def test_revoked_evidence_hidden_in_batch_and_inherited_context(client):
    headers, _, job, identifier, uid = await setup(client)
    first = await collect(uid, "document", identifier, "查询之前青禾预算", RetrievalModel())
    async with async_session_factory() as session:
        row = await session.get(DocumentRun, identifier)
        row.status = "completed"
        row.result = {"message": "青禾预算为80万元。", "knowledge_context_id": first["id"]}
        conversation = row.request["workbench_conversation_id"]
        await session.commit()
    batch = await client.post(
        "/api/v1/documents/batches",
        headers=headers,
        json={
            "request_key": str(uuid.uuid4()),
            "workbench_conversation_id": conversation,
            "items": [
                {
                    "request_key": str(uuid.uuid4()),
                    "mode": "auto",
                    "instruction": "继续总结刚才的答复",
                    "file_ids": [],
                    "workbench_conversation_id": conversation,
                }
            ],
        },
    )
    assert batch.status_code == 202, batch.text
    next_id = uuid.UUID(batch.json()["runs"][0]["id"])
    second = await collect(uid, "document", next_id, "继续总结刚才的答复", RetrievalModel())
    assert "80万元" in second["conversation_material"]
    async with async_session_factory() as session:
        row = await session.get(DocumentRun, next_id)
        row.status = "completed"
        row.result = {"message": "青禾预算为80万元。", "knowledge_context_id": second["id"]}
        await session.commit()
    await client.delete(BASE + "/items/" + job["item_id"], headers=headers)
    assert (await get_public(uid, "document", next_id))["status"] == "unavailable"
    value = await client.get("/api/v1/documents/batches/" + batch.json()["id"], headers=headers)
    assert value.status_code == 200, value.text
    assert (
        "80万元" not in value.text
        and value.json()["runs"][0]["result"]["code"] == "knowledge_unavailable"
    )
    from app.modules.documents.tasks import execute_document_run

    class TextModel:
        async def ainvoke(self, messages, **kwargs):
            assert all("80万元" not in str(message.content) for message in messages)
            return AIMessage(content="你好。")

    followup = await client.post(
        "/api/v1/documents/runs",
        headers=headers,
        json={
            "request_key": str(uuid.uuid4()),
            "mode": "auto",
            "instruction": "你好",
            "file_ids": [],
            "parent_run_id": str(identifier),
        },
    )
    assert followup.status_code == 202, followup.text
    await execute_document_run({"chat_model": TextModel()}, followup.json()["id"])
    fresh = await client.get("/api/v1/documents/runs/" + followup.json()["id"], headers=headers)
    assert fresh.json()["status"] == "completed", fresh.text


async def test_business_tool_loop_keeps_common_tools_after_dynamic_skill_reload(client):
    from types import SimpleNamespace

    from langchain_core.messages import HumanMessage, SystemMessage

    from app.modules.agents.runtime import ExecutionContext, execution_context, tool_loop
    from app.modules.knowledge.context import GUIDANCE

    _, _, _, identifier, uid = await setup(client)
    data = await collect(uid, "document", identifier, "查询之前青禾预算", RetrievalModel())
    skill = SimpleNamespace(tools=[])
    context = ExecutionContext(
        skill=skill,
        state={
            "knowledge_context_id": data["id"],
            "knowledge_user_id": str(uid),
        },
    )

    class BusinessModel(RetrievalModel):
        def bind_tools(self, tools):
            assert {t.name for t in tools} == {"search_knowledge", "read_knowledge"}
            return self

        async def ainvoke(self, messages, **kwargs):
            assert "业务角色指令" in messages[0].content and GUIDANCE in messages[0].content
            return await super().ainvoke(messages, **kwargs)

    token = execution_context.set(context)
    try:
        result = await tool_loop(
            model=BusinessModel(),
            tools=[],
            tools_provider=lambda: [],
            skill=skill,
            messages=[SystemMessage(content="业务角色指令"), HumanMessage(content="查询青禾预算")],
            snapshot=lambda: {},
            restore=lambda _: None,
        )
    finally:
        execution_context.reset(token)
    assert result == "completed" and context.usage["tool_calls"] == 1
