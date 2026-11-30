"""Request capacity, shared task allowances, and bounded recovery for document work."""

import asyncio
import json
import re
from functools import lru_cache

from langchain_core.messages import AIMessage, ToolMessage


@lru_cache(maxsize=1)
def _encoding():
    try:
        import tiktoken

        return tiktoken.get_encoding("o200k_base")
    except Exception:
        return None


def token_count(text):
    encoding = _encoding()
    return len(encoding.encode(text, disallowed_special=())) if encoding else len(text.encode())


def classify_error(error):
    """Never expose provider bodies, URLs, prompts or credentials as error messages."""
    status = getattr(error, "status_code", None)
    code = getattr(error, "code", None)
    name = type(error).__name__
    if code in {"insufficient_quota", "credits_exhausted", "billing_hard_limit_reached"}:
        return "credits_exhausted", "模型服务额度不足", False
    if isinstance(error, ValueError) and str(error) in {
        "No generations found in stream.",
        "No generation chunks were returned",
    }:
        return "empty_stream", "模型流式响应为空", True
    if code in {"context_length_exceeded", "context_window_exceeded"}:
        return "context_capacity", "本次请求超过模型上下文容量", True
    if isinstance(error, TimeoutError) or "Timeout" in name:
        return "model_timeout", "模型请求超时", True
    if isinstance(error, ConnectionError) or "Connection" in name:
        return "model_unavailable", "模型连接暂时不可用", True
    if status == 429:
        return "rate_limited", "模型服务暂时限流", True
    if status and status >= 500:
        return "model_unavailable", "模型服务暂时不可用", True
    return "model_request_failed", "模型请求被拒绝或返回异常", False


def _brief(value, query):
    """Keep source positions and selected verbatim excerpts; never invent a summary."""
    if isinstance(value, dict):
        result = {}
        for key, child in value.items():
            if key in {"matches", "nodes", "blocks", "pages", "slides", "lines", "records"}:
                result[key] = [_brief(item, query) for item in child[:12]]
            elif (
                key in {"text", "value", "message"} and isinstance(child, str) and len(child) > 800
            ):
                words = re.findall(r"[A-Za-z_][A-Za-z_0-9]+", query)
                for phrase in re.findall(r"[\u4e00-\u9fff]+", query):
                    words.extend(phrase[i : i + 2] for i in range(len(phrase) - 1))
                words = words[:48]
                chunks = [child[i : i + 400] for i in range(0, len(child), 400)]
                ranked = sorted(
                    enumerate(chunks),
                    key=lambda p: (-sum(word.lower() in p[1].lower() for word in words), p[0]),
                )[:2]
                if not any(word.lower() in child.lower() for word in words) and len(chunks) > 1:
                    ranked = [(0, chunks[0]), (len(chunks) - 1, chunks[-1])]
                result[key] = "\n".join(text for _, text in sorted(ranked))
                result["excerpted"] = True
            elif key == "data" and isinstance(child, dict):
                result[key] = _brief(child, query)
            elif key in {"rows", "shapes", "segments"}:
                result["omitted_structure"] = "原结构仍保留，可使用原位置重新读取"
            else:
                result[key] = _brief(child, query)
        return result
    if isinstance(value, list):
        return [_brief(item, query) for item in value[:12]]
    return value


async def compact_messages(context, messages, *, force=False):
    tools = [i for i, message in enumerate(messages) if isinstance(message, ToolMessage)]
    changed = False
    query = context.state.get("task_instruction", "")
    keep_recent = 0 if force else 2
    candidates = tools if not keep_recent else tools[:-keep_recent]
    for index in candidates:
        message = messages[index]
        if not isinstance(message.content, str) or len(message.content) < 2000:
            continue
        try:
            value = json.loads(message.content)
        except (ValueError, TypeError):
            continue
        if isinstance(value, dict) and value.get("context_excerpt"):
            continue
        brief = _brief(value, query)
        if isinstance(brief, dict):
            brief["context_excerpt"] = True
            brief["notice"] = "这是原读取结果的节选；完整内容仍可按文件版本和位置回读。"
        encoded = json.dumps(brief, ensure_ascii=False, default=str)
        if len(encoded) >= len(message.content):
            continue
        context.state.setdefault("observations", {})[message.tool_call_id] = message.content
        messages[index] = message.model_copy(update={"content": encoded})
        changed = True
    for index, message in enumerate(messages[:-1]):
        if (
            not isinstance(message, AIMessage)
            or message.tool_calls
            or not isinstance(message.content, str)
        ):
            continue
        if len(message.content) < 4000:
            continue
        # Old answers and attached material are observations. User instructions stay intact.
        prefix, separator, raw = message.content.partition("以下为服务端绑定的资料数据：\n")
        if separator:
            try:
                compact = (
                    prefix
                    + separator
                    + json.dumps(_brief(json.loads(raw), query), ensure_ascii=False)
                )
            except ValueError:
                continue
        else:
            compact = _brief({"text": message.content}, query)["text"]
        if len(compact) < len(message.content):
            context.state.setdefault("observations", {})[f"history-{index}"] = message.content
            messages[index] = message.model_copy(update={"content": compact})
            changed = True
    if changed:
        await context.emit(
            "context_compacted", {"message": "已整理较早的读取结果，保留来源和续读位置"}
        )
    return changed


