"""Image workflows use real persistence and fake providers, with no billable calls."""

import asyncio
import base64
import copy
import json
import uuid
from io import BytesIO

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from app.api.deps import get_queue
from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.infrastructure.llm.client import StructuredChatClient
from app.main import app
from app.modules.agents.models import AgentRun
from app.modules.agents.skills import load_skill
from app.modules.agents.tasks import execute_agent_run
from app.modules.image_decks.provider import (
    SlideImageError,
    SlideImageProvider,
    api_key,
    model_config,
    validate_image,
)
from app.modules.image_decks.resources import bundle, styles
from app.modules.image_decks.schemas import VisualSlidePlan
from app.modules.outlines.inputs import project_input_signature
from app.modules.outlines.models import ProjectOutline
from app.modules.projects.models import Project
from tests.test_agents import BrokenQueue
from tests.test_slide_ai_edit_api import _sign_up


def png(size=(1280, 720)):
    result = BytesIO()
    Image.new("RGB", size, "white").save(result, format="PNG")
    return result.getvalue()


class Images:
    def __init__(self, *, fail_first=False):
        self.calls = []
        self.fail_first = fail_first

    async def generate(self, prompt, references=None):
        self.calls.append((prompt, references))
        if self.fail_first and len(self.calls) == 1:
            raise SlideImageError("模拟生图失败")
        return png()


@pytest.fixture
async def client(monkeypatch):
    settings = get_settings()
    for name, value in {
        "agent_runs_enabled": True,
        "skill_image_api_key": "skill-test-key",
        "skill_image_base_url": "https://images.example/v1",
        "llm_api_key": "text-test-key",
        "image_api_key": "ordinary-image-test-key",
        "skill_image_references_enabled": False,
    }.items():
        monkeypatch.setattr(settings, name, value)
    app.dependency_overrides[get_queue] = lambda: BrokenQueue()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as value:
        yield value
    app.dependency_overrides.pop(get_queue, None)


@pytest.fixture
def planner(monkeypatch):
    calls = []

    async def complete(self, schema, **kwargs):
        payload = json.loads(kwargs["user"])
        calls.append(payload)
        return VisualSlidePlan(
            prompt=f"Readable 16:9 slide: {payload['page']['title']}, using the chosen style.",
            speaker_notes=f"讲稿：{payload['page']['title']}",
        )

    monkeypatch.setattr(StructuredChatClient, "complete", complete)
    return calls


async def project(client, headers, method="codex-ppt"):
    response = await client.post(
        "/api/v1/projects",
        headers=headers,
        json={"title": "第三方 Skill 验证", "page_count": 5, "generation_method": method},
    )
    assert response.status_code == 201, response.text
    value = response.json()
    await client.post(
        f"/api/v1/projects/{value['id']}/sources",
        headers=headers,
        json={"kind": "text", "content": "项目目标是提高效率。依据：每周节省三小时。"},
    )
    async with async_session_factory() as session:
        row = await session.get(Project, uuid.UUID(value["id"]))
        session.add(
            ProjectOutline(
                project_id=row.id,
                status="confirmed",
                revision=2,
                input_signature=project_input_signature(row),
                pages=[
                    {
                        "id": str(uuid.uuid4()),
                        "title": f"验证第 {i} 页",
                        "objective": "说明项目目标",
                        "key_points": ["提高效率"],
                        "source_refs": ["S1:1"],
                        "layout_id": "bullets",
                    }
                    for i in range(1, 6)
                ],
            )
        )
        row.status = "outline_ready"
        await session.commit()
    return f"/api/v1/projects/{value['id']}"


