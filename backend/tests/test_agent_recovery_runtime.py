"""Scripted tool observations exercise correction, dependency safety and bounded recovery."""

import copy
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import tool

from app.modules.agents.react_capabilities import page_scope, validate_page_scope
from app.modules.agents.runtime import (
    BudgetExhausted,
    ExecutionContext,
    ToolRecoveryExhausted,
    execution_context,
    model_reservation,
    tool_loop,
)
from tests.test_agents import Model


def response(*calls):
    return AIMessage(
        content="",
        tool_calls=[
            {"name": name, "args": args, "id": str(i), "type": "tool_call"}
            for i, (name, args) in enumerate(calls)
        ],
    )


async def execute(model, tools, candidate, *, context=None, rounds=12):
    skill = SimpleNamespace(tools=[t.name for t in tools])
    context = context or ExecutionContext(skill=skill, max_tokens=1_000_000)
    token = execution_context.set(context)
    try:
        return await tool_loop(
            model=model,
            tools=tools,
            messages=[],
            skill=skill,
            snapshot=lambda: copy.deepcopy(candidate),
            restore=lambda value: (candidate.clear(), candidate.update(value)),
            stop_when=lambda: candidate.get("submitted"),
            require_submission=True,
            max_rounds=rounds,
        )
    finally:
        execution_context.reset(token)


async def test_invalid_delegation_corrects_next_round_and_skips_only_dependent_calls():
    candidate, delegated = {}, []

    @tool
    def delegate_task(stage: str, task_key: str, page_ids: list[str], dependency_keys: list[str]):
        """Create a scripted task with production scope constraints."""
        validate_page_scope(stage, page_ids, ["p2"])
        delegated.append(task_key)
        return {"task_key": task_key}

    @tool
    def submit_result():
        """Commit the accepted coordinator result."""
        candidate["submitted"] = True
        return {}

    model = Model(
        [
            response(
                (
                    "delegate_task",
                    dict(
                        stage="content_plan_review",
                        task_key="review",
                        page_ids=["p2"],
                        dependency_keys=[],
                    ),
                ),
                (
                    "delegate_task",
                    dict(
                        stage="content_batch",
                        task_key="dependent",
                        page_ids=["p2"],
                        dependency_keys=["review"],
                    ),
                ),
                (
                    "delegate_task",
                    dict(
                        stage="visual_system",
                        task_key="independent",
                        page_ids=[],
                        dependency_keys=[],
                    ),
                ),
            ),
            response(
                (
                    "delegate_task",
                    dict(
                        stage="content_plan_review",
                        task_key="review",
                        page_ids=[],
                        dependency_keys=[],
                    ),
                )
            ),
            response(("submit_result", {})),
        ]
    )
    assert await execute(model, [delegate_task, submit_result], candidate) == "completed"
    assert delegated == ["independent", "review"]
    # The model sees actionable scope feedback and the skipped dependency.
    # Checkpoints retain all observations for a future recovery.


async def test_repeated_invalid_call_is_bounded_and_preserves_observations():
    @tool
    def submit_result():
        """Reject invalid results."""
        raise ValueError("quote must exactly match source")

    context = ExecutionContext(skill=SimpleNamespace(tools=["submit_result"]))
    with pytest.raises(ToolRecoveryExhausted, match="quote"):
        await execute(
            Model([response(("submit_result", {}))] * 3), [submit_result], {}, context=context
        )
    assert context.state["failure"]["code"] == "invalid_arguments"
    messages = context.state["loops"]["edit"]["messages"]
    assert sum(m["type"] == "tool" for m in messages) == 3


async def test_rejected_delegations_cannot_evade_limit_by_renaming_tasks():
    @tool
    def delegate_task(stage: str, task_key: str, page_ids: list[str], instruction: str):
        """Reject an exhausted page repair regardless of its task name."""
        raise ValueError("当前页面已达到该阶段的修复轮次上限")

    context = ExecutionContext(skill=SimpleNamespace(tools=["delegate_task"]))
    calls = [
        response(
            (
                "delegate_task",
                {
                    "stage": "content_batch",
                    "task_key": f"repair-{i}",
                    "page_ids": ["p2"],
                    "instruction": f"rephrased repair {i}",
                },
            )
        )
        for i in range(6)
    ]
    with pytest.raises(ToolRecoveryExhausted, match="修复轮次上限"):
        await execute(Model(calls), [delegate_task], {}, context=context)
    assert context.usage["model_calls"] == 3


