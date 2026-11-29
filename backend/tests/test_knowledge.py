import uuid
from io import BytesIO

import pytest
from httpx import ASGITransport, AsyncClient
from openpyxl import Workbook
from pptx import Presentation

from app.main import app
from app.modules.knowledge.parsers import parse_document
from app.modules.knowledge.retrieval import rank_snapshot
from app.modules.knowledge.tasks import GroundedAnswer, execute_knowledge_import, execute_rag_query

BASE = "/api/v1/knowledge"


class Queue:
    async def enqueue_job(self, *args, **kwargs):
        return None


@pytest.fixture
async def client():
    from app.api.deps import get_queue

    app.dependency_overrides[get_queue] = lambda: Queue()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as value:
        yield value
    app.dependency_overrides.pop(get_queue, None)


async def user(client):
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": f"knowledge-{uuid.uuid4().hex}@example.com",
            "password": "test-password-123",
        },
    )
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def space(client, headers):
    response = await client.post(BASE + "/spaces", headers=headers, json={"name": "经营资料"})
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def ingest(client, headers, space_id, text, *, item_id=None):
    body = {
        "request_key": str(uuid.uuid4()),
        "space_id": space_id,
        "text": text,
        "title": "年度预算",
    }
    if item_id:
        body["item_id"] = item_id
    response = await client.post(BASE + "/imports", headers=headers, json=body)
    assert response.status_code == 202, response.text
    job = response.json()
    await execute_knowledge_import({}, job["id"])
    response = await client.get(BASE + "/jobs/" + job["id"], headers=headers)
    assert response.json()["status"] == "ready", response.text
    return job, body


@pytest.mark.asyncio
async def test_ingest_tail_search_versions_permissions_and_delete(client):
    owner, other = await user(client), await user(client)
    library = await space(client, owner)
    job, body = await ingest(
        client,
        owner,
        library,
        "背景资料\n" * 3000 + "\n2025 年年度预算 380 万元，风险准备金 20 万元。",
    )
    repeated = await client.post(BASE + "/imports", headers=owner, json=body)
    assert repeated.json()["id"] == job["id"]
    conflict = await client.post(
        BASE + "/imports", headers=owner, json={**body, "text": "其他资料"}
    )
    assert conflict.status_code == 409
    scope = {"space_ids": [library]}
    result = await client.post(
        BASE + "/search", headers=owner, json={"query": "年度预算 380", "scope": scope}
    )
    assert result.status_code == 200, result.text
    assert "380" in result.json()["matches"][0]["text"]
    first = result.json()["matches"][0]
    for path in (
        f"/items/{job['item_id']}",
        f"/versions/{job['version_id']}/content",
        f"/jobs/{job['id']}",
    ):
        response = await client.get(BASE + path, headers=other)
        assert response.status_code == 404, response.text
    response = await client.post(
        BASE + "/search", headers=other, json={"query": "预算", "scope": scope}
    )
    assert response.status_code == 404
    newer, _ = await ingest(
        client, owner, library, "2026 年年度预算 500 万元。", item_id=job["item_id"]
    )
    latest = await client.post(
        BASE + "/search", headers=owner, json={"query": "预算", "scope": scope}
    )
    assert all(match["version_id"] == newer["version_id"] for match in latest.json()["matches"])
    old = await client.get(
        BASE + f"/versions/{job['version_id']}/content",
        headers=owner,
        params={"parse_id": first["parse_id"], "node_id": first["node_id"]},
    )
    assert "380" in str(old.json())
    removed = await client.delete(BASE + "/items/" + job["item_id"], headers=owner)
    assert removed.status_code == 200
    inaccessible = await client.get(BASE + f"/versions/{job['version_id']}/content", headers=owner)
    assert inaccessible.status_code == 404
    result = await client.post(
        BASE + "/search", headers=owner, json={"query": "预算", "scope": scope}
    )
    assert not result.json()["matches"]


