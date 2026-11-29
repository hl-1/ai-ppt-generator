from types import SimpleNamespace

from httpx import ASGITransport, AsyncClient

from app.api.deps import get_current_user
from app.core import model_selection
from app.core.config import get_settings
from app.infrastructure.llm.client import chat_model_config
from app.infrastructure.llm.skill import skill_model_config
from app.main import create_app


async def test_local_menu_updates_new_work_and_current_work_keeps_its_model(monkeypatch, tmp_path):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "app_env", "development")
    monkeypatch.setattr(cfg, "unified_llm_enabled", True)
    monkeypatch.setattr(cfg, "unified_llm_model", "gpt-6.2-sol")
    monkeypatch.setattr(cfg, "unified_llm_selection_owner", "owner@example.com")
    monkeypatch.setattr(cfg, "unified_llm_selectable_models", ["gpt-6.2-sol"])
    selection_path = tmp_path / "selection"
    selection_path.write_text("gpt-6.2-astra\n")
    monkeypatch.setattr(model_selection, "SELECTION_PATH", selection_path)
    app = create_app()
    user = SimpleNamespace(email="guest@example.com")
    app.dependency_overrides[get_current_user] = lambda: user

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        endpoint = "/api/v1/model-selection"
        assert not (await client.get(endpoint)).json()["enabled"]
        assert (await client.put(endpoint, json={"model": "legacy"})).status_code == 403
        user.email = "owner@example.com"
        initial = (await client.get(endpoint)).json()
        assert initial["active"] == "gpt-6.2-sol"
        assert [(option["id"], option["reasoning_effort"]) for option in initial["options"]] == [
            ("gpt-6.2-sol", "low"),
            ("legacy", None),
        ]
        assert (await client.put(endpoint, json={"model": "gpt-6.2-astra"})).status_code == 422
        with model_selection.model_selection_scope(cfg):
            changed = await client.put(endpoint, json={"model": "legacy"})
            assert changed.json()["active"] == "legacy"
            assert chat_model_config()["model"] == "gpt-6.2-sol"
        assert chat_model_config() == skill_model_config()
        assert chat_model_config()["model"] == "deepseek-flash"
        assert (await client.put(endpoint, json={"model": "gpt-6.2-sol"})).json()["active"] == (
            "gpt-6.2-sol"
        )
        assert skill_model_config(fixed_delivery=True)["reasoning_effort"] == "low"


async def test_local_config_changes_update_menu_and_new_tasks_without_restart(
    monkeypatch, tmp_path
):
    from app.core import config
    from app.core.config import Settings

    cfg = get_settings()
    monkeypatch.setattr(config, "_model_source", config._model_source)
    monkeypatch.setattr(config, "_model_config_error", config._model_config_error)
    for field in config._model_fields:
        monkeypatch.setattr(cfg, field, getattr(cfg, field))
    monkeypatch.setenv("UNIFIED_LLM_ENABLED", "true")
    monkeypatch.delenv("UNIFIED_LLM_SELECTABLE_MODELS", raising=False)
    path = tmp_path / ".env"
    path.write_text(
        'UNIFIED_LLM_MODEL=gpt-6.2-sol\nUNIFIED_LLM_REASONING_EFFORT=low\nUNIFIED_LLM_SELECTION_OWNER=owner@example.com\nUNIFIED_LLM_SELECTABLE_MODELS=["gpt-6.2-sol"]\n'
    )
    monkeypatch.setitem(Settings.model_config, "env_file", path)
    cfg = get_settings()
    monkeypatch.setattr(cfg, "app_env", "development")
    monkeypatch.setattr(cfg, "unified_llm_selection_owner", "owner@example.com")
    monkeypatch.setattr(cfg, "unified_llm_selectable_models", ["gpt-6.2-sol"])
    monkeypatch.setattr(model_selection, "SELECTION_PATH", tmp_path / "selection")
    from app.core.config import refresh_model_settings

    refresh_model_settings(cfg)
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(email="owner@example.com")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        with model_selection.model_selection_scope(cfg):
            assert chat_model_config()["model"] == "gpt-6.2-sol"
            path.write_text(
                'UNIFIED_LLM_MODEL=gpt-6.1-sol\nUNIFIED_LLM_REASONING_EFFORT=high\nUNIFIED_LLM_SELECTION_OWNER=owner@example.com\nUNIFIED_LLM_SELECTABLE_MODELS=["gpt-6.1-sol"]\n'
            )
            state = (await client.get("/api/v1/model-selection")).json()
            assert state["active"] == "gpt-6.1-sol"
            assert state["reasoning_effort"] == "high"
            assert state["options"][0]["label"] == "6.1 Sol"
            assert chat_model_config()["model"] == "gpt-6.2-sol"
        assert chat_model_config()["model"] == "gpt-6.1-sol"
        path.write_text("UNIFIED_LLM_MODEL=\n")
        state = (await client.get("/api/v1/model-selection")).json()
        assert state["active"] == "gpt-6.1-sol" and state["config_error"]