async def deck(client, base, headers):
    response = await client.get(base + "/image-deck", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def launch(client, base, headers, action="all", **kwargs):
    state = await deck(client, base, headers)
    body = {
        "request_key": uuid.uuid4().hex,
        "revision": state["revision"],
        "action": action,
        **kwargs,
    }
    response = await client.post(base + "/image-deck/generate", headers=headers, json=body)
    assert response.status_code == 202, response.text
    return response.json(), body


async def execute(run, provider):
    await execute_agent_run({"chat_model": object(), "skill_image_provider": provider}, run["id"])


def test_configuration_isolation_and_pinned_resources(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "skill_image_api_key", "")
    monkeypatch.setattr(settings, "image_api_key", "ordinary-secret")
    monkeypatch.setattr(settings, "llm_api_key", "text-secret")
    assert api_key() == ""
    monkeypatch.setattr(settings, "skill_image_api_key", "skill-secret")
    assert api_key() == "skill-secret"
    assert "api_key" not in model_config()
    for method, count in [("baoyu-slide-deck", 17), ("codex-ppt", 12)]:
        assert len(styles(method)) == count
        skill = load_skill(method)
        assert skill.tools == ["generate_slide_image"]
        for style in styles(method):
            resource = bundle(method, style["id"])
            assert resource["commit"] == "08fe78e917d385466cff34b820b1f5c1d07573ed"
            assert len(resource["content_hash"]) == 64
            assert resource["style_text"]
    with pytest.raises(ValueError):
        bundle("codex-ppt", "../../secrets")


async def test_provider_uses_only_skill_credentials_and_rejects_bad_output(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "skill_image_api_key", "skill-secret")
    monkeypatch.setattr(settings, "image_api_key", "ordinary-secret")
    config = {**model_config(), "base_url": "https://images.example/v1", "model": "skill-model"}
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(png()).decode()}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        data = await SlideImageProvider(config, client).generate("whole-slide prompt")
    assert validate_image(data) == (1280, 720)
    assert requests[0].headers["authorization"] == "Bearer skill-secret"
    assert requests[0].url.path == "/v1/images/generations"
    assert json.loads(requests[0].content)["model"] == "skill-model"
    for data in [png((1024, 1024)), png((640, 360)), b"not-image"]:
        with pytest.raises(SlideImageError):
            validate_image(data)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(401, text="skill-secret ordinary-secret")
        )
    ) as client:
        with pytest.raises(SlideImageError, match="HTTP 401") as failure:
            await SlideImageProvider(config, client).generate("test")
    assert "secret" not in str(failure.value)


async def test_reference_input_is_explicit_and_uses_edit_endpoint(monkeypatch):
    monkeypatch.setattr(get_settings(), "skill_image_api_key", "skill-secret")
    config = {
        **model_config(),
        "base_url": "https://images.example/v1",
        "references_enabled": False,
    }
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(png()).decode()}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        provider = SlideImageProvider(config, client)
        with pytest.raises(SlideImageError, match="参考图"):
            await provider.generate("test", [png()])
        assert not requests
        config["references_enabled"] = True
        await provider.generate("test", [png()])
    assert requests[0].url.path == "/v1/images/edits"
    assert b'name="image[]"' in requests[0].content


async def test_project_method_and_style_validation(client):
    headers = await _sign_up(client)
    response = await client.get("/api/v1/design/generation-methods")
    assert [len(m["styles"]) for m in response.json()] == [17, 12]
    assert all(m["input_modes"] == ["text", "document"] for m in response.json())
    for fields in [
        {"generation_method": "codex-ppt", "skill_style": "blueprint"},
        {"generation_method": "baoyu-slide-deck", "page_count": 31},
    ]:
        response = await client.post(
            "/api/v1/projects", headers=headers, json={"title": "test", **fields}
        )
        assert response.status_code == 422
    response = await client.post("/api/v1/projects", headers=headers, json={"title": "native"})
    base = "/api/v1/projects/" + response.json()["id"]
    assert response.json()["generation_method"] == "native"
    for method, style in [
        ("baoyu-slide-deck", "blueprint"),
        ("codex-ppt", "清爽专业风"),
        ("native", None),
    ]:
        response = await client.patch(base, headers=headers, json={"generation_method": method})
        assert response.status_code == 200, response.text
        assert response.json()["skill_style"] == style