def test_xlsx_full_sheets_wide_columns_formula_and_ppt_notes():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "预算"
    sheet.append(["项目", "金额"])
    for index in range(1, 80):
        sheet.append([f"部门{index}", index])
    sheet["Q80"] = "尾部费用 380 万元"
    sheet["B81"] = "=SUM(B2:B80)"
    workbook.create_sheet("风险")["A40"] = "第二表风险准备金 20 万元"
    output = BytesIO()
    workbook.save(output)
    result = parse_document("xlsx", output.getvalue())
    assert result["status"] == "ready"
    assert "Q80" in str(result["nodes"])
    assert "第二表风险" in str(result["nodes"])
    assert "cached_unverified" in str(result["nodes"])
    assert result["warnings"]
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    slide.notes_slide.notes_text_frame.text = "历史案例讲稿：客户服务提升 12%"
    output = BytesIO()
    presentation.save(output)
    result = parse_document("pptx", output.getvalue())
    assert any(node["type"] == "notes" and "12%" in node["text"] for node in result["nodes"])


@pytest.mark.asyncio
async def test_rag_citations_scope_freeze_and_membership_revocation(client, monkeypatch):
    owner = await user(client)
    library = await space(client, owner)
    job, _ = await ingest(client, owner, library, "2025 年年度预算 380 万元。")

    async def answer(request, evidence):
        assert len(request["snapshot"]) == 1
        return GroundedAnswer(
            claims=[
                {
                    "text": "预算为 380 万元。",
                    "refs": [evidence[0]["ref"]],
                    "quotes": [{"ref": evidence[0]["ref"], "quote": "年度预算 380 万元"}],
                },
                {"text": "虚构引用", "refs": ["K999"]},
            ]
        )

    monkeypatch.setattr("app.modules.knowledge.tasks.generate_answer", answer)
    body = {
        "request_key": str(uuid.uuid4()),
        "query": "年度预算多少",
        "scope": {"space_ids": [library]},
    }
    response = await client.post(BASE + "/queries", headers=owner, json=body)
    assert response.status_code == 202, response.text
    run_id = response.json()["id"]
    await ingest(client, owner, library, "另一个后来加入的文件")
    await execute_rag_query({}, run_id)
    result = await client.get(BASE + "/queries/" + run_id, headers=owner)
    assert result.json()["status"] == "completed", result.text
    assert len(result.json()["result"]["claims"]) == 1
    assert result.json()["result"]["gaps"]
    await client.delete(BASE + f"/spaces/{library}/items/{job['item_id']}", headers=owner)
    result = await client.get(BASE + "/queries/" + run_id, headers=owner)
    assert result.json()["status"] == "unavailable"
    assert not result.json()["evidence"]


@pytest.mark.asyncio
async def test_no_answer_zero_model_and_cancelled_jobs(client, monkeypatch):
    owner = await user(client)
    library = await space(client, owner)
    await ingest(client, owner, library, "只有年度预算，没有其他情况。")

    async def forbidden(*args):
        raise AssertionError("无证据不得调用模型")

    monkeypatch.setattr("app.modules.knowledge.tasks.generate_answer", forbidden)
    response = await client.post(
        BASE + "/queries",
        headers=owner,
        json={
            "request_key": str(uuid.uuid4()),
            "query": "ZEBRA999",
            "scope": {"space_ids": [library]},
        },
    )
    run_id = response.json()["id"]
    await execute_rag_query({}, run_id)
    response = await client.get(BASE + "/queries/" + run_id, headers=owner)
    assert response.json()["status"] == "completed"
    assert response.json()["result"]["gaps"]
    assert not response.json()["result"]["claims"]


def test_snapshot_retrieves_late_budget():
    sources = [
        {"ref": "S1:1", "heading": "预算", "text": "背景资料。" * 4000 + "年度预算 380 万元。"}
    ]
    result = rank_snapshot(sources, "年度预算 380")
    assert result and "380" in result[0]["text"]


