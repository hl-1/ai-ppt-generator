import asyncio

import pytest
from langchain_core.tools import tool

from app.modules.agents.runtime import ExecutionContext, ToolResult, invoke_direct_tool


@pytest.mark.parametrize("success", [True, False])
async def test_direct_domain_tool_records_its_actual_result(success):
    events = []

    async def record(kind, data, state):
        events.append((kind, dict(data)))

    @tool
    async def generate_outline():
        """Return a validated domain outcome without network or database access."""
        assert [kind for kind, _ in events] == ["tool_started"]
        return ToolResult(ok=success, code="ok" if success else "invalid_outline")

    context = ExecutionContext(skill=None, record=record)
    result = await invoke_direct_tool(context, generate_outline)

    assert result.ok is success
    assert context.usage["tool_calls"] == 1
    assert [kind for kind, _ in events] == ["tool_started", "tool_completed"]
    assert events[1][1]["tool"] == "generate_outline"
    assert events[1][1]["ok"] is success
    assert events[1][1]["code"] == ("ok" if success else "invalid_outline")


@pytest.mark.parametrize("error", [asyncio.CancelledError(), ValueError("invalid outline")])
async def test_interrupted_domain_tool_never_records_success(error):
    events = []

    async def record(kind, data, state):
        events.append(kind)

    @tool
    async def generate_outline():
        """Stop before producing a result."""
        raise error

    context = ExecutionContext(skill=None, record=record)
    with pytest.raises(type(error)):
        await invoke_direct_tool(context, generate_outline)
    assert events == ["tool_started"]
