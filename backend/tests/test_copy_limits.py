"""Copy overflow keeps valid pages, evidence, bounded corrections and useful errors."""

import copy
import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from sqlalchemy import select

from app.infrastructure.database.session import async_session_factory
from app.infrastructure.llm.errors import VisibleTextLimitError, safe_error_details
from app.modules.agents.budgets import CapacityDeferred
from app.modules.agents.models import AgentRun
from app.modules.agents.react_execution import RoleTools
from app.modules.image_decks.content_center import PreparedContentBatch, validate_batch
from tests.test_fixed_image_delivery import FixedModel, start
from tests.test_image_decks import Images
from tests.test_multi_agents import drain

pytest_plugins = ["tests.test_multi_agents"]


def test_limits_report_all_pages_after_normalizing_visible_copy():
    pages = [{"id": str(i), "title": f"页面{i}"} for i in range(1, 13)]
    drafts = [
        {
            "page_id": sid,
            "visible_text": ["a " * count + " [S1:1]"],
            "speaker_notes": "讲稿",
            "composition": "标题置顶，中央排列简洁的内容要点。",
        }
        for sid, count in [("1", 121), ("10", 267), ("11", 360), ("12", 476)]
    ]
    batch = PreparedContentBatch(pages=drafts)
    assigned = [p for p in pages if p["id"] in {d["page_id"] for d in drafts}]
    with pytest.raises(VisibleTextLimitError) as caught:
        validate_batch(batch, assigned, [], {"pages": pages})
    assert [(i["page_number"], i["used"], i["limit"]) for i in caught.value.issues] == [
        (1, 121, 120),
        (12, 476, 360),
    ]
    assert "第 12 页「页面12」上屏文案 476 字符" in str(caught.value)
    assert safe_error_details(caught.value)["error_code"] == "visible_text_limit"
    batch.pages[0].visible_text = ["a" * 120]
    batch.pages[-1].visible_text = ["a" * 360]
    validate_batch(batch, assigned, [], {"pages": pages})


@pytest.mark.parametrize("invalid_scope", [False, True])
async def test_copy_correction_survives_capacity_wait_and_preserves_other_fields(invalid_scope):
    pages = [{"id": "cover", "title": "封面"}, {"id": "body", "title": "正文"}]
    batch = PreparedContentBatch(
        pages=[
            {
                "page_id": p["id"],
                "visible_text": ["a" * (476 if p["id"] == "body" else 10)],
                "speaker_notes": "原讲稿",
                "composition": "标题置顶，中央排列简洁的内容要点。",
                "warnings": ["保留已有提示"],
                "evidence": [{"source_ref": "S1:1", "quote": "原文"}],
            }
            for p in pages
        ]
    )
    original = batch.model_dump()
    role = object.__new__(RoleTools)
    role.candidate = {"content_draft": {"payload": copy.deepcopy(original)}}
    snapshots = []

    async def emit(kind, data):
        snapshots.append(copy.deepcopy(role.candidate))

    async def validate(payload):
        value = PreparedContentBatch.model_validate(payload)
        validate_batch(value, pages, [{"ref": "S1:1", "text": "原文"}], {"pages": pages})
        return "content_batch", value.model_dump()

    role.context = SimpleNamespace(emit=emit)
    role.validate_submission = validate
    with pytest.raises(VisibleTextLimitError) as caught:
        await validate(original)

    class Chat:
        calls = 0

        async def complete(self, schema, **kwargs):
            self.calls += 1
            request = json.loads(kwargs["user"])
            assert [p["page_id"] for p in request["pages"]] == ["body"]
            assert request["issues"][0]["used"] == 476
            if self.calls == 1:
                raise CapacityDeferred()
            page = request["pages"][0]
            return schema(
                pages=[
                    {
                        **page,
                        "page_id": "cover" if invalid_scope else "body",
                        "visible_text": ["精简文案"],
                        "speaker_notes": "原讲稿与移入的解释",
                    }
                ]
            )

    chat = Chat()
    with pytest.raises(CapacityDeferred):
        await role.repair_copy(chat, batch, caught.value)
    assert snapshots[-1]["content_draft"]["copy_repair_attempt"] == 0
    assert batch.model_dump() == original
    if invalid_scope:
        with pytest.raises(VisibleTextLimitError):
            await role.repair_copy(chat, batch, caught.value)
        assert role.candidate["content_draft"]["payload"] == original
    else:
        _, result = await role.repair_copy(chat, batch, caught.value)
        assert result["pages"][0] == original["pages"][0]
        assert result["pages"][1]["evidence"] == original["pages"][1]["evidence"]
        assert result["pages"][1]["warnings"] == original["pages"][1]["warnings"]
        assert result["pages"][1]["speaker_notes"] == "原讲稿与移入的解释"
    with pytest.raises(VisibleTextLimitError):
        await role.repair_copy(chat, batch, caught.value)
    assert chat.calls == 2