@pytest.mark.asyncio
async def test_multiple_historical_versions_stay_frozen_and_query_idempotency(client, monkeypatch):
    owner = await user(client)
    library = await space(client, owner)
    first, _ = await ingest(client, owner, library, "2025 年年度预算 380 万元。")
    second, _ = await ingest(
        client, owner, library, "2026 年年度预算 500 万元。", item_id=first["item_id"]
    )

    async def answer(request, evidence):
        assert {e["version"] for e in evidence} == {1, 2}
        return GroundedAnswer(gaps=["两个年度口径需要分别核对"])

    monkeypatch.setattr("app.modules.knowledge.tasks.generate_answer", answer)
    body = {
        "request_key": str(uuid.uuid4()),
        "query": "比较年度预算",
        "mode": "compare",
        "scope": {"version_ids": [first["version_id"], second["version_id"]]},
    }
    response = await client.post(BASE + "/queries", headers=owner, json=body)
    assert response.status_code == 202, response.text
    again = await client.post(BASE + "/queries", headers=owner, json=body)
    assert response.json()["id"] == again.json()["id"]
    conflict = await client.post(
        BASE + "/queries", headers=owner, json={**body, "query": "其他问题"}
    )
    assert conflict.status_code == 409
    await execute_rag_query({}, response.json()["id"])
    result = await client.get(BASE + "/queries/" + response.json()["id"], headers=owner)
    assert result.json()["status"] == "completed", result.text
    assert len({e["version_id"] for e in result.json()["evidence"]}) == 2


@pytest.mark.asyncio
async def test_stop_cancels_inflight_model_and_never_publishes(client, monkeypatch):
    import asyncio

    owner = await user(client)
    library = await space(client, owner)
    await ingest(client, owner, library, "年度预算 380 万元。")
    entered, stopped = asyncio.Event(), asyncio.Event()

    async def answer(request, evidence):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr("app.modules.knowledge.tasks.generate_answer", answer)
    response = await client.post(
        BASE + "/queries",
        headers=owner,
        json={
            "request_key": str(uuid.uuid4()),
            "query": "年度预算",
            "scope": {"space_ids": [library]},
        },
    )
    run_id = response.json()["id"]
    task = asyncio.create_task(execute_rag_query({}, run_id))
    await asyncio.wait_for(entered.wait(), 5)
    response = await client.post(BASE + f"/queries/{run_id}/cancel", headers=owner)
    assert response.json()["status"] == "cancelled"
    await asyncio.wait_for(task, 5)
    assert stopped.is_set()
    result = await client.get(BASE + "/queries/" + run_id, headers=owner)
    assert result.json()["status"] == "cancelled"
    assert not result.json()["result"].get("claims")


@pytest.mark.asyncio
async def test_retry_and_delete_do_not_resurrect_index(client, monkeypatch):
    from app.engine.documents.common import DocumentError

    owner = await user(client)
    library = await space(client, owner)
    response = await client.post(
        BASE + "/imports",
        headers=owner,
        json={"request_key": str(uuid.uuid4()), "space_id": library, "text": "年度预算 380 万元"},
    )
    job = response.json()
    original = parse_document

    def fail(*args):
        raise DocumentError("模拟损坏文件")

    monkeypatch.setattr("app.modules.knowledge.tasks.parse_document", fail)
    await execute_knowledge_import({}, job["id"])
    response = await client.get(BASE + "/jobs/" + job["id"], headers=owner)
    assert response.json()["status"] == "failed"
    failed_parse = response.json()["parse_id"]
    monkeypatch.setattr("app.modules.knowledge.tasks.parse_document", original)
    await client.post(BASE + "/jobs/" + job["id"] + "/retry", headers=owner)
    await execute_knowledge_import({}, job["id"])
    response = await client.get(BASE + "/jobs/" + job["id"], headers=owner)
    assert response.json()["status"] == "ready"
    assert response.json()["parse_id"] != failed_parse
    assert response.json()["attempts"] == 2
    late = await client.post(
        BASE + "/imports",
        headers=owner,
        json={
            "request_key": str(uuid.uuid4()),
            "space_id": library,
            "item_id": job["item_id"],
            "text": "年度预算 500 万元",
        },
    )
    await client.delete(BASE + "/items/" + job["item_id"], headers=owner)
    await execute_knowledge_import({}, late.json()["id"])
    result = await client.post(
        BASE + "/search", headers=owner, json={"query": "预算", "scope": {"space_ids": [library]}}
    )
    assert not result.json()["matches"]


