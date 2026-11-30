"""Long fields must be recoverable, bounded and covered before claiming completion."""

import json
import uuid
from collections import defaultdict
from io import BytesIO
from types import SimpleNamespace

import pytest
from docx import Document
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from openpyxl import Workbook

from app.engine.documents.common import DocumentError
from app.engine.documents.reading import cursor_scope, read_window, serialized, validate_cursor
from app.engine.documents.sheets import sheet_info
from app.engine.documents.word import word_info
from app.modules.agents.context_budget import (
    compact_messages,
    invoke_document_model,
    unfinished_reads,
)
from app.modules.agents.runtime import (
    BudgetExhausted,
    ExecutionContext,
    ToolRecoveryExhausted,
    execution_context,
    model_reservation,
)
from tests import test_knowledge
from tests.test_document_workflow import call, fetch, signup, submit

client = test_knowledge.client


def recover_records(reader, key):
    cursor, values, windows = None, defaultdict(list), 0
    while True:
        result = reader(cursor)
        windows += 1
        assert windows < 150
        for record in result[key]:
            if "segments" in record:
                for segment in record["segments"]:
                    if isinstance(segment["value"], str):
                        values[tuple(segment["path"])].append(
                            (segment.get("start", 0), segment["value"])
                        )
            elif "text" in record:
                values[("text",)].append((0, record["text"]))
        next_cursor = result["next_cursor"]
        if not next_cursor:
            break
        assert cursor != next_cursor
        cursor = next_cursor
    return {
        path: "".join(text for _, text in sorted(parts)) for path, parts in values.items()
    }, windows


def test_long_paragraph_and_escaped_text_resume_without_losing_tail():
    text = ('甲方条件：金额12345，日期2026-12-20；例外\\"\n' * 700) + "最终例外必须保留"
    document = Document()
    document.add_paragraph(text)
    data = BytesIO()
    document.save(data)
    values, windows = recover_records(
        lambda cursor: word_info(data.getvalue(), cursor=cursor, max_characters=1800), "blocks"
    )
    assert values[("text",)] == text
    assert windows > 10


def test_nested_table_retains_last_cell_and_exact_numbers():
    table = {"id": "t1", "rows": [[{"text": "长单元格" * 2000}, {"value": 123.5, "text": "末列"}]]}
    cursor, seen, scalar = None, [], []
    for _ in range(100):
        start = cursor["offset"] if cursor else 0
        window = read_window(
            [table][start:], offset=start, cursor=cursor, max_characters=1000, total=1
        )
        assert len(serialized(window["records"])) <= 1000
        for record in window["records"]:
            for segment in record["segments"]:
                if segment["path"] == ["rows", 0, 0, "text"]:
                    seen.append(segment["value"])
                if segment["path"] == ["rows", 0, 1, "value"]:
                    scalar.append(segment["value"])
        cursor = window["next_cursor"]
        if cursor is None:
            break
    assert "".join(seen) == table["rows"][0][0]["text"]
    assert scalar == [123.5]


def test_wide_spreadsheet_preserves_columns_beyond_sixteen():
    book = Workbook()
    book.active.append(list(range(1, 41)))
    stream = BytesIO()
    book.save(stream)
    result = sheet_info(stream.getvalue(), max_characters=14000)
    assert result["rows"][0][-1] == {"cell": "AN1", "value": 40}
    assert result["next_cursor"] is None


def test_cursor_rejects_another_version_or_selection():
    scope = cursor_scope("version-1", [1, 2])
    validate_cursor({"scope": scope, "offset": 1, "leaf": 0, "character": 9}, scope)
    with pytest.raises(DocumentError, match="版本"):
        validate_cursor({"scope": scope, "offset": 1}, cursor_scope("version-2", [1, 2]))
    with pytest.raises(DocumentError):
        validate_cursor({"scope": scope, "offset": -1}, scope)


def context():
    execution = ExecutionContext(skill=None, max_tokens=40000)
    execution.state["context_policy"] = {
        "window_tokens": 12000,
        "read_tokens": 2000,
        "finish_tokens": 8000,
        "preparation_tokens": 20000,
        "recovery_attempts": 2,
    }
    return execution


def test_selected_pdf_pages_do_not_imply_full_document_coverage():
    execution = context()
    execution.state["reading_targets"] = {"report": "年度报告.pdf"}
    execution.state["reading_progress"] = {
        "first-page": {"file_id": "report", "pages": [1], "complete": True}
    }
    missing = unfinished_reads(execution)
    assert missing == [
        {"file_id": "report", "filename": "年度报告.pdf", "next_cursor": None}
    ]
    execution.state["reading_progress"]["first-page"]["whole_file"] = True
    assert unfinished_reads(execution) == []


