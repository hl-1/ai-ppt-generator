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
        assert chat_model_config()["model"] == cfg.llm_model
        assert skill_model_config()["model"] == cfg.skill_llm_model
        assert (await client.put(endpoint, json={"model": "gpt-6.2-sol"})).json()["active"] == (
            "gpt-6.2-sol"
        )
        assert skill_model_config(fixed_delivery=True)["reasoning_effort"] == "low"