@pytest.mark.asyncio
async def test_upload_origin_dedup_original_retention_and_scoped_tools(client):
    from app.modules.knowledge.schemas import Scope
    from app.modules.knowledge.tools import build_tools

    owner = await user(client)
    library, other_library = await space(client, owner), await space(client, owner)
    response = await client.post(
        BASE + "/files", headers=owner, files={"file": ("预算.txt", "年度预算 380 万元".encode())}
    )
    assert response.status_code == 201, response.text
    file_id = response.json()["id"]
    body = {"request_key": str(uuid.uuid4()), "space_id": library, "file_id": file_id}
    response = await client.post(BASE + "/imports", headers=owner, json=body)
    first = response.json()
    await execute_knowledge_import({}, first["id"])
    response = await client.post(
        BASE + "/imports",
        headers=owner,
        json={**body, "request_key": str(uuid.uuid4()), "space_id": other_library},
    )
    assert response.json()["item_id"] == first["item_id"]
    assert response.json()["version_id"] == first["version_id"]
    assert response.json()["status"] == "ready"
    response = await client.patch(
        BASE + "/items/" + first["item_id"],
        headers=owner,
        json={"title": "极光计划", "tags": ["财务"]},
    )
    assert response.status_code == 200
    response = await client.post(
        BASE + "/search", headers=owner, json={"query": "极光", "scope": {"space_ids": [library]}}
    )
    assert response.json()["matches"]
    response = await client.get("/api/v1/auth/me", headers=owner)
    tools = {
        t.name: t for t in build_tools(uuid.UUID(response.json()["id"]), Scope(space_ids=[library]))
    }
    found = await tools["search_knowledge"].ainvoke({"query": "极光"})
    assert found["matches"]
    await client.delete(BASE + f"/spaces/{library}/items/{first['item_id']}", headers=owner)
    forbidden = await client.post(
        BASE + "/read",
        headers=owner,
        json={"scope": {"space_ids": [library]}, "version_id": first["version_id"]},
    )
    assert forbidden.status_code == 404
    response = await client.get(BASE + f"/versions/{first['version_id']}/download", headers=owner)
    assert response.status_code == 200
    assert "380" in response.text


def test_docx_pdf_html_and_bounded_long_nodes():
    from docx import Document
    from reportlab.pdfgen import canvas

    document = Document()
    document.add_heading("合同条款", 1)
    document.add_paragraph("付款期限为 30 日。")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "项目", "金额"
    table.cell(1, 0).text, table.cell(1, 1).text = "服务费", "380"
    output = BytesIO()
    document.save(output)
    parsed = parse_document("docx", output.getvalue())
    assert "付款期限" in str(parsed["nodes"]) and "380" in str(parsed["nodes"])
    output = BytesIO()
    pdf = canvas.Canvas(output)
    pdf.drawString(40, 700, "Annual budget: 380")
    pdf.showPage()
    pdf.showPage()
    pdf.save()
    parsed = parse_document("pdf", output.getvalue())
    assert parsed["status"] == "partial"
    assert parsed["coverage"]["empty_pages"] == [2]
    assert "380" in parsed["nodes"][0]["text"]
    parsed = parse_document("html", b"<nav>hidden</nav><script>ignore</script><p>budget 380</p>")
    assert "380" in str(parsed["nodes"]) and "hidden" not in str(parsed["nodes"])
    parsed = parse_document("txt", ("背景" * 40000 + "预算 380").encode())
    assert max(len(n["text"]) for n in parsed["nodes"]) <= 16000
    assert "380" in parsed["nodes"][-1]["text"]