async def test_codex_sample_gate_versions_notes_and_exports(client, planner):
    headers = await _sign_up(client)
    base = await project(client, headers)
    denied = await client.post(
        base + "/image-deck/generate", headers=headers, json={"request_key": "early"}
    )
    assert denied.status_code == 409
    sample_run, body = await launch(client, base, headers, "sample")
    # Idempotency survives changing revisions as long as the original request is replayed.
    replay = await client.post(base + "/image-deck/generate", headers=headers, json=body)
    assert replay.json()["id"] == sample_run["id"]
    conflict = await client.post(
        base + "/image-deck/generate", headers=headers, json={**body, "instruction": "changed"}
    )
    assert conflict.status_code == 409
    busy = await client.post(base + "/outline/unconfirm", headers=headers, json={"revision": 2})
    assert busy.status_code == 409
    images = Images()
    await execute(sample_run, images)
    state = await deck(client, base, headers)
    assert state["phase"] == "sample_ready" and len(images.calls) == 1
    sample = next(p for p in state["pages"] if p["id"] == state["sample_id"])
    assert sample["position"] == 2
    assert planner[0]["sources"] and planner[0]["style"]
    assert "bundle" not in state and "model_config" not in state
    approve = {"revision": state["revision"], "version_id": sample["selected_version"]}
    for invalid in [{**approve, "revision": 1}, {**approve, "version_id": "obsolete"}]:
        response = await client.post(
            base + "/image-deck/approve-sample", headers=headers, json=invalid
        )
        assert response.status_code == 409
    response = await client.post(base + "/image-deck/approve-sample", headers=headers, json=approve)
    assert response.status_code == 200
    run, _ = await launch(client, base, headers)
    await execute(run, images)
    state = await deck(client, base, headers)
    assert state["phase"] == "ready" and len(images.calls) == 5
    assert all(p["status"] == "ready" for p in state["pages"])
    page = state["pages"][0]
    response = await client.patch(
        base + f"/image-deck/pages/{page['id']}/notes",
        headers=headers,
        json={"revision": state["revision"], "speaker_notes": "自定义中文讲稿"},
    )
    assert response.status_code == 200
    pptx = await client.get(base + "/image-deck/export", headers=headers)
    assert pptx.status_code == 200
    ppt = Presentation(BytesIO(pptx.content))
    assert len(ppt.slides) == 5
    assert ppt.slides[0].notes_slide.notes_text_frame.text == "自定义中文讲稿"
    for slide in ppt.slides:
        assert len(slide.shapes) == 1 and slide.shapes[0].shape_type == MSO_SHAPE_TYPE.PICTURE
        assert slide.shapes[0].width == ppt.slide_width
        assert slide.shapes[0].height == ppt.slide_height
    pdf = await client.get(base + "/image-deck/export?format=pdf", headers=headers)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    import pypdfium2

    assert len(pypdfium2.PdfDocument(pdf.content)) == 5
    # A changed sample invalidates the approval and keeps previous images as versions.
    run, _ = await launch(client, base, headers, "slide", slide_id=sample["id"])
    await execute(run, images)
    state = await deck(client, base, headers)
    assert not state["sample_approved"] and state["phase"] == "sample_ready"
    assert sum(p["status"] == "pending" for p in state["pages"]) == 4
    sample = next(p for p in state["pages"] if p["id"] == state["sample_id"])
    assert len(sample["versions"]) == 2
    response = await client.post(
        base + f"/image-deck/pages/{sample['id']}/version",
        headers=headers,
        json={"revision": state["revision"], "version_id": sample["versions"][0]["id"]},
    )
    assert response.status_code == 200
    assert response.json()["pages"][1]["selected_version"] == sample["versions"][0]["id"]
    assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 409
    other = await _sign_up(client)
    assert (await client.get(base + "/image-deck", headers=other)).status_code == 404


