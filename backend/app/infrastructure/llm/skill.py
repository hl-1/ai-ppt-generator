"""Independent Responses model for the two image-deck skills; never use LLM_* keys."""

import json
from pathlib import Path
from urllib.parse import urlparse

import httpx
from langchain_openai import ChatOpenAI

from app.core.config import get_settings

SKILL_METHODS = frozenset({"baoyu-slide-deck", "codex-ppt"})


def skill_api_key() -> str:
    settings = get_settings()
    if settings.skill_llm_api_key.strip():
        return settings.skill_llm_api_key
    if (
        settings.app_env != "production"
        and urlparse(settings.skill_llm_base_url).hostname == "codex.wlbclub.com"
    ):
        try:
            key = json.loads((Path.home() / ".codex/auth.json").read_text()).get("OPENAI_API_KEY")
            return key if isinstance(key, str) else ""
        except (OSError, ValueError):
            pass
    return ""


def skill_model_config() -> dict:
    settings = get_settings()
    return {
        "base_url": settings.skill_llm_base_url.rstrip("/"),
        "model": settings.skill_llm_model,
        "wire_api": "responses",
        "timeout_seconds": settings.skill_llm_timeout_seconds,
        "streaming": settings.skill_llm_streaming,
        "reasoning_effort": settings.skill_llm_reasoning_effort,
    }


def create_skill_chat_model(
    config: dict | None = None, *, http_async_client: httpx.AsyncClient | None = None
) -> ChatOpenAI:
    config = config or skill_model_config()
    return ChatOpenAI(
        model=config["model"],
        base_url=config["base_url"],
        api_key=skill_api_key() or "not-configured",
        use_responses_api=True,
        reasoning={"effort": config["reasoning_effort"]},
        store=False,
        timeout=config.get("timeout_seconds", get_settings().skill_llm_timeout_seconds),
        stream_chunk_timeout=config.get(
            "timeout_seconds", get_settings().skill_llm_timeout_seconds
        ),
        max_tokens=16384,
        max_retries=0,
        http_async_client=http_async_client,
        streaming=config.get("streaming", get_settings().skill_llm_streaming),
    )