def unfinished_reads(context):
    progress = list(context.state.get("reading_progress", {}).values())
    incomplete = [entry for entry in progress if not entry.get("complete")]
    visited = {
        entry["file_id"]
        for entry in progress
        if entry.get("pages") is None or entry.get("whole_file")
    }
    incomplete.extend(
        {"file_id": file_id, "filename": name, "next_cursor": None}
        for file_id, name in context.state.get("reading_targets", {}).items()
        if file_id not in visited
    )
    return incomplete


def reading_characters(context, maximum=14000):
    if not context or not context.state.get("context_policy"):
        return maximum
    policy = context.state["context_policy"]
    available = min(
        policy["read_tokens"],
        max(256, policy.get("available_input", policy["window_tokens"] // 3)),
    )
    # Four tokens per character covers escaping and metadata even without a tokenizer.
    return max(512, min(maximum, available // 2))


async def invoke_document_model(
    context, model, messages, *, tools=(), phase="work", output_tokens=4096, invoke_options=None
):
    from app.modules.agents.runtime import BudgetExhausted, model_reservation

    policy = context.state.get("context_policy")
    tools = list(tools)
    invoke_options = dict(invoke_options or {})
    retries = policy.get("recovery_attempts", 2) if policy else 0
    key = f"{phase}:model"
    attempts = context.state.setdefault("recovery_usage", {}).get(key, 0)
    recovered = False
    while True:
        if policy:
            window = policy["window_tokens"]
            requested = model_reservation(messages, output_tokens, tools)
            if requested > window * 0.8:
                await compact_messages(context, messages)
                requested = model_reservation(messages, output_tokens, tools)
            if requested > window:
                await compact_messages(context, messages, force=True)
                requested = model_reservation(messages, output_tokens, tools)
            if requested > window:
                raise BudgetExhausted(
                    "必要内容超过单次模型上下文容量",
                    code="context_capacity",
                    used=requested,
                    limit=window,
                )
            reserve = policy["finish_tokens"] if phase == "preparation" else 0
            max_calls = context.max_model_calls - (2 if phase == "preparation" else 0)
            if (
                context.usage["tokens"] + requested + reserve > context.max_tokens
                or context.usage["model_calls"] >= max_calls
            ):
                raise BudgetExhausted(
                    "已预留回答额度，停止扩展读取",
                    code="preparation_budget",
                    used=context.usage["tokens"],
                    limit=context.max_tokens,
                )
            if (
                phase == "preparation"
                and context.usage["tokens"] + requested > policy["preparation_tokens"]
            ):
                raise BudgetExhausted(
                    "取材阶段额度已用完，保留已有资料继续处理", code="preparation_budget"
                )
            if phase == "preparation" and context.elapsed >= context.timeout_seconds * 0.55:
                raise BudgetExhausted(
                    "已为最终处理预留时间，结束补充取材", code="preparation_budget"
                )
            policy["available_input"] = max(256, window - requested)
        reserved = model_reservation(messages, output_tokens, tools)
        await context.before_model(
            reserved,
            message="正在判断资料需求"
            if phase == "preparation"
            else "正在回复"
            if phase == "answer"
            else "正在整理内容",
            phase=phase,
        )
        try:
            timeout = min(
                60 if phase == "preparation" else 120,
                max(1, context.timeout_seconds - context.elapsed),
            )
            async with asyncio.timeout(timeout):
                response = await model.ainvoke(messages, **invoke_options)
        except Exception as error:
            await context.model_failed()
            code, message, retryable = classify_error(error)
            await context.emit(
                "model_completed",
                {"ok": False, "code": code, "message": message, "retryable": retryable},
            )
            if not retryable or attempts >= retries:
                raise
            if code == "empty_stream":
                invoke_options["stream"] = False
            if code == "context_capacity":
                if not await compact_messages(context, messages, force=True):
                    raise
                if policy:
                    policy["window_tokens"] = min(
                        policy["window_tokens"], max(1024, reserved - output_tokens)
                    )
            attempts += 1
            recovered = True
            context.state["recovery_usage"][key] = attempts
            await context.emit(
                "recovery_started",
                {"code": code, "attempt": attempts, "message": message + "，正在调整后重试"},
            )
            await asyncio.sleep(min(2 ** (attempts - 1), 4))
            continue
        await context.after_model(response, reserved)
        if recovered:
            await context.emit("recovery_completed", {"message": "模型请求已恢复，继续处理"})
        return response