async def interactive_clock(root_id, seconds):
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(root_id))
        root.input = {k: v for k, v in root.input.items() if k != "delivery_id"}
        root.deadline = datetime.now(UTC) + timedelta(seconds=seconds)
        await session.commit()


@pytest.mark.parametrize("persistent", [False, True])
async def test_overflow_repairs_only_the_failed_page_or_stops_with_specific_reason(
    client, monkeypatch, persistent
):
    headers, base, root_id = await start(client, monkeypatch, pages=3)
    await interactive_clock(root_id, 462)

    class Model(FixedModel):
        drafts = corrections = 0
        original = None
        correction_requests = []

        def with_structured_output(self, schema, **kwargs):
            if schema.__name__ == "PreparedCopyCorrections":

                async def correct(inputs):
                    self.corrections += 1
                    request = json.loads(inputs.to_messages()[-1].content)
                    self.correction_requests.append(request)
                    page = request["pages"][0]
                    value = {
                        **page,
                        "visible_text": ["a" * 476] if persistent else ["压缩后的关键观点"],
                        "speaker_notes": page["speaker_notes"] + "细节移入讲稿。",
                    }
                    return {"raw": AIMessage(content=json.dumps({"pages": [value]}))}

                return RunnableLambda(correct)
            normal = super().with_structured_output(schema, **kwargs)

            async def invoke(inputs):
                response = await normal.ainvoke(inputs)
                if schema.__name__ == "SelectedContentBatch":
                    self.drafts += 1
                    value = json.loads(response["raw"].content)
                    value["pages"][-1]["visible_text"] = ["a" * 476]
                    self.original = copy.deepcopy(value["pages"])
                    response["raw"].content = json.dumps(value)
                return response

            return RunnableLambda(invoke)

    model, images = Model(), Images()
    root = await drain(root_id, {"skill_chat_model": model, "skill_image_provider": images})
    assert model.drafts == model.corrections == 1
    assert root.status == ("failed" if persistent else "completed"), root.error
    async with async_session_factory() as session:
        child = await session.scalar(
            select(AgentRun).where(
                AgentRun.root_run_id == root.id, AgentRun.stage == "content_batch"
            )
        )
        assert child.attempt == 1
        saved = child.state["react_candidate"]["content_draft"]
        assert saved["copy_repair_attempt"] == 1
        assert saved["payload"]["pages"][:2] == model.original[:2]
        if persistent:
            assert not images.calls
            assert root.state["failure"]["code"] == "visible_text_limit"
            assert "第 3 页" in root.state["failure"]["message"]
            assert "476" in root.error and "360" in root.error
            # Historical failures requested a whole-batch regeneration. Resume must
            # retain that candidate and grant only another local copy correction.
            child.error = "上屏文案超过页面文字限额，请缩短，解释移入讲稿"
            child.state = copy.deepcopy(child.state)
            child.state["failure"] = {"code": "invalid_output", "message": "模型输出无法解析"}
            child.state["react_candidate"]["content_draft"]["regenerate"] = True
            await session.commit()
        else:
            assert len(images.calls) == 3
            assert child.result["pages"][model.original[-1]["page_id"]]["visible_text"] == [
                "压缩后的关键观点"
            ]
    if persistent:
        persistent = False
        response = await client.post(
            base + f"/agent-runs/{root_id}/retry",
            headers=headers,
            json={"request_key": "retry-copy-only"},
        )
        assert response.status_code == 202, response.text
        resumed = await drain(root_id, {"skill_chat_model": model, "skill_image_provider": images})
        assert resumed.status == "completed", resumed.error
        assert model.drafts == 1 and model.corrections == 2
        assert len(images.calls) == 3


@pytest.mark.parametrize("remaining", [462, 19])
async def test_interactive_contract_retry_uses_stage_time_instead_of_470_second_cutoff(
    client, monkeypatch, remaining
):
    _, _, root_id = await start(client, monkeypatch, pages=1)
    await interactive_clock(root_id, remaining)

    class Model(FixedModel):
        drafts = 0

        def with_structured_output(self, schema, **kwargs):
            normal = super().with_structured_output(schema, **kwargs)

            async def invoke(inputs):
                if schema.__name__ == "SelectedContentBatch":
                    self.drafts += 1
                    if self.drafts == 1:
                        return {"raw": AIMessage(content='{"pages": []}')}
                return await normal.ainvoke(inputs)

            return RunnableLambda(invoke)

    model, images = Model(), Images()
    root = await drain(root_id, {"skill_chat_model": model, "skill_image_provider": images})
    assert root.status == ("completed" if remaining == 462 else "failed"), root.error
    assert model.drafts == (2 if remaining == 462 else 1)
    assert len(images.calls) == (1 if remaining == 462 else 0)