async def test_read_transient_failure_retries_once_and_counts_attempts():
    candidate, calls = {}, []

    @tool
    def get_task_results():
        """Read task results without side effects."""
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionError("temporary")
        candidate["submitted"] = True
        return {}

    context = ExecutionContext(skill=SimpleNamespace(tools=["get_task_results"]))
    assert (
        await execute(
            Model([response(("get_task_results", {}))]),
            [get_task_results],
            candidate,
            context=context,
        )
        == "completed"
    )
    assert len(calls) == context.usage["tool_calls"] == 2


async def test_budget_keeps_true_reason_and_rounds_have_distinct_code():
    skill = SimpleNamespace(tools=[])
    context = ExecutionContext(skill=skill, max_tokens=1)
    with pytest.raises(BudgetExhausted) as failure:
        await execute(Model([]), [], {}, context=context)
    assert failure.value.details == context.state["failure"]
    assert failure.value.details["code"] == "tokens"
    assert failure.value.details["requested"] > 1
    context = ExecutionContext(skill=skill)
    with pytest.raises(BudgetExhausted) as failure:
        await execute(Model([AIMessage(content="done")]), [], {}, context=context, rounds=1)
    assert failure.value.details["code"] == "rounds"
    assert failure.value.details["used"] == 1


def test_reservation_ignores_hidden_metadata_but_includes_tool_schema():
    plain = AIMessage(content="result")
    metadata = plain.model_copy(update={"additional_kwargs": {"reasoning": "x" * 100_000}})
    assert model_reservation([plain]) == model_reservation([metadata])
    assert page_scope("content_plan_review")["max"] == 0
    assert page_scope("content_batch")["max"] == 3
    with pytest.raises(ValueError, match="page_ids"):
        validate_page_scope("content_plan_review", ["p2"], ["p2"])


async def test_search_returns_current_snippets_and_retains_exact_source(monkeypatch):
    from app.modules.agents import adapters
    from app.modules.agents.react_execution import RoleTools
    from app.modules.agents.registry import load_agent

    sources = [
        {"ref": "S1:1", "text": "alpha " * 500, "content_hash": "v1"},
        {"ref": "S1:2", "text": "beta original quote", "content_hash": "v1"},
    ]
    calls = []

    @tool
    def search_project_sources(query: str):
        """Search versioned test sources."""
        calls.append(query)
        return {"matches": [s for s in sources if query in s["text"]]}

    monkeypatch.setattr(adapters, "build_tools", lambda *_: [search_project_sources])
    spec = load_agent("researcher")
    skill = spec.skills["material-research"]
    context = ExecutionContext(skill=skill, role_spec=spec)
    token = execution_context.set(context)
    try:
        root = SimpleNamespace(input={"sources": sources}, input_hash="snapshot-v1", instruction="")
        run = SimpleNamespace(
            agent_spec=spec.model_dump(),
            skill=skill.model_dump(),
            skill_name=skill.name,
            stage="evidence",
            input={},
        )
        role = RoleTools(run, root, [], {})
        tools = {t.name: t for t in role.tools()}
        first = await tools["search_project_sources"].ainvoke({"query": "alpha"})
        second = await tools["search_project_sources"].ainvoke({"query": "beta"})
        cached = await tools["search_project_sources"].ainvoke({"query": "beta"})
        exact = await tools["read_task_artifact"].ainvoke({"source_ref": "S1:1"})
        assert len(first["entries"][0]["text"]) <= 1200
        assert [s["ref"] for s in second["entries"]] == ["S1:2"]
        assert cached["cached"] and cached["new_evidence"] == 0
        assert calls == ["alpha", "beta"]
        assert exact["source"]["text"] == sources[0]["text"]
        assert len(role.candidate["observed_sources"]) == 2
        root.input_hash = "snapshot-v2"
        await tools["search_project_sources"].ainvoke({"query": "beta"})
        assert calls == ["alpha", "beta", "beta"]
    finally:
        execution_context.reset(token)
