"""Opt-in native text-provider smoke, always run through scripts/test_local.py."""

import asyncio
import json
import os

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.config import get_settings
from app.core.paths import REPORTS_DIR
from app.infrastructure.database.session import async_session_factory
from app.main import app
from app.modules.agents.models import AgentRun
from tests.test_multi_agents import drain, start_native


@pytest.mark.skipif(
    os.environ.get("AIPPT_LIVE_AGENT_SMOKE") != "1", reason="explicit live smoke only"
)
async def test_native_provider_smoke(monkeypatch):
    cfg = get_settings()
    if not cfg.llm_api_key or cfg.llm_api_key == "test":
        pytest.skip("native model credentials unavailable")
    assert cfg.redis_prefix.startswith("aippt:test:")
    monkeypatch.setattr(cfg, "agent_runs_enabled", True)
    monkeypatch.setattr(cfg, "multi_agent_enabled", True)
    # The HTTP dependency must not dispatch to the business Worker.
    from app.api.deps import get_queue
    from tests.test_agents import BrokenQueue

    app.dependency_overrides[get_queue] = lambda: BrokenQueue()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            _, _, _, _, run, _ = await start_native(client, mode="flex")
            done = await asyncio.wait_for(drain(run["id"], {}), timeout=240)
            async with async_session_factory() as session:
                rows = (
                    await session.scalars(select(AgentRun).where(AgentRun.root_run_id == done.id))
                ).all()
            report = {
                "status": done.status,
                "model": cfg.llm_model,
                "usage": done.state.get("usage"),
                "repair_round": done.state.get("repair_round"),
                "error": done.error,
                "stages": [
                    {"role": r.agent_role, "stage": r.stage, "status": r.status, "error": r.error}
                    for r in rows
                ],
            }
            REPORTS_DIR.mkdir(exist_ok=True, parents=True)
            (REPORTS_DIR / "multi-agent-live.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2)
            )
            assert done.status == "completed", done.error
    finally:
        app.dependency_overrides.pop(get_queue, None)