async def test_transient_model_failure_recovers_and_keeps_all_attempts_in_budget():
    execution, events = context(), []

    async def record(kind, data, _state):
        events.append((kind, data))

    execution.record = record

    class Model:
        calls = 0

        async def ainvoke(self, messages):
            self.calls += 1
            if self.calls == 1:
                raise TimeoutError("private-provider-body")
            return AIMessage(content="已恢复")

    model = Model()
    result = await invoke_document_model(execution, model, [HumanMessage(content="问题")])
    assert result.content == "已恢复"
    assert execution.usage["model_calls"] == 2
    assert execution.usage["tokens"] >= 2 * 4096
    assert any(kind == "recovery_completed" for kind, _ in events)
    assert "private-provider-body" not in str(events)


async def test_preparation_cannot_consume_reserved_answer_allowance():
    execution = context()
    execution.state["context_policy"]["preparation_tokens"] = 40000
    execution.usage["tokens"] = 28000

    class NeverCalled:
        async def ainvoke(self, messages):
            pytest.fail("preparation consumed the answer reserve")

    with pytest.raises(BudgetExhausted) as failure:
        await invoke_document_model(
            execution, NeverCalled(), [HumanMessage(content="任务")], phase="preparation"
        )
    assert failure.value.details["code"] == "preparation_budget"
    assert execution.usage["model_calls"] == 0


@pytest.mark.parametrize("kind", ["resume", "same_run", "followup", "wrong_child", "other_owner"])
async def test_continuation_restores_only_authenticated_task_budget(monkeypatch, kind):
    from app.modules.documents import tasks

    identifier, parent_id, user_id, question_id = [uuid.uuid4() for _ in range(4)]
    saved = {
        "usage": {"tokens": 55000, "model_calls": 7, "tool_calls": 9},
        "elapsed_seconds": 17,
        "context_policy": {"window_tokens": 32000},
        "recovery_usage": {"work:model": 1},
    }
    row = SimpleNamespace(result={"execution_budget": saved} if kind == "same_run" else {})
    parent = SimpleNamespace(
        user_id=uuid.uuid4() if kind == "other_owner" else user_id,
        result={
            "execution_budget": saved,
            "answered_input": {
                "continuation_run_id": str(uuid.uuid4() if kind == "wrong_child" else identifier),
                "question": {"question_id": str(question_id)},
            },
        },
    )

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def get(self, _, key):
            return row if key == identifier else parent

    async def inspect(*_):
        current = execution_context.get()
        if kind in {"resume", "same_run"}:
            assert current.usage == saved["usage"]
            assert current.state["context_policy"]["window_tokens"] == 32000
            assert current.state["recovery_usage"] == {"work:model": 1}
            assert 17 <= current.elapsed < 18
        else:
            assert current.usage == {"tokens": 0, "model_calls": 0, "tool_calls": 0}
            assert current.elapsed < 1

    request = {"instruction": "继续处理", "parent_run_id": str(parent_id)}
    if kind != "followup":
        request["answered_question_id"] = str(question_id)
    monkeypatch.setattr(tasks, "async_session_factory", Session)
    monkeypatch.setattr(tasks, "_execute_document", inspect)
    await tasks._execute({}, identifier, user_id, request)


async def test_exhausted_tool_recovery_keeps_controlled_failure_code(monkeypatch):
    from app.modules.documents import tasks

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def get(self, *_):
            return SimpleNamespace(result={})

    async def failed(*_):
        execution_context.get().state["failure"] = {"code": "invalid_cursor"}
        raise ToolRecoveryExhausted("读取位置无效，自动调整次数已用完")

    monkeypatch.setattr(tasks, "async_session_factory", Session)
    monkeypatch.setattr(tasks, "_execute_document", failed)
    with pytest.raises(DocumentError) as failure:
        await tasks._execute({}, uuid.uuid4(), uuid.uuid4(), {"instruction": "读取"})
    assert failure.value.code == "invalid_cursor"
    assert not failure.value.retryable


