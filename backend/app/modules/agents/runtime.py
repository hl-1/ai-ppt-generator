"""Bounded tool execution shared by synchronous and durable task entry points."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from langchain_core.messages import (
    HumanMessage,
    SystemMessage,
    ToolMessage,
    messages_from_dict,
    messages_to_dict,
)
from pydantic import BaseModel, Field, ValidationError

from app.infrastructure.llm.errors import InvalidSlideEditOutputError

Record = Callable[[str, dict, dict], Awaitable[None]]

EMPTY_STREAM_ERRORS = {"No generations found in stream.", "No generation chunks were returned"}
EMPTY_EDIT_RESPONSE = "模型未返回修改方案，请重新发送。原图已保留。"


class BudgetExhausted(InvalidSlideEditOutputError):
    def __init__(self, message, *, code="budget_exhausted", used=None, requested=None, limit=None):
        super().__init__(message)
        self.details = {"code": code, "message": message}
        self.details.update(
            {
                k: v
                for k, v in {"used": used, "requested": requested, "limit": limit}.items()
                if v is not None
            }
        )


class ToolRecoveryExhausted(ValueError):
    """Stop repeated invalid or unrecoverable calls while retaining observations."""


def model_reservation(messages, output_tokens=4096, tools=()):
    """Estimate request content, excluding provider metadata and hidden reasoning."""
    payload = [
        {
            "role": item["type"],
            **{
                k: v
                for k, v in item["data"].items()
                if k in {"content", "tool_calls", "tool_call_id"}
            },
        }
        for item in safe_messages(messages)
    ]
    schemas = [{"name": t.name, "description": t.description, "parameters": t.args} for t in tools]
    from app.modules.agents.context_budget import token_count

    size = token_count(json.dumps({"messages": payload, "tools": schemas}, ensure_ascii=False))
    return max(256, size) + output_tokens


class RunCancelled(Exception):
    pass


class ToolExecutionStopped(Exception):
    """An external outcome needs durable recovery, not another model-selected retry."""


class ToolResult(BaseModel):
    ok: bool
    code: str = "ok"
    retryable: bool = False
    data: Any = None
    artifacts: list[dict] = Field(default_factory=list)
    message: str = ""


@dataclass
class ExecutionContext:
    skill: Any
    role_spec: Any = None
    durable_run: Any = None
    record: Record | None = None
    state: dict = field(default_factory=dict)
    max_model_calls: int = 12
    max_tool_calls: int = 48
    max_tokens: int = 64_000
    timeout_seconds: int = 300
    started: float = field(default_factory=time.monotonic)
    finish_reason: str = "completed"

    @property
    def elapsed(self) -> float:
        return self.state.get("elapsed_seconds", 0) + time.monotonic() - self.started

    @property
    def usage(self) -> dict:
        return self.state.setdefault("usage", {"model_calls": 0, "tool_calls": 0, "tokens": 0})

    async def emit(self, kind: str, data: dict) -> None:
        if self.record:
            await self.record(kind, data, self.state)

    def check_budget(self) -> None:
        if self.elapsed >= self.timeout_seconds:
            raise BudgetExhausted(
                "任务达到耗时上限",
                code="time_limit",
                used=int(self.elapsed),
                limit=self.timeout_seconds,
            )

    async def before_model(
        self, estimated_tokens: int = 0, *, message: str = "正在整理内容", phase: str = "work"
    ) -> None:
        self.check_budget()
        if self.state.get("knowledge_context_id"):
            from app.modules.knowledge.context import validate_context

            await validate_context(
                self.state["knowledge_context_id"], self.state.get("knowledge_user_id")
            )
        if self.usage["model_calls"] >= self.max_model_calls:
            raise BudgetExhausted(
                "任务达到模型调用次数上限",
                code="model_calls",
                used=self.usage["model_calls"],
                limit=self.max_model_calls,
            )
        if self.usage["tokens"] + estimated_tokens > self.max_tokens:
            raise BudgetExhausted(
                "任务达到 Token 预算上限",
                code="tokens",
                used=self.usage["tokens"],
                requested=estimated_tokens,
                limit=self.max_tokens,
            )
        if self.durable_run:
            from app.modules.agents.budgets import reserve

            self.state["active_call_id"] = await reserve(
                self.durable_run, "model", estimated_tokens
            )
        self.usage["model_calls"] += 1
        # Reserve before the remote request. A crash cannot reset consumed budget.
        self.usage["tokens"] += estimated_tokens
        if self.state.get("context_policy"):
            self.state["active_model_phase"] = phase
            stage = self.state.setdefault("stage_usage", {}).setdefault(
                phase, {"model_calls": 0, "tokens": 0}
            )
            stage["model_calls"] += 1
            stage["tokens"] += estimated_tokens
        await self.emit("model_started", {"message": message, "usage": self.usage})

    async def after_model(
        self, response: Any, reserved: int = 0, *, output_limit: int | None = None
    ) -> None:
        usage = getattr(response, "usage_metadata", None) or {}
        actual = usage.get("total_tokens")
        metadata = getattr(response, "response_metadata", None) or {}
        details = {
            "output_limit": output_limit,
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "reasoning_tokens": (usage.get("output_token_details") or {}).get("reasoning"),
            "finish_reason": metadata.get("finish_reason"),
            "status": metadata.get("status"),
            "incomplete_reason": (metadata.get("incomplete_details") or {}).get("reason"),
        }
        if self.durable_run and self.state.get("active_call_id"):
            from app.modules.agents.budgets import settle

            await settle(
                self.durable_run,
                self.state.pop("active_call_id"),
                actual if isinstance(actual, int) else None,
                data={key: value for key, value in details.items() if value is not None},
            )
        if isinstance(actual, int):
            self.usage["tokens"] += actual - reserved
            if self.state.get("context_policy"):
                stage = self.state.get("stage_usage", {}).get(self.state.get("active_model_phase"))
                if stage:
                    stage["tokens"] += actual - reserved
        await self.emit("model_completed", {"ok": True, "usage": self.usage})

    async def model_failed(self) -> None:
        if self.durable_run and self.state.get("active_call_id"):
            from app.modules.agents.budgets import settle

            await settle(
                self.durable_run, self.state.pop("active_call_id"), status="outcome_unknown"
            )


execution_context: ContextVar[ExecutionContext | None] = ContextVar("agent_execution", default=None)


def normalize_tool_result(value: Any) -> ToolResult:
    if isinstance(value, ToolResult):
        return value
    if isinstance(value, str):
        failed = value.startswith("错误：")
        return ToolResult(
            ok=not failed,
            code="operation_rejected" if failed else "ok",
            retryable=failed,
            message=value,
        )
    if isinstance(value, dict):
        return ToolResult(
            ok=not value.get("error") and value.get("ok", True),
            code=value.get("code", "partial_read" if value.get("partial") else "ok"),
            message=value.get("message", ""),
            retryable=value.get("retryable", False),
            data=value,
        )
    return ToolResult(ok=True, data=value)


async def invoke_direct_tool(context: ExecutionContext, tool: Any) -> Any:
    """Record both sides of a domain tool call; interrupted calls stay unfinished."""
    context.usage["tool_calls"] += 1
    await context.emit("tool_started", {"tool": tool.name, "message": "正在执行生成流程"})
    value = await tool.ainvoke({})
    result = normalize_tool_result(value)
    await context.emit(
        "tool_completed",
        {
            "tool": tool.name,
            "ok": result.ok,
            "code": result.code,
            "message": result.message[:300],
        },
    )
    return value


async def tool_loop(
    *,
    model: Any,
    tools: list,
    messages: list,
    skill: Any,
    snapshot: Callable[[], dict],
    restore: Callable[[dict], None],
    phase: str = "edit",
    max_rounds: int = 4,
    retry_empty_stream: bool = False,
    tools_provider: Callable[[], list] | None = None,
    stop_when: Callable[[], bool] | None = None,
    require_submission: bool = False,
) -> str:
    context = execution_context.get() or ExecutionContext(skill=skill)
    allowed = context.role_spec.tools_for(skill) if context.role_spec else set(skill.tools)
    common_tools = []
    if (
        context.state.get("knowledge_context_id")
        and context.state.get("knowledge_tools_enabled", True)
        and not phase.startswith("document_repair_")
    ):
        import uuid

        from app.modules.knowledge.context import GUIDANCE, build_context_tools

        allowed |= {"search_knowledge", "read_knowledge"}
        common_tools = build_context_tools(
            uuid.UUID(str(context.state["knowledge_context_id"])),
            uuid.UUID(str(context.state["knowledge_user_id"])),
        )
    tool_map = {tool.name: tool for tool in [*tools, *common_tools] if tool.name in allowed}
    bound = model.bind_tools(list(tool_map.values()))
    checkpoint = context.state.setdefault("loops", {}).get(phase)
    rounds = 0
    pending: list = []
    failed_task_keys = set(checkpoint.get("failed_task_keys", [])) if checkpoint else set()
    use_non_streaming = bool(checkpoint and checkpoint.get("use_non_streaming"))
    if checkpoint:
        restore(checkpoint["candidate"])
        system = messages[0] if messages and messages[0].type == "system" else None
        messages = messages_from_dict(checkpoint["messages"])
        if require_submission and system and messages and messages[0].type == "system":
            messages[0] = system
        rounds = checkpoint["rounds"]
        pending = checkpoint.get("pending", [])

    if common_tools and not any(
        m.type == "system" and GUIDANCE in str(m.content) for m in messages
    ):
        if messages and messages[0].type == "system":
            messages = [
                messages[0].model_copy(
                    update={"content": str(messages[0].content) + "\n" + GUIDANCE}
                ),
                *messages[1:],
            ]
        else:
            messages = [SystemMessage(content=GUIDANCE), *messages]

    async def save(kind: str, data: dict) -> None:
        context.state.setdefault("loops", {})[phase] = {
            "messages": safe_messages(messages),
            "candidate": snapshot(),
            "rounds": rounds,
            "pending": pending,
            "failed_task_keys": sorted(failed_task_keys),
            **({"use_non_streaming": True} if use_non_streaming else {}),
        }
        await context.emit(kind, data)

    async def invoke_model(reserved: int):
        nonlocal use_non_streaming
        message = "正在整理内容"
        while True:
            if context.state.get("context_policy"):
                from app.modules.agents.context_budget import invoke_document_model

                return await invoke_document_model(
                    context,
                    bound,
                    messages,
                    tools=tool_map.values(),
                    invoke_options={"stream": False} if use_non_streaming else {},
                    output_tokens=getattr(model, "max_tokens", None) or 4096,
                )
            context.state["next_model_reservation"] = reserved
            await context.before_model(reserved, message=message)
            try:
                options = {"stream": False} if use_non_streaming else {}
                response = await asyncio.wait_for(
                    bound.ainvoke(messages, **options),
                    timeout=max(1, context.timeout_seconds - context.elapsed),
                )
            except BaseException as error:
                await context.model_failed()
                if (
                    not isinstance(error, ValueError)
                    or not retry_empty_stream
                    or str(error) not in EMPTY_STREAM_ERRORS
                ):
                    raise
                if use_non_streaming or getattr(model, "streaming", None) is False:
                    raise InvalidSlideEditOutputError(EMPTY_EDIT_RESPONSE) from error
                use_non_streaming = True
                message = "模型响应为空，正在重新请求"
                continue
            await context.after_model(response, reserved)
            if use_non_streaming and not response.tool_calls and not response.text.strip():
                raise InvalidSlideEditOutputError(EMPTY_EDIT_RESPONSE)
            return response

    try:
        while rounds < max_rounds or pending:
            context.check_budget()
            if stop_when and stop_when():
                return "completed"
            if tools_provider:
                active_tools = [*tools_provider(), *common_tools]
                allowed = (
                    context.role_spec.tools_for(context.skill)
                    if context.role_spec
                    else set(context.skill.tools)
                )
                if context.state.get("knowledge_context_id"):
                    allowed |= {"search_knowledge", "read_knowledge"}
                tool_map = {t.name: t for t in active_tools if t.name in allowed}
                bound = model.bind_tools(list(tool_map.values()))
            if not pending:
                policy = context.state.get("context_policy")
                if policy and (
                    context.state.get("finishing")
                    or context.usage["tokens"]
                    + model_reservation(messages, tools=tool_map.values())
                    + policy["finish_tokens"]
                    > context.max_tokens
                ):
                    context.state["finishing"] = True
                    context.state.setdefault("collection_limits", []).append(
                        "已达到扩展读取额度，回答仅覆盖已取得的内容。"
                    )
                    messages.append(
                        HumanMessage(
                            content="已预留最终回答额度。停止扩展读取，依据已有材料作答并说明未覆盖范围。"
                        )
                    )
                    tool_map = {}
                    bound = model
                reserved = model_reservation(
                    messages, getattr(model, "max_tokens", None) or 4096, tool_map.values()
                )
                response = await invoke_model(reserved)
                messages.append(response)
                rounds += 1
                pending = list(getattr(response, "tool_calls", None) or [])
                failed_task_keys.clear()
                await save("decision", {"message": "正在检查下一步操作", "round": rounds})
                if not pending:
                    if context.state.get("require_full_read") and not context.state.get(
                        "finishing"
                    ):
                        from app.modules.agents.context_budget import unfinished_reads

                        incomplete = unfinished_reads(context)
                        if incomplete:
                            signature = json.dumps(incomplete, sort_keys=True, ensure_ascii=False)
                            previous = context.state.get("no_progress", {})
                            count = (
                                previous.get("count", 0) + 1
                                if previous.get("signature") == signature
                                else 1
                            )
                            context.state["no_progress"] = {"signature": signature, "count": count}
                            if count >= 3:
                                context.state.setdefault("collection_limits", []).append(
                                    "文件未完整读取，已停止无进展的续读尝试。"
                                )
                                return "completed"
                            messages.append(
                                HumanMessage(
                                    content=(
                                        "用户要求完整总结或比较，尚有未读内容。"
                                        "请沿 next_cursor 续读，每章要点通过 notes 保存。"
                                        "不能将部分读取称为全文完成。"
                                        + json.dumps(incomplete, ensure_ascii=False)
                                    )
                                )
                            )
                            continue
                    if require_submission:
                        messages.append(
                            HumanMessage(
                                content=(
                                    "请根据工具结果继续，必须调用 submit_result "
                                    "提交可校验的成果或阻塞原因。"
                                )
                            )
                        )
                        await save("decision", {"message": "正在校验角色交付", "round": rounds})
                        continue
                    return "completed"
            while pending:
                context.check_budget()
                if tools_provider:
                    allowed = (
                        context.role_spec.tools_for(context.skill)
                        if context.role_spec
                        else set(context.skill.tools)
                    )
                    if context.state.get("knowledge_context_id"):
                        allowed |= {"search_knowledge", "read_knowledge"}
                    tool_map = {
                        t.name: t for t in [*tools_provider(), *common_tools] if t.name in allowed
                    }
                if context.usage["tool_calls"] >= context.max_tool_calls:
                    raise BudgetExhausted(
                        "任务达到工具调用次数上限",
                        code="tool_calls",
                        used=context.usage["tool_calls"],
                        limit=context.max_tool_calls,
                    )
                call = pending[0]
                name, args, call_id = call.get("name", ""), call.get("args", {}), call.get("id", "")
                context.usage["tool_calls"] += 1
                await save("tool_started", {"tool": name, "call_id": call_id, "round": rounds})
                before = snapshot()
                tool = tool_map.get(name)
                if failed_task_keys.intersection(args.get("dependency_keys") or []):
                    result = ToolResult(
                        ok=False,
                        code="upstream_failed",
                        retryable=True,
                        message="本轮依赖任务创建失败，请先修正前序委派，再安排本任务",
                    )
                elif tool is None:
                    result = ToolResult(
                        ok=False,
                        code="unknown_tool",
                        retryable=True,
                        message="该工具不在本次任务允许的范围内",
                    )
                else:
                    tool_reservation = None
                    try:
                        if require_submission and context.durable_run:
                            from app.modules.agents.budgets import reserve, settle

                            tool_reservation = await reserve(context.durable_run, "tool")
                        # Only read operations can be retried without duplicating side effects.
                        attempts = (
                            2
                            if name
                            in {
                                "search_project_sources",
                                "search_web",
                                "read_source",
                                "read_task_artifact",
                                "get_task_results",
                                "list_capabilities",
                                "read_document",
                                "read_knowledge",
                                "search_knowledge",
                            }
                            else 1
                        )
                        for attempt in range(attempts):
                            try:
                                value = await asyncio.wait_for(
                                    tool.ainvoke(args),
                                    timeout=min(
                                        900, max(1, context.timeout_seconds - context.elapsed)
                                    ),
                                )
                                result = normalize_tool_result(value)
                                break
                            except (ConnectionError, TimeoutError):
                                if attempt + 1 == attempts:
                                    raise
                                context.check_budget()
                                if tool_reservation:
                                    await settle(context.durable_run, tool_reservation)
                                    tool_reservation = None
                                if context.usage["tool_calls"] >= context.max_tool_calls:
                                    raise BudgetExhausted(
                                        "任务达到工具调用次数上限",
                                        code="tool_calls",
                                        used=context.usage["tool_calls"],
                                        limit=context.max_tool_calls,
                                    ) from None
                                context.usage["tool_calls"] += 1
                                if require_submission and context.durable_run:
                                    tool_reservation = await reserve(context.durable_run, "tool")
                                await save(
                                    "decision",
                                    {"message": "读取暂时失败，正在重试", "round": rounds},
                                )
                    except (RunCancelled, BudgetExhausted, ToolExecutionStopped):
                        raise
                    except (ValidationError, ValueError, TypeError) as error:
                        result = ToolResult(
                            ok=False,
                            code="invalid_arguments",
                            retryable=True,
                            message=(
                                str(error)[:1200]
                                if require_submission
                                else "工具参数不符合约定，请核对类型和必填字段"
                            ),
                        )
                    except TimeoutError:
                        if (
                            require_submission
                            and context.durable_run
                            and context.durable_run.stage in {"image", "assets"}
                        ):
                            raise ToolExecutionStopped(
                                "生图工具超时，先检查持久化请求结果再恢复"
                            ) from None
                        result = ToolResult(
                            ok=False, code="tool_timeout", retryable=True, message="工具执行超时"
                        )
                    except ConnectionError:
                        result = ToolResult(
                            ok=False,
                            code="tool_unavailable",
                            retryable=True,
                            message="工具暂时无法连接，请稍后重试或报告阻塞",
                        )
                    except Exception as error:
                        from app.modules.agents.budgets import CapacityDeferred

                        if isinstance(error, CapacityDeferred):
                            raise
                        result = ToolResult(
                            ok=False, code="tool_failed", message="工具执行失败，候选结果尚未提交"
                        )
                    finally:
                        if tool_reservation:
                            from app.modules.agents.budgets import settle

                            await settle(context.durable_run, tool_reservation)
                if not result.ok:
                    restore(before)
                    if name in {"delegate_task", "request_review"} and args.get("task_key"):
                        failed_task_keys.add(args["task_key"])
                elif args.get("task_key"):
                    failed_task_keys.discard(args["task_key"])
                messages.append(ToolMessage(content=result.model_dump_json(), tool_call_id=call_id))
                pending = pending[1:]
                await save(
                    "tool_completed",
                    {
                        "tool": name,
                        "call_id": call_id,
                        "round": rounds,
                        "ok": result.ok,
                        "code": result.code,
                        "message": result.message[:300],
                        "retryable": result.retryable,
                    },
                )
                if (require_submission or context.state.get("context_policy")) and not result.ok:
                    # Renaming a task or rephrasing its instruction cannot turn the
                    # same rejected delegation into a new recovery attempt.
                    failure_args = (
                        [args.get("stage"), sorted(args.get("page_ids") or []), result.message]
                        if name in {"delegate_task", "request_review"}
                        else args
                    )
                    key = hashlib.sha256(
                        json.dumps(
                            [name, failure_args], sort_keys=True, ensure_ascii=False
                        ).encode()
                    ).hexdigest()
                    failures = context.state.setdefault("tool_retry_counts", {})
                    failures[key] = failures.get(key, 0) + 1
                    if not result.retryable or failures[key] >= 3:
                        message = f"{name} 未能恢复：{result.message}；已保存执行记录，可调整后继续"
                        context.state["failure"] = {
                            "code": result.code,
                            "message": message,
                            "tool": name,
                        }
                        raise ToolRecoveryExhausted(message)
                if stop_when and stop_when():
                    # Finish the accepted action; never run later calls from the same response.
                    pending = []
                    await save("role_submitted", {"message": "角色成果已提交"})
                    return "completed"
        context.finish_reason = "budget_exhausted"
        error = BudgetExhausted(
            f"已达到本轮决策上限（{rounds}/{max_rounds} 轮），执行记录和候选成果已保存",
            code="rounds",
            used=rounds,
            limit=max_rounds,
        )
        context.state["failure"] = error.details
        if require_submission:
            raise error
        await save("budget_exhausted", error.details)
        return "budget_exhausted"
    except BudgetExhausted as error:
        context.finish_reason = "budget_exhausted"
        context.state["failure"] = error.details
        await save("budget_exhausted", error.details)
        if require_submission:
            raise
        return "budget_exhausted"


def candidate_key(issues: list[str]) -> str:
    import hashlib

    return hashlib.sha256(json.dumps(issues, ensure_ascii=False).encode()).hexdigest()[:16]


def safe_messages(messages: list) -> list[dict]:
    result = messages_to_dict(messages)
    for item in result:
        data = item["data"]
        data["additional_kwargs"] = {}
        data["response_metadata"] = {}
        # Some providers include reasoning in typed content parts.
        if isinstance(data.get("content"), list):
            data["content"] = [
                p for p in data["content"] if isinstance(p, str) or p.get("type") == "text"
            ]
    return result
