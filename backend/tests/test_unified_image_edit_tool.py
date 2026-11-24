"""Single and batch changes use one scoped mutation Tool with per-page rollback."""

import uuid
from types import SimpleNamespace

from app.modules.agents.adapters import build_tools
from app.modules.agents.runtime import ExecutionContext, execution_context
from app.modules.image_decks import edit_tools
from tests.test_local_citation_repair import citation_png


async def test_unified_tool_groups_actions_by_page_and_rolls_back_failed_page(monkeypatch):
    data = citation_png()
    monkeypatch.setattr(edit_tools, "load_image", lambda _: data)
    stored = []
    monkeypatch.setattr(
        edit_tools, "store_image", lambda **kwargs: stored.append(kwargs["data"]) or "candidate.png"
    )
    rect = dict(x=58 / 1280, y=648 / 720, width=94 / 1280, height=34 / 720)
    original = {"url": "", "width": 1280, "height": 720}
    run = SimpleNamespace(
        project_id=uuid.uuid4(),
        input={
            "image_action": "edit",
            "edit_tool_version": 2,
            "user_id": str(uuid.uuid4()),
            "targets": ["page-a", "page-b"],
            "originals": {key: {"version": original} for key in ["page-a", "page-b"]},
            "edit_targets": [
                {"page_id": key, "selections": [rect]} for key in ["page-a", "page-b"]
            ],
        },
    )
    context = ExecutionContext(skill=None)
    token = execution_context.set(context)
    try:
        tools = build_tools(run, {})
        assert [tool.name for tool in tools] == ["inspect_slide_text", "edit_slide_regions"]
        mutate = tools[1]
        denied = await mutate.ainvoke(
            {"edits": [{"page_id": "other-page", "region_ids": ["selection-1"], "action": "erase"}]}
        )
        assert not denied["ok"] and not stored
        result = await mutate.ainvoke(
            {
                "edits": [
                    {"page_id": "page-a", "region_ids": ["selection-1"], "action": "erase"},
                    {"page_id": "page-a", "region_ids": ["not-selected"], "action": "erase"},
                    {
                        "page_id": "page-b",
                        "region_ids": ["selection-1"],
                        "action": "replace",
                        "replacement_text": "新文字",
                    },
                ]
            }
        )
        assert result["ok"] and not result["all_ok"]
        assert [page["ok"] for page in result["results"]] == [False, True]
        state = context.state["image_edit_batch"]
        assert state["pages"]["page-a"]["operations"] == []
        assert "preview_url" not in state["pages"]["page-a"]
        assert state["pages"]["page-b"]["operations"][0]["replacement_text"] == "新文字"
        retry = await mutate.ainvoke(
            {"edits": [{"page_id": "page-a", "region_ids": ["selection-1"], "action": "erase"}]}
        )
        assert retry["all_ok"] and "page-a" not in state["errors"]
    finally:
        execution_context.reset(token)
