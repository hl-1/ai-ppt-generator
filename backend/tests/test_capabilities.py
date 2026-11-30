import pytest

from app.core.capabilities import capabilities, presentation_methods


def test_catalog_exposes_only_implemented_user_entry_points():
    entries = capabilities()
    assert len(entries) >= 14
    assert {item["id"] for item in entries if item["user_invocable"]} == {
        "baoyu-slide-deck",
        "codex-ppt",
        "document-workflow",
        "local-file-workflow",
    }
    assert [item["id"] for item in presentation_methods()] == [
        "native",
        "baoyu-slide-deck",
        "codex-ppt",
    ]
    assert not next(item for item in entries if item["id"] == "slide-content")["invocation"]


def test_invalid_execution_entry_cannot_be_listed(monkeypatch):
    from app.core import capabilities as module

    monkeypatch.setattr(
        module,
        "skill_catalog",
        lambda: {
            "slide-content": {
                "description": "内部文案",
                "invocation": {"name": "错误入口", "executor": "document"},
            }
        },
    )
    with pytest.raises(ValueError, match="没有实现"):
        capabilities()
