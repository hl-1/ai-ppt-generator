import base64
import json
import runpy
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from langchain_openai import ChatOpenAI
from PIL import Image

from app.core import paths
from app.core.config import Settings, get_settings
from app.infrastructure.llm import client as llm_client
from app.infrastructure.providers.images.base import ImageRequest
from app.infrastructure.providers.images.generated import GeneratedImageProvider
from app.infrastructure.providers.images.pipeline import create_image_pipeline
from app.modules.image_decks.provider import SlideImageProvider, model_config


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("host", ["api.siliconflow.cn", "api.siliconflow.com"])
async def test_siliconflow_chat_sends_supported_thinking_parameter(monkeypatch, host, enabled):
    def respond(request):
        assert request.url == f"https://{host}/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer llm-test-key"
        body = json.loads(request.content)
        assert body["model"] == "deepseek-ai/DeepSeek-V4.1-Flash"
        assert body["enable_thinking"] is enabled
        assert "thinking" not in body
        assert body["response_format"] == {"type": "json_object"}
        return httpx.Response(
            200,
            json={
                "id": "test",
                "object": "chat.completion",
                "created": 0,
                "model": body["model"],
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": '{"text":"ok"}'},
                    }
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(
            llm_client,
            "ChatOpenAI",
            lambda **kwargs: ChatOpenAI(**kwargs, http_async_client=client),
        )
        base_url = f"https://{host}/v1"
        model = llm_client.create_chat_model(
            Settings(_env_file=None, llm_api_key="llm-test-key", llm_base_url=base_url),
            config={
                "base_url": base_url,
                "model": "deepseek-ai/DeepSeek-V4.1-Flash",
                "thinking_enabled": enabled,
                "timeout": 60,
            },
        )
        result = await model.bind(response_format={"type": "json_object"}).ainvoke("Return JSON")
    assert json.loads(result.content) == {"text": "ok"}


@pytest.mark.parametrize(
    "aspect_ratio,size", [(1, "1328x1328"), (16 / 9, "1664x928"), (9 / 16, "928x1664")]
)
async def test_siliconflow_image_uses_native_size_and_downloads_images_response(aspect_ratio, size):
    image_bytes = b"test-image-bytes"
    calls = []

    def respond(request):
        calls.append(request)
        if request.method == "POST":
            assert request.url == "https://api.siliconflow.cn/v1/images/generations"
            assert request.headers["Authorization"] == "Bearer image-test-key"
            assert json.loads(request.content) == {
                "model": "Qwen/Qwen-Image",
                "prompt": "A mountain landscape",
                "image_size": size,
            }
            return httpx.Response(200, json={"images": [{"url": "https://cdn.test/image.png"}]})
        assert request.url == "https://cdn.test/image.png"
        assert "Authorization" not in request.headers
        return httpx.Response(200, content=image_bytes)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = GeneratedImageProvider(
            client=client,
            base_url="https://api.siliconflow.cn/v1/",
            api_key="image-test-key",
            model="Qwen/Qwen-Image",
        )
        asset = await provider.fetch(
            ImageRequest(prompt="A mountain landscape", query="mountain", aspect_ratio=aspect_ratio)
        )
    assert asset is not None and asset.data == image_bytes and asset.source == "generated"
    assert len(calls) == 2


async def test_native_and_whole_slide_image_generation_share_flare_settings(monkeypatch):
    settings = get_settings()
    for key, value in {
        "skill_image_base_url": "https://images.example/v1",
        "skill_image_api_key": "shared-test-key",
        "skill_image_model": "gpt-image-2.5-flare",
        "skill_image_quality": "medium",
        "skill_image_size": "1280x720",
        "skill_image_timeout_seconds": 123,
    }.items():
        monkeypatch.setattr(settings, key, value)
    output = BytesIO()
    Image.new("RGB", (1280, 720)).save(output, format="PNG")
    image_bytes = output.getvalue()
    bodies = []

    def respond(request):
        assert request.url == "https://images.example/v1/images/generations"
        assert request.headers["Authorization"] == "Bearer shared-test-key"
        assert request.extensions["timeout"]["read"] == 123
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200, json={"data": [{"b64_json": base64.b64encode(image_bytes).decode()}]}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        native = create_image_pipeline(client=client)
        asset = await native.fetch(
            ImageRequest(prompt="Landscape", query="land", aspect_ratio=1.5)
        )
        whole_slide = await SlideImageProvider(model_config(), client).generate("Whole slide")
    assert asset is not None and asset.data == image_bytes
    assert whole_slide == image_bytes
    shared = {"model": "gpt-image-2.5-flare", "quality": "medium", "output_format": "png", "n": 1}
    assert bodies == [
        {**shared, "prompt": "Landscape", "size": "1536x1024"},
        {**shared, "prompt": "Whole slide", "size": "1280x720"},
    ]


@pytest.mark.parametrize("mode", ["local", "fallback", "production"])
def test_local_config_filename_and_production_selection(monkeypatch, tmp_path, mode):
    config_path = Path(__file__).resolve().parents[1] / "app/core/config.py"
    backend = tmp_path / "backend"
    backend.mkdir()
    (backend / ".env").write_text("LLM_MODEL=fallback-model\n")
    if mode != "fallback":
        (backend / ".env.ai.ppt.generator.local").write_text("LLM_MODEL=local-model\n")
    deploy = tmp_path / "deploy"
    deploy.mkdir()
    (deploy / ".env.production").write_text("LLM_MODEL=production-model\n")
    monkeypatch.setattr(paths, "BACKEND_DIR", backend)
    monkeypatch.setattr(paths, "REPO_ROOT", tmp_path)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    if mode == "production":
        monkeypatch.setenv("APP_ENV", "production")
    settings = runpy.run_path(str(config_path))["Settings"]()
    assert settings.llm_model == f"{mode}-model"
