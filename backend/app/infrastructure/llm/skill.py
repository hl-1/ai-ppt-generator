"""Responses profiles for image decks and the optional project-wide model."""

import json
from pathlib import Path
from urllib.parse import urlparse

import httpx
from langchain_openai import ChatOpenAI

from app.core.config import Settings, get_settings
from app.core.model_selection import selected_unified_model

SKILL_METHODS = frozenset({"baoyu-slide-deck", "codex-ppt"})


def _responses_api_key(settings: Settings, key: str, configured_url: str, url: str) -> str:
    if key.strip() and configured_url.rstrip("/") == url.rstrip("/"):
        return key
    parsed = urlparse(url)
    if settings.app_env != "production" and (parsed.scheme, parsed.hostname) == (
        "https",
        "codex.wlbclub.com",
    ):
        try:
            key = json.loads((Path.home() / ".codex/auth.json").read_text()).get("OPENAI_API_KEY")
            return key if isinstance(key, str) else ""
        except (OSError, ValueError):
            pass
    return ""


def unified_api_key(settings: Settings, config: dict) -> str:
    return _responses_api_key(
        settings, settings.unified_llm_api_key, settings.unified_llm_base_url, config["base_url"]
    )


def skill_api_key(config: dict | None = None) -> str:
    settings = get_settings()
    config = config or skill_model_config()
    if config.get("profile") == "unified":
        return unified_api_key(settings, config)
    return _responses_api_key(
        settings, settings.skill_llm_api_key, settings.skill_llm_base_url, config["base_url"]
    )


def unified_model_config(settings: Settings) -> dict | None:
    model = selected_unified_model(settings)
    if model is None:
        return None
    return {
        "profile": "unified",
        "base_url": settings.unified_llm_base_url.rstrip("/"),
        "model": model,
        "wire_api": "responses",
        "timeout_seconds": settings.unified_llm_timeout_seconds,
        "streaming": settings.skill_llm_streaming,
        "reasoning_effort": settings.unified_llm_reasoning_effort,
    }


def skill_model_config(*, fixed_delivery: bool = False) -> dict:
    settings = get_settings()
    unified = unified_model_config(settings)
    if unified is not None:
        return unified
    return {
        "base_url": settings.skill_llm_base_url.rstrip("/"),
        "model": settings.skill_llm_model,
        "wire_api": "responses",
        "timeout_seconds": settings.skill_llm_timeout_seconds,
        "streaming": settings.skill_llm_streaming,
        "reasoning_effort": (
            settings.skill_delivery_reasoning_effort
            if fixed_delivery
            else settings.skill_llm_reasoning_effort
        ),
    }


def create_skill_chat_model(
    config: dict | None = None, *, http_async_client: httpx.AsyncClient | None = None
) -> ChatOpenAI:
    config = config or skill_model_config()
    return create_responses_model(
        config, skill_api_key(config), http_async_client=http_async_client
    )


def create_responses_model(
    config: dict, api_key: str, *, http_async_client: httpx.AsyncClient | None = None
) -> ChatOpenAI:
    settings = get_settings()
    timeout = config.get("timeout_seconds", settings.skill_llm_timeout_seconds)
    return ChatOpenAI(
        model=config["model"],
        base_url=config["base_url"],
        api_key=api_key or "not-configured",
        use_responses_api=True,
        reasoning={"effort": config["reasoning_effort"]},
        store=False,
        timeout=timeout,
        stream_chunk_timeout=timeout,
        max_tokens=16384,
        max_retries=0,
        http_async_client=http_async_client,
        streaming=config.get("streaming", settings.skill_llm_streaming),
    )