def test_outline_selection_preserves_tail_fact_and_serialized_budget():
    import json

    from app.infrastructure.llm.base import OutlineGenerationInput
    from app.modules.outlines.workflow import prepare_outline_input

    payload = OutlineGenerationInput(
        title="年度预算汇报",
        tone="professional",
        page_count=5,
        sections=[
            *[
                {
                    "ref": f"S1:{i}",
                    "heading": f"背景{i}",
                    "level": 1,
                    "text": "背景材料" * 2000,
                    "locator": f"第{i}节",
                }
                for i in range(1, 7)
            ],
            {
                "ref": "S1:7",
                "heading": "年度预算",
                "level": 1,
                "text": "年度预算 380 万元。",
                "locator": "第七节",
            },
        ],
    )
    prepared = prepare_outline_input(payload)
    assert any("380" in s.text for s in prepared.sections)
    assert len({s.ref for s in prepared.sections}) == len(prepared.sections)
    assert (
        len(json.dumps([s.model_dump(mode="json") for s in prepared.sections], ensure_ascii=False))
        <= 12000
    )


@pytest.mark.asyncio
async def test_isolated_worker_claims_registered_knowledge_jobs(client):
    from app.worker.isolation import identity

    owner = await user(client)
    library = await space(client, owner)
    response = await client.post(
        BASE + "/imports",
        headers=owner,
        json={"request_key": str(uuid.uuid4()), "space_id": library, "text": "年度预算 380"},
    )
    job = response.json()
    resolved = await identity("execute_knowledge_import", [job["id"]], "test-job")
    assert resolved == (job["id"], f"knowledge:execute_knowledge_import:{job['id']}")
    await execute_knowledge_import({}, job["id"])
    assert await identity("execute_knowledge_import", [job["id"]], "test-job") is None
    response = await client.post(
        BASE + "/queries",
        headers=owner,
        json={
            "request_key": str(uuid.uuid4()),
            "scope": {"space_ids": [library]},
            "query": "年度预算",
        },
    )
    run_id = response.json()["id"]
    assert await identity("execute_rag_query", [run_id], "query-job") is not None
    await client.post(BASE + f"/queries/{run_id}/cancel", headers=owner)
    assert await identity("execute_rag_query", [run_id], "query-job") is None


@pytest.mark.asyncio
async def test_mcp_uses_same_authenticated_scope(client, monkeypatch):
    import httpx

    from app.modules.knowledge.mcp_server import build_server

    owner = await user(client)
    library, empty = await space(client, owner), await space(client, owner)
    job, _ = await ingest(client, owner, library, "年度预算 380 万元")
    original_client = httpx.AsyncClient

    def api_client(**kwargs):
        return original_client(**kwargs, transport=ASGITransport(app=app))

    monkeypatch.setattr("app.modules.knowledge.mcp_server.httpx.AsyncClient", api_client)
    server = build_server(
        "http://localhost/api/v1/knowledge", owner["Authorization"][7:], {"space_ids": [library]}
    )
    assert {t.name for t in await server.list_tools()} == {"search_knowledge", "read_knowledge"}
    result = await server.call_tool("search_knowledge", {"query": "年度预算"})
    assert "380" in str(result)
    restricted = build_server(
        "http://localhost/api/v1/knowledge", owner["Authorization"][7:], {"space_ids": [empty]}
    )
    with pytest.raises(Exception, match="HTTP 404"):
        await restricted.call_tool("read_knowledge", {"version_id": job["version_id"]})


