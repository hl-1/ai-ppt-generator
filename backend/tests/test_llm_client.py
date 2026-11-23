import json

import httpx
import pytest
from langchain_openai import ChatOpenAI
from pydantic import BaseModel

from app.engine.content.slide_draft import FlexSlideDraft, SlideDraft
from app.infrastructure.llm.base import OutlineGenerationInput
from app.infrastructure.llm.client import StructuredChatClient
from app.infrastructure.llm.deepseek import DeepSeekOutlineGenerator
from app.infrastructure.llm.errors import InvalidModelOutputError, LLMTimeoutError
from app.infrastructure.llm.relayout import RelayoutTreesDraft
from app.modules.agents.registry import load_agent
from app.modules.agents.runtime import ExecutionContext, execution_context
from app.modules.agents.skills import load_skill


class _Result(BaseModel):
    text: str


@pytest.fixture
async def mock_model():
    clients = []

    def build(content, *, finish_reason="stop", requests=None):
        def respond(request):
            body = json.loads(request.content)
            if requests is not None:
                requests.append(body)
            assert body["response_format"] == {"type": "json_object"}
            if isinstance(content, Exception):
                raise content
            return httpx.Response(
                200,
                json={
                    "id": "test-completion",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "test-model",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": finish_reason,
                            "message": {"role": "assistant", "content": content},
                        }
                    ],
                },
            )

        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        clients.append(client)
        return ChatOpenAI(
            model="test-model",
            api_key="test-key",
            base_url="https://model.test/v1",
            http_async_client=client,
            max_retries=0,
        )

    yield build
    for client in clients:
        await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content",
    [
        '{"text":"ok"}',
        '```json\n{"text":"ok"}\n```',
        [{"type": "text", "text": '{"text":"ok"}'}],
    ],
)
async def test_client_decodes_supported_json_wrappers(mock_model, content) -> None:
    client = StructuredChatClient(model=mock_model(content), api_key="test-key")

    result = await client.complete(_Result, system="Return JSON", user="Test", purpose="test")

    assert result.text == "ok"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content,finish_reason",
    [
        ('{"text":"ok"', "stop"),
        ('{"text":"ok"}', "length"),
    ],
)
async def test_client_rejects_truncated_output(mock_model, content, finish_reason) -> None:
    client = StructuredChatClient(
        model=mock_model(content, finish_reason=finish_reason), api_key="test-key"
    )

    with pytest.raises(InvalidModelOutputError):
        await client.complete(_Result, system="Return JSON", user="Test", purpose="test")


async def test_output_limit_is_forwarded_without_affecting_other_calls(mock_model) -> None:
    requests = []
    model = mock_model('{"text":"ok"}', requests=requests)
    client = StructuredChatClient(model=model, api_key="test-key")
    await client.complete(
        _Result, system="Return JSON", user="Test", purpose="test", max_tokens=4096
    )
    await client.complete(_Result, system="Return JSON", user="Test", purpose="test")
    assert requests[0].get("max_completion_tokens", requests[0].get("max_tokens")) == 4096
    assert "max_tokens" not in requests[1] and "max_completion_tokens" not in requests[1]
    assert model.max_tokens is None


@pytest.mark.asyncio
async def test_client_reports_validation_path_without_input_content(mock_model) -> None:
    client = StructuredChatClient(
        model=mock_model('{"text":{"private":"source material"}}'), api_key="test-key"
    )

    with pytest.raises(InvalidModelOutputError) as caught:
        await client.complete(_Result, system="Return JSON", user="Test", purpose="test")

    assert "text: string_type" in str(caught.value)
    assert "source material" not in str(caught.value)


async def test_client_sends_stage_schema_even_with_a_frozen_skill_contract(mock_model) -> None:
    requests = []
    client = StructuredChatClient(
        model=mock_model('{"text":"ok"}', requests=requests), api_key="test-key"
    )
    frozen_skill = load_skill("outline-planning").model_copy(
        update={"instructions": "输出既有 OutlineDraft 结构。"}
    )
    context = ExecutionContext(skill=frozen_skill, role_spec=load_agent("coordinator"))
    token = execution_context.set(context)
    try:
        result = await client.complete(_Result, system="Return JSON", user="Test", purpose="test")
    finally:
        execution_context.reset(token)

    assert result.text == "ok"
    system = requests[0]["messages"][0]["content"]
    # Inspect the actual outbound prompt, not the parser configuration.
    schema = json.loads(system.rsplit("\n", 1)[-1])
    assert schema["properties"]["text"]["type"] == "string"
    assert schema["required"] == ["text"]
    assert context.usage["model_calls"] == 1


@pytest.mark.asyncio
async def test_client_preserves_timeout_classification(mock_model) -> None:
    client = StructuredChatClient(
        model=mock_model(httpx.ReadTimeout("test timeout")), api_key="test-key"
    )

    with pytest.raises(LLMTimeoutError):
        await client.complete(_Result, system="Return JSON", user="Test", purpose="test")


@pytest.mark.asyncio
async def test_outline_normalizes_raw_model_output_before_business_validation(mock_model) -> None:
    response = [
        {
            "title": "Overview",
            "objective": "Explain the topic",
            "keyPoints": ["First finding", "Second finding"],
            "layoutId": "unsupported-model-layout",
            "pageRole": "BODY",
            "evidence": None,
        }
    ]
    generator = DeepSeekOutlineGenerator(
        model=mock_model(f"```json\n{json.dumps(response)}\n```"),
        api_key="test-key",
        layout_ids=frozenset({"bullets"}),
    )

    draft = await generator.generate(
        OutlineGenerationInput(title="Overview", tone="professional", page_count=1)
    )

    assert draft.pages[0].title == "Overview"
    assert draft.pages[0].key_points == ["First finding", "Second finding"]
    assert draft.pages[0].layout_id == "bullets"
    assert draft.pages[0].evidence == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "schema,payload",
    [
        (
            SlideDraft,
            {
                "blocks": [{"type": "text", "slot_id": "title", "text": "Overview\nDetails"}],
                "speaker_notes": "Notes",
            },
        ),
        (
            FlexSlideDraft,
            {
                "blocks": [{"type": "text", "id": "title", "text": "Overview"}],
                "layout_tree": {
                    "type": "column",
                    "id": "root",
                    "children": [{"type": "block", "id": "leaf", "block_id": "title"}],
                },
            },
        ),
        (
            RelayoutTreesDraft,
            {
                "trees": [
                    {
                        "type": "row",
                        "id": "root",
                        "children": [{"type": "block", "id": "leaf", "block_id": "title"}],
                    }
                ],
            },
        ),
    ],
)
async def test_shared_client_preserves_slide_and_relayout_contracts(mock_model, schema, payload):
    client = StructuredChatClient(model=mock_model(json.dumps(payload)), api_key="test-key")

    result = await client.complete(schema, system="Return JSON", user="Test", purpose="test")

    assert result.model_dump(exclude_unset=True) == payload
