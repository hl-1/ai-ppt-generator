"""Skill GPT uses independent credentials, transport, reasoning and lifecycle."""

import asyncio
import json

import httpx
import pytest
from pydantic import BaseModel

from app.core.config import get_settings
from app.infrastructure.llm.client import StructuredChatClient, create_chat_model
from app.infrastructure.llm.errors import InvalidModelOutputError
from app.infrastructure.llm.factory import create_outline_generator
from app.infrastructure.llm.skill import create_skill_chat_model, skill_api_key, skill_model_config
from app.modules.agents.runtime import ExecutionContext, execution_context
from app.modules.image_decks.planner import plan_visual_slide
from app.modules.image_decks.schemas import VisualSlidePlan
from app.modules.image_decks.tasks import _run_jobs
from app.worker.context import shutdown, startup


async def test_failed_planning_cancels_and_drains_other_page_jobs():
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def sibling():
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    async def fail():
        await started.wait()
        raise InvalidModelOutputError("invalid page plan")

    with pytest.raises(InvalidModelOutputError, match="invalid page plan"):
        await _run_jobs([fail(), sibling()])
    assert cancelled.is_set()


def test_skill_key_is_explicit_or_local_codex_only(monkeypatch, tmp_path):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "skill_llm_api_key", "")
    monkeypatch.setattr(cfg, "llm_api_key", "default-text-secret")
    monkeypatch.setattr(cfg, "skill_image_api_key", "image-secret")
    monkeypatch.setattr(cfg, "app_env", "development")
    monkeypatch.setattr("app.infrastructure.llm.skill.Path.home", lambda: tmp_path)
    assert skill_api_key() == ""
    auth = tmp_path / ".codex/auth.json"
    auth.parent.mkdir()
    auth.write_text(json.dumps({"OPENAI_API_KEY": "local-codex-secret"}))
    assert skill_api_key() == "local-codex-secret"
    monkeypatch.setattr(cfg, "app_env", "production")
    assert skill_api_key() == ""
    monkeypatch.setattr(cfg, "app_env", "development")
    monkeypatch.setattr(cfg, "skill_llm_base_url", "https://other.example/v1")
    assert skill_api_key() == ""
    monkeypatch.setattr(cfg, "skill_llm_api_key", "explicit-skill-secret")
    assert skill_api_key() == "explicit-skill-secret"


async def test_worker_and_outline_factories_keep_both_models_separate(monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "llm_api_key", "default-text-key")
    monkeypatch.setattr(cfg, "skill_llm_api_key", "skill-text-key")
    ctx = {}
    await startup(ctx)
    try:
        default, skill = ctx["chat_model"], ctx["skill_chat_model"]
        assert default is not skill
        assert default.model_name == cfg.llm_model
        assert default.openai_api_key.get_secret_value() == "default-text-key"
        assert skill.model_name == "gpt-6.1-sol" and skill.use_responses_api
        assert skill.openai_api_key.get_secret_value() == "skill-text-key"
        assert skill.reasoning == {"effort": "xhigh"}
        assert not skill.extra_body
        assert ctx["outline_generator"]._chat._model is default
        assert ctx["skill_outline_generator"]._chat._model is skill
        for method in ("baoyu-slide-deck", "codex-ppt"):
            generator = create_outline_generator(generation_method=method)
            assert generator._chat._model.model_name == "gpt-6.1-sol"
            assert generator._chat._api_key == "skill-text-key"
        assert create_chat_model().model_name == cfg.llm_model
        assert "api_key" not in skill_model_config()
    finally:
        await shutdown(ctx)


async def test_long_slide_copy_is_repaired_before_rendering(monkeypatch):
    calls = []

    async def complete(self, schema, **kwargs):
        calls.append(kwargs)
        return VisualSlidePlan(
            prompt="Single focal visual with a short, legible title and subtitle.",
            visible_text=["长" * 121] if len(calls) == 1 else ["简洁标题", "一句核心判断"],
            speaker_notes="完整的背景和解释保留在讲稿中。",
        )

    monkeypatch.setattr(StructuredChatClient, "complete", complete)
    result = await plan_visual_slide(
        StructuredChatClient(model=object(), api_key="skill-key"),
        {"page": {"title": "封面"}, "text_budget": 120},
    )
    assert len(calls) == 2 and "超过 120" in calls[1]["system"]
    assert result.visible_text == ["简洁标题", "一句核心判断"]


