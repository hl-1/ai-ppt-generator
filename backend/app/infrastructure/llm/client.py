import base64
import json
from typing import TypeVar
from urllib.parse import urlparse

import httpx
from langchain_core.exceptions import OutputParserException
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.utils.json import parse_json_markdown
from langchain_openai import ChatOpenAI
from openai import APIError, APITimeoutError, LengthFinishReasonError
from pydantic import BaseModel, ValidationError

from app.core.config import Settings, get_settings
from app.infrastructure.llm.errors import (
    MODEL_ERROR_LABELS,
    NON_RETRYABLE_MODEL_ERRORS,
    InvalidModelOutputError,
    LLMNotConfiguredError,
    LLMTimeoutError,
    LLMUnavailableError,
    ModelOutputTruncatedError,
    safe_error_details,
)
from app.infrastructure.llm.normalization import model_output_feedback
from app.infrastructure.llm.skill import (
    create_responses_model,
    unified_api_key,
    unified_model_config,
)

T = TypeVar("T", bound=BaseModel)

# LCEL 负责一次结构化调用；有状态的校验/修复放在 LangGraph。
_PROMPT = ChatPromptTemplate.from_messages(
    [
        ("system", "{system}"),
        ("human", "{user}"),
    ]
)


def chat_model_config(settings: Settings | None = None) -> dict:
    cfg = settings or get_settings()
    unified = unified_model_config(cfg)
    if unified is not None:
        return unified
    return {
        "model": cfg.llm_model,
        "base_url": cfg.llm_base_url,
        "thinking_enabled": cfg.llm_thinking_enabled,
        "timeout": cfg.llm_timeout_seconds,
    }


def chat_api_key(settings: Settings | None = None, *, config: dict | None = None) -> str:
    cfg = settings or get_settings()
    config = config or chat_model_config(cfg)
    if config.get("profile") == "unified":
        return unified_api_key(cfg, config)
    return cfg.llm_api_key if config["base_url"].rstrip("/") == cfg.llm_base_url.rstrip("/") else ""


def create_chat_model(
    settings: Settings | None = None, *, config: dict | None = None
) -> ChatOpenAI:
    """创建原生工作流使用的模型，可恢复已保存的模型配置。"""
    cfg = settings or get_settings()
    config = config or chat_model_config(cfg)
    api_key = chat_api_key(cfg, config=config)
    if config.get("profile") == "unified":
        return create_responses_model(config, api_key)
    thinking = config["thinking_enabled"]
    kwargs: dict = {
        "model": config["model"],
        "api_key": api_key or "not-configured",
        "base_url": config["base_url"],
        "timeout": config["timeout"],
        # 工作流负责显式重试；避免客户端和任务叠加隐式重试。
        "max_retries": 0,
        "extra_body": {
            "thinking": {
                "type": "enabled" if thinking else "disabled",
            }
        },
    }
    provider_host = urlparse(config["base_url"]).hostname
    if provider_host in {"api.siliconflow.cn", "api.siliconflow.com"}:
        kwargs["extra_body"] = {"enable_thinking": thinking}
    elif (
        not thinking
        and config["model"] == "glm-5.3-flashx"
        and provider_host == "tokenhub.tencentmaas.com"
    ):
        # TokenHub FlashX rejects disabled thinking; use the model's supported default.
        kwargs.pop("extra_body")
        kwargs["reasoning_effort"] = "high"
    return ChatOpenAI(**kwargs)