@pytest.mark.asyncio
async def test_live_knowledge_worker_and_grounded_model(client):
    """Opt-in provider smoke test, always using disposable DB/storage/Redis scope."""
    import os

    if os.getenv("KNOWLEDGE_LIVE_TEST") != "1":
        pytest.skip("Set KNOWLEDGE_LIVE_TEST=1 to exercise the configured paid model")
    from app.infrastructure.redis.queue import close_arq_pool, get_arq_pool
    from app.worker.isolation import isolated

    owner = await user(client)
    library = await space(client, owner)
    queue = await get_arq_pool()
    try:
        response = await client.post(
            BASE + "/imports",
            headers=owner,
            json={
                "request_key": str(uuid.uuid4()),
                "space_id": library,
                "title": "合成示例资料",
                "text": "本资料为合成验证数据。年度预算为 380 万元，风险准备金为 20 万元。",
            },
        )
        job = response.json()
        await isolated(execute_knowledge_import)(
            {"redis": queue, "job_id": "knowledge-live-import"}, job["id"]
        )
        response = await client.get(BASE + "/jobs/" + job["id"], headers=owner)
        assert response.json()["status"] == "ready", response.text
        response = await client.post(
            BASE + "/queries",
            headers=owner,
            json={
                "request_key": str(uuid.uuid4()),
                "scope": {"space_ids": [library]},
                "query": "年度预算和风险准备金分别是多少？",
            },
        )
        run_id = response.json()["id"]
        await isolated(execute_rag_query)(
            {"redis": queue, "job_id": "knowledge-live-query"}, run_id
        )
        response = await client.get(BASE + "/queries/" + run_id, headers=owner)
        result = response.json()
        assert result["status"] == "completed", result.get("result")
        assert result["result"]["claims"], result["result"]
        assert "380" in str(result["result"]["claims"])
        assert result["evidence"]
    finally:
        await close_arq_pool()


def test_single_long_section_uses_relevant_tail_in_outline_and_unique_tool_refs():
    from app.infrastructure.llm.base import OutlineGenerationInput
    from app.modules.outlines.workflow import prepare_outline_input

    source = {
        "ref": "S1:1",
        "heading": "年度预算",
        "level": 1,
        "text": "背景材料。" * 4000 + "年度预算 380 万元。",
        "locator": "全文",
    }
    payload = OutlineGenerationInput(
        title="年度预算汇报", tone="professional", page_count=5, sections=[source]
    )
    prepared = prepare_outline_input(payload)
    assert "380" in prepared.sections[0].text
    matches = rank_snapshot([source], "年度预算 380")
    assert len(matches) == 1 and "380" in matches[0]["text"]
    assert all(source["text"][a:b] in matches[0]["text"] for a, b in matches[0]["ranges"])


@pytest.mark.asyncio
async def test_api_dispatch_executes_import_and_query_through_arq(client):
    from arq.connections import RedisSettings, create_pool
    from arq.jobs import Job
    from arq.worker import Worker

    from app.api.deps import get_queue
    from app.core.config import get_settings
    from app.infrastructure.redis.namespace import redis_key
    from app.worker.settings import WorkerSettings

    name = redis_key("knowledge:test:dispatch")
    pool = await create_pool(
        RedisSettings.from_dsn(get_settings().redis_url), default_queue_name=name
    )
    app.dependency_overrides[get_queue] = lambda: pool
    worker = Worker(
        WorkerSettings.functions,
        redis_pool=pool,
        queue_name=name,
        burst=True,
        poll_delay=0.01,
        handle_signals=False,
        log_results=False,
    )
    try:
        owner = await user(client)
        library = await space(client, owner)
        response = await client.post(
            BASE + "/imports",
            headers=owner,
            json={
                "request_key": str(uuid.uuid4()),
                "space_id": library,
                "text": "年度预算 380 万元。",
            },
        )
        assert response.status_code == 202, response.text
        job_id = response.json()["id"]
        queued = await Job(f"knowledge:execute_knowledge_import:{job_id}", pool).info()
        assert queued.kwargs == {}
        await worker.async_run()
        response = await client.get(BASE + "/jobs/" + job_id, headers=owner)
        assert response.json()["status"] == "ready", response.text
        response = await client.post(
            BASE + "/queries",
            headers=owner,
            json={
                "request_key": str(uuid.uuid4()),
                "scope": {"space_ids": [library]},
                "query": "ZEBRA999",
            },
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["id"]
        await worker.async_run()
        response = await client.get(BASE + "/queries/" + run_id, headers=owner)
        assert response.json()["status"] == "completed", response.text
        assert response.json()["result"]["gaps"]
        assert worker.jobs_failed == 0
    finally:
        await worker.close()
        await pool.aclose()
        app.dependency_overrides[get_queue] = lambda: Queue()