async def test_incomplete_responses_json_is_rejected(monkeypatch):
    monkeypatch.setattr(get_settings(), "skill_llm_api_key", "skill-text-key")
    monkeypatch.setattr(get_settings(), "skill_llm_streaming", False)

    class Result(BaseModel):
        ok: bool

    def respond(request):
        return httpx.Response(
            200,
            json={
                "id": "resp_incomplete",
                "object": "response",
                "created_at": 0,
                "model": "gpt-6.1-sol",
                "status": "incomplete",
                "incomplete_details": {"reason": "max_output_tokens"},
                "output": [
                    {
                        "id": "msg_incomplete",
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "content": [
                            {"type": "output_text", "text": '{"ok":true}', "annotations": []}
                        ],
                    }
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        chat = StructuredChatClient(
            model=create_skill_chat_model(http_async_client=client), api_key="skill-text-key"
        )
        with pytest.raises(InvalidModelOutputError, match="截断"):
            await chat.complete(Result, system="Return JSON", user="check", purpose="check")


async def test_streamed_responses_are_decoded_with_skill_credentials(monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "skill_llm_api_key", "skill-stream-key")
    monkeypatch.setattr(cfg, "skill_llm_streaming", True)

    class Result(BaseModel):
        ok: bool

    part = {"type": "output_text", "text": '{"ok":true}', "annotations": []}
    item = {
        "id": "msg_stream",
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": [part],
    }
    response = {
        "id": "resp_stream",
        "object": "response",
        "created_at": 0,
        "model": "gpt-6.1-sol",
        "status": "completed",
        "output": [item],
    }
    events = [
        {
            "type": "response.created",
            "response": {**response, "status": "in_progress", "output": []},
        },
        {
            "type": "response.output_item.added",
            "output_index": 0,
            "item": {**item, "status": "in_progress", "content": []},
        },
        {
            "type": "response.content_part.added",
            "item_id": item["id"],
            "output_index": 0,
            "content_index": 0,
            "part": {**part, "text": ""},
        },
        {
            "type": "response.output_text.delta",
            "item_id": item["id"],
            "output_index": 0,
            "content_index": 0,
            "delta": part["text"],
        },
        {
            "type": "response.output_text.done",
            "item_id": item["id"],
            "output_index": 0,
            "content_index": 0,
            "text": part["text"],
        },
        {"type": "response.output_item.done", "output_index": 0, "item": item},
        {"type": "response.completed", "response": response},
    ]

    def respond(request):
        assert request.url.path == "/responses"
        assert request.headers["authorization"] == "Bearer skill-stream-key"
        payload = json.loads(request.content)
        assert payload["stream"] is True and payload["model"] == "gpt-6.1-sol"
        assert payload["reasoning"]["effort"] == "xhigh"
        content = "".join(
            f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=content)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        chat = StructuredChatClient(
            model=create_skill_chat_model(http_async_client=client), api_key="skill-stream-key"
        )
        result = await chat.complete(Result, system="Return JSON", user="check", purpose="check")
    assert result.ok


@pytest.mark.parametrize("images", [None, [b"test-image"]])
@pytest.mark.parametrize("fallback_has_output", [True, False])
async def test_structured_empty_stream_retries_once_with_identical_input(
    monkeypatch, images, fallback_has_output
):
    monkeypatch.setattr(get_settings(), "skill_llm_api_key", "skill-text-key")
    monkeypatch.setattr(get_settings(), "skill_llm_streaming", True)

    class Result(BaseModel):
        ok: bool

    payloads = []

    def respond(request):
        payload = json.loads(request.content)
        payloads.append(payload)
        if payload["stream"]:
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, content="data: [DONE]\n\n"
            )
        return httpx.Response(
            200,
            json={
                "id": "resp_retry",
                "object": "response",
                "created_at": 0,
                "model": "gpt-6.1-sol",
                "status": "completed",
                "output": [
                    {
                        "id": "msg_retry",
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "content": [
                            {"type": "output_text", "text": '{"ok":true}', "annotations": []}
                        ],
                    }
                ]
                if fallback_has_output
                else [],
            },
        )

    context = ExecutionContext(skill=None)
    token = execution_context.set(context)
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            model = create_skill_chat_model(http_async_client=client)
            chat = StructuredChatClient(model=model, api_key="skill-text-key")
            if fallback_has_output:
                result = await chat.complete(
                    Result, system="Return JSON", user="check", purpose="check", images=images
                )
                assert result.ok
            else:
                with pytest.raises(InvalidModelOutputError, match="未返回有效内容"):
                    await chat.complete(
                        Result, system="Return JSON", user="check", purpose="check", images=images
                    )
            assert model.streaming is True
    finally:
        execution_context.reset(token)
    assert [payload["stream"] for payload in payloads] == [True, False]
    assert payloads[0]["input"] == payloads[1]["input"]
    assert payloads[0]["text"] == payloads[1]["text"]
    assert context.usage["model_calls"] == 2