async def test_context_compaction_keeps_tool_pairs_sources_and_reading_notes():
    execution = context()
    notes = "第9章金额12345，例外为延后付款，见第90页。"
    messages = [SystemMessage(content="系统约束"), HumanMessage(content="找付款例外")]
    for i in range(4):
        value = {
            "nodes": [{"locator": f"第{i}页", "text": "正文" * 3000}],
            "next_cursor": {"offset": i + 1},
            "reading_notes": {"chapter9": notes},
        }
        messages.extend(
            [
                AIMessage(
                    content="", tool_calls=[{"name": "read_document", "args": {}, "id": str(i)}]
                ),
                ToolMessage(content=json.dumps(value, ensure_ascii=False), tool_call_id=str(i)),
            ]
        )
    before = model_reservation(messages)
    assert await compact_messages(execution, messages)
    assert model_reservation(messages) < before
    assert len(messages) == 10
    assert notes in messages[3].content
    assert "第0页" in messages[3].content and "next_cursor" in messages[3].content
    assert "0" in execution.state["observations"]


async def test_compacting_document_tool_envelope_keeps_version_cursor_and_tail():
    execution = context()
    value = {
        "ok": True,
        "data": {
            "file_id": "fixed-version",
            "next_cursor": {"offset": 0, "character": 1000},
            "blocks": [{"locator": "第1段", "text": "正文" * 3000 + "末尾例外"}],
        },
    }
    messages = [ToolMessage(content=json.dumps(value, ensure_ascii=False), tool_call_id="long")]
    assert await compact_messages(execution, messages, force=True)
    compact = json.loads(messages[0].content)["data"]
    assert compact["file_id"] == "fixed-version"
    assert compact["next_cursor"]["character"] == 1000
    assert "末尾例外" in compact["blocks"][0]["text"]


async def test_full_summary_recovers_early_completion_and_reads_paragraph_tail(client):
    from app.modules.documents.tasks import execute_document_run

    headers = await signup(client)
    text = "章节正文与约束条件。" * 1800 + "最后一行约定：付款日期为2026年12月20日。"
    uploaded = await client.post(
        "/api/v1/documents/files", headers=headers, files={"file": ("长文.txt", text.encode())}
    )
    file_id = uploaded.json()["id"]
    run_id = await submit(client, headers, "read", "完整总结这个文件，保留末尾约定", [file_id])

    class Model:
        early_answer = False
        saw_tail = False

        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages, **kwargs):
            observations = [m for m in messages if isinstance(m, ToolMessage)]
            if not observations:
                return call("read_document", {"file_id": file_id})
            value = json.loads(observations[-1].content)["data"]
            self.saw_tail |= "付款日期为2026年12月20日" in observations[-1].content
            if not self.early_answer:
                self.early_answer = True
                return AIMessage(content="这是一次过早结束的摘要")
            if value.get("next_cursor"):
                return call(
                    "read_document",
                    {
                        "file_id": file_id,
                        "cursor": value["next_cursor"],
                        "notes": "已读章节的约束需保留；尚未读到付款约定。",
                    },
                )
            return AIMessage(content="已完整阅读，付款日期为2026年12月20日。")

    model = Model()
    await execute_document_run({"chat_model": model}, run_id)
    run = await fetch(client, headers, run_id)
    assert run["status"] == "completed", run["result"]
    assert model.saw_tail
    assert "付款日期" in run["result"]["message"]
    assert all(
        p["complete"] for p in run["result"]["execution_budget"]["reading_progress"].values()
    )
    assert len([e for e in run["events"] if e["type"] == "tool_completed"]) > 3


async def test_repeating_same_read_finishes_with_explicit_partial_coverage(client):
    from app.modules.documents.tasks import execute_document_run

    headers = await signup(client)
    uploaded = await client.post(
        "/api/v1/documents/files",
        headers=headers,
        files={"file": ("重复.txt", ("长正文" * 4000).encode())},
    )
    file_id = uploaded.json()["id"]
    run_id = await submit(client, headers, "read", "全文总结", [file_id])

    class Model:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages, **kwargs):
            if any(
                "停止扩展读取" in str(m.content) for m in messages if isinstance(m, HumanMessage)
            ):
                return AIMessage(content="只读到了开头，后续内容尚未覆盖。")
            return call("read_document", {"file_id": file_id})

    await execute_document_run({"chat_model": Model()}, run_id)
    run = await fetch(client, headers, run_id)
    assert run["status"] == "partial", run["result"]
    assert any("重复读取" in issue for issue in run["result"]["issues"])
    assert len([e for e in run["events"] if e["type"] == "tool_completed"]) == 3