class StructuredChatClient:
    """统一读取模型 JSON，再交给各业务结构规范化和校验。"""

    def __init__(
        self, *, model: BaseChatModel, api_key: str, credential_name: str = "LLM_API_KEY"
    ) -> None:
        self._model = model
        self._api_key = api_key
        self._credential_name = credential_name
        self.fatal_error_code: str | None = None
        self._fatal_error: Exception | None = None

    async def complete(
        self,
        schema: type[T],
        *,
        system: str,
        user: str,
        purpose: str,
        max_tokens: int | None = None,
        images: list[bytes] | None = None,
    ) -> T:
        if not self._api_key.strip():
            raise LLMNotConfiguredError(f"未配置 {self._credential_name}，无法{purpose}")
        if self.fatal_error_code:
            raise LLMUnavailableError(
                MODEL_ERROR_LABELS[self.fatal_error_code]
            ) from self._fatal_error

        from app.modules.agents.runtime import execution_context

        active_context = execution_context.get()
        if active_context and active_context.state.get("execution_policy") == "fixed-image-v1":
            stage = active_context.durable_run.stage
            if stage in {
                "content_plan_review",
                "content_batch_review",
                "dependency_review",
                "review_image",
                "sample_review",
            }:
                cfg = get_settings()
                # This stage budget includes reasoning and JSON. Legacy per-call
                # prose limits and the base model's 16K default must not clip it.
                max_tokens = cfg.skill_review_max_output_tokens
                if active_context.state.get("contract_retry"):
                    max_tokens = max(max_tokens, cfg.skill_review_retry_max_output_tokens)
            elif stage == "content_batch":
                cfg = get_settings()
                max_tokens = cfg.skill_content_max_output_tokens
                if active_context.state.get("contract_retry"):
                    max_tokens = max(max_tokens, cfg.skill_content_retry_max_output_tokens)
            else:
                cap = {
                    "outline_draft": 9000,
                    "content_baseline": 4000,
                    "visual_system": 3000,
                }.get(stage, 2500)
                max_tokens = min(max_tokens or cap, cap)
                if active_context.state.get("contract_retry"):
                    max_tokens = min(max_tokens * 2, 16384)
        model = (
            self._model
            if max_tokens is None
            else self._model.model_copy(update={"max_tokens": max_tokens})
        )
        if active_context and active_context.state.get("execution_policy") == "fixed-image-v1":
            model = model.model_copy(
                update={
                    "reasoning": {
                        "effort": active_context.state["text_model_config"]["reasoning_effort"]
                    }
                }
            )
        output_limit = max_tokens or getattr(model, "max_tokens", None)
        from app.modules.agents.runtime import EMPTY_STREAM_ERRORS, execution_context

        context = execution_context.get()
        if context and context.role_spec:
            system = (
                context.role_spec.instructions + "\n" + context.skill.instructions + "\n" + system
            )
        if context and context.state.get("task_instruction"):
            system += "\n当前用户任务要求：\n" + context.state["task_instruction"]
        # JSON mode guarantees JSON syntax, not the business schema. Keep the
        # current stage contract explicit, including when a frozen skill is reused.
        system += (
            "\n当前阶段只返回符合以下 JSON Schema 的完整 JSON 对象。"
            "技能中的其他交付格式仅适用于对应阶段，本次字段名称和类型以此结构为准：\n"
            + json.dumps(schema.model_json_schema(), ensure_ascii=False)
        )
        inputs = {"system": system, "user": user}
        if images:
            inputs = [
                SystemMessage(content=system),
                HumanMessage(
                    content=[
                        {"type": "text", "text": user},
                        *[
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": "data:image/png;base64,"
                                    + base64.b64encode(data).decode(),
                                    "detail": "high",
                                },
                            }
                            for data in images
                        ],
                    ]
                ),
            ]
        reserved = (
            max(256, (len(system) + len(user)) // 2)
            + (output_limit or 4096)
            + len(images or []) * 2048
        )
        try:
            for attempt in range(2):
                active_model = model.model_copy(update={"streaming": False}) if attempt else model
                chain = active_model.with_structured_output(
                    schema, method="json_mode", include_raw=True
                )
                if not images:
                    chain = _PROMPT | chain
                if context:
                    await context.before_model(reserved, message=f"正在{purpose}")
                try:
                    response = await chain.ainvoke(inputs)
                except BaseException as error:
                    if context:
                        await context.model_failed()
                    if not isinstance(error, ValueError) or str(error) not in EMPTY_STREAM_ERRORS:
                        raise
                    if attempt or getattr(model, "streaming", None) is False:
                        raise InvalidModelOutputError("模型未返回有效内容，请重试") from error
                else:
                    raw = response.get("raw") if isinstance(response, dict) else None
                    if context:
                        await context.after_model(raw, reserved, output_limit=output_limit)
                    incomplete = isinstance(raw, BaseMessage) and (
                        raw.response_metadata.get("finish_reason") == "length"
                        or raw.response_metadata.get("status") == "incomplete"
                    )
                    if not isinstance(raw, BaseMessage) or raw.text.strip() or incomplete:
                        break
                    if attempt or getattr(model, "streaming", None) is False:
                        raise InvalidModelOutputError("模型未返回有效内容，请重试")
                if context:
                    await context.emit(
                        "model_retry", {"message": "模型响应为空，正在改用非流式请求重试"}
                    )
            if not isinstance(raw, BaseMessage):
                raise InvalidModelOutputError("模型未返回可解析的内容")
            if raw.response_metadata.get("finish_reason") == "length" or (
                raw.response_metadata.get("status") == "incomplete"
                and (raw.response_metadata.get("incomplete_details") or {}).get("reason")
                == "max_output_tokens"
            ):
                raise ModelOutputTruncatedError(output_limit)
            if raw.response_metadata.get("status") == "incomplete":
                raise InvalidModelOutputError("模型返回未完成，未得到可校验的完整结果")
            content = raw.content
            if isinstance(content, list):
                content = "".join(
                    item if isinstance(item, str) else item.get("text", "")
                    for item in content
                    if isinstance(item, str)
                    or (
                        isinstance(item, dict)
                        and item.get("type") in {"text", "output_text"}
                        and isinstance(item.get("text"), str)
                    )
                )
            # Strict JSON decoding prevents a partial-output parser from accepting truncation.
            payload = parse_json_markdown(content, parser=json.loads)
            return schema.model_validate(payload)
        except (TimeoutError, httpx.TimeoutException, APITimeoutError) as error:
            raise LLMTimeoutError("模型请求超时") from error
        except (httpx.HTTPError, APIError) as error:
            code = safe_error_details(error)["error_code"]
            if code in NON_RETRYABLE_MODEL_ERRORS:
                self.fatal_error_code, self._fatal_error = code, error
            raise LLMUnavailableError("模型服务暂不可用") from error
        except LengthFinishReasonError as error:
            raise ModelOutputTruncatedError(output_limit) from error
        except InvalidModelOutputError:
            raise
        except json.JSONDecodeError as error:
            raise InvalidModelOutputError(
                f"模型返回 JSON 无法解析：{error.msg}，位置 {error.lineno}:{error.colno}"
            ) from error
        except (OutputParserException, ValidationError, ValueError) as error:
            raise InvalidModelOutputError(
                f"模型返回内容不符合约定结构：{model_output_feedback(error)}"
            ) from error