async def test_partial_failure_retry_preserves_success_and_frozen_inputs(client, planner):
    headers = await _sign_up(client)
    base = await project(client, headers, "baoyu-slide-deck")
    run, _ = await launch(client, base, headers)
    images = Images(fail_first=True)
    await execute(run, images)
    state = await deck(client, base, headers)
    ready = {p["id"]: copy.deepcopy(p) for p in state["pages"] if p["status"] == "ready"}
    assert len(ready) == 4 and state["phase"] == "partial"
    assert planner[0]["design_rules"]["references/content-rules.md"]
    async with async_session_factory() as session:
        row = await session.get(AgentRun, uuid.UUID(run["id"]))
        assert row.status == "failed" and row.input["bundle"]["content_hash"]
        assert "api_key" not in row.input["model_config"]
    response = await client.post(
        base + f"/agent-runs/{run['id']}/retry",
        headers=headers,
        json={"request_key": "retry-failed"},
    )
    assert response.status_code == 202, response.text
    retry = response.json()
    await execute(retry, images)
    state = await deck(client, base, headers)
    assert state["phase"] == "ready" and len(images.calls) == 6
    for p in state["pages"]:
        if p["id"] in ready:
            assert p["url"] == ready[p["id"]]["url"] and p["versions"] == ready[p["id"]]["versions"]
    await execute(retry, images)
    assert len(images.calls) == 6
    # An old deck cannot be exported after the confirmed input changes.
    async with async_session_factory() as session:
        row = await session.get(Project, uuid.UUID(base.rsplit("/", 1)[1]))
        row.title = "新的输入"
        await session.commit()
    assert (await deck(client, base, headers))["stale"]
    assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 409


async def test_cancelled_queue_and_running_jobs_leave_no_active_writers(client, planner):
    headers = await _sign_up(client)
    base = await project(client, headers, "baoyu-slide-deck")
    run, _ = await launch(client, base, headers)
    response = await client.post(base + f"/agent-runs/{run['id']}/cancel", headers=headers)
    assert response.json()["status"] == "cancelled"
    assert not (await deck(client, base, headers)).get("active_run_id")
    started, release = asyncio.Event(), asyncio.Event()

    class BlockingImages:
        async def generate(self, prompt, references=None):
            started.set()
            await release.wait()
            return png()

    run, _ = await launch(client, base, headers)
    task = asyncio.create_task(execute(run, BlockingImages()))
    await asyncio.wait_for(started.wait(), timeout=10)
    response = await client.post(base + f"/agent-runs/{run['id']}/cancel", headers=headers)
    assert response.status_code == 200
    release.set()
    await asyncio.wait_for(task, timeout=10)
    state = await deck(client, base, headers)
    assert not state.get("active_run_id")
    assert all(p["status"] == "failed" and not p["versions"] for p in state["pages"])


async def test_recovered_run_skips_checkpointed_prompts_and_images(client, planner):
    from app.infrastructure.storage.media import media_url, store_image

    headers = await _sign_up(client)
    base = await project(client, headers, "baoyu-slide-deck")
    run, _ = await launch(client, base, headers)
    async with async_session_factory() as session:
        row = await session.get(Project, uuid.UUID(base.rsplit("/", 1)[1]))
        state = copy.deepcopy(row.image_deck)
        key = store_image(user_id=row.user_id, project_id=row.id, data=png(), extension=".png")
        page = state["pages"][0]
        version = {
            "id": "checkpoint",
            "url": media_url(key),
            "prompt": "saved prompt",
            "speaker_notes": "saved notes",
        }
        page.update(
            status="ready",
            url=media_url(key),
            versions=[version],
            selected_version="checkpoint",
            job_run_id=run["id"],
            completed_run_id=run["id"],
            prompt="saved prompt",
        )
        row.image_deck = state
        await session.commit()
    images = Images()
    await execute(run, images)
    state = await deck(client, base, headers)
    assert state["phase"] == "ready" and len(images.calls) == 4 and len(planner) == 4
    assert state["pages"][0]["selected_version"] == "checkpoint"


async def test_fatal_error_cancels_other_page_writers_before_finishing(client, planner):
    headers = await _sign_up(client)
    base = await project(client, headers, "baoyu-slide-deck")
    run, _ = await launch(client, base, headers)
    siblings_started = asyncio.Event()

    class FailingImages:
        calls = 0
        cancelled = 0

        async def generate(self, prompt, references=None):
            self.calls += 1
            if self.calls == 1:
                await siblings_started.wait()
                raise RuntimeError("unexpected failure")
            siblings_started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled += 1
                raise

    images = FailingImages()
    await asyncio.wait_for(execute(run, images), timeout=10)
    state = await deck(client, base, headers)
    assert images.cancelled and not state.get("active_run_id")
    assert all(p["status"] == "failed" for p in state["pages"])
