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
from sqlalchemy import select

from app.api.deps import get_queue
from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.infrastructure.llm.client import StructuredChatClient
from app.infrastructure.llm.skill import create_skill_chat_model
from app.main import app
from app.modules.agents.contracts import ReviewReport
from app.modules.agents.models import AgentRun
from app.modules.agents.skills import load_skill
from app.modules.agents.tasks import execute_agent_run
from app.modules.image_decks.provider import (
    SlideImageError,
    SlideImageNotSent,
    SlideImageProvider,
    api_key,
    model_config,
    validate_image,
)
from app.modules.image_decks.resources import bundle, styles
from app.modules.image_decks.schemas import (
    DeckDesignPlan,
    SampleVisualStyle,
    SlideVisualReview,
    VisualSlidePlan,
)
from app.modules.outlines.inputs import project_input_signature
from app.modules.outlines.models import ProjectOutline
from app.modules.outlines.tasks import generate_outline
from app.modules.projects.models import Project
from tests.test_agents import BrokenQueue
from tests.test_outline_workflow import FakeOutlineGenerator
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
        "skill_llm_api_key": "skill-text-test-key",
        "skill_llm_streaming": False,
        "skill_llm_base_url": "https://api.deepseek.com",
        "deepseek_api_key": "",
        "skill_image_references_enabled": False,
    }.items():
        monkeypatch.setattr(settings, name, value)
    app.dependency_overrides[get_queue] = lambda: BrokenQueue()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as value:
        yield value
    app.dependency_overrides.pop(get_queue, None)


@pytest.fixture
def planner(monkeypatch):
    monkeypatch.setattr(get_settings(), "image_content_pipeline_enabled", False)
    calls = []

    async def complete(self, schema, **kwargs):
        payload = json.loads(kwargs["user"])
        if schema is DeckDesignPlan:
            return design_plan(payload["pages"])
        if schema is SampleVisualStyle:
            return SampleVisualStyle(visual_system=payload["planned_visual_system"])
        if schema is SlideVisualReview:
            return SlideVisualReview(acceptable=True)
        if schema is ReviewReport:
            return ReviewReport()
        calls.append(payload)
        return VisualSlidePlan(
            prompt=f"Readable 16:9 slide: {payload['page']['title']}, using the chosen style.",
            visible_text=[payload["page"]["title"], "提高效率"],
            speaker_notes=f"讲稿：{payload['page']['title']}",
        )

    monkeypatch.setattr(StructuredChatClient, "complete", complete)
    return calls


def design_plan(pages):
    return DeckDesignPlan(
        core_message="说明项目目标与依据",
        visual_system="统一使用米白背景、工程蓝强调、深灰正文；中文黑体标题大于正文，保留十分之一边距，使用一致的精确线条。",
        speaking_style="面向技术受众解释依据与结论",
        slides=[
            {
                "page_id": str(page["id"]),
                "role": "cover" if index == 0 else "content",
                "key_message": page["title"],
                "composition": "一个主视觉中心配合短标题与有来源的要点",
            }
            for index, page in enumerate(pages)
        ],
    )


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
    await execute_agent_run(
        {"skill_chat_model": object(), "skill_image_provider": provider}, run["id"]
    )


@pytest.mark.parametrize("method", ["codex-ppt", "baoyu-slide-deck"])
async def test_first_image_workspace_read_does_not_recover_or_start_tasks(
    client, monkeypatch, method
):
    settings = get_settings()
    monkeypatch.setattr(settings, "multi_agent_enabled", True)
    monkeypatch.setattr(settings, "agent_react_enabled", True)
    monkeypatch.setattr(settings, "image_content_pipeline_enabled", True)
    headers = await _sign_up(client)
    base = await project(client, headers, method)
    project_id = uuid.UUID(base.split("/")[-1])

    async def unexpected_recovery(*args, **kwargs):
        pytest.fail("An uninitialized workspace must not scan saved image candidates")

    monkeypatch.setattr("app.modules.image_decks.recovery.saved_candidates", unexpected_recovery)
    async with async_session_factory() as session:
        before = copy.deepcopy((await session.get(Project, project_id)).image_deck)
    first = await deck(client, base, headers)
    assert first["fast_sample_available"]
    assert first["phase"] == "draft"
    assert first["pages"] == []
    assert not first.get("signature")
    assert not first.get("active_run_id")
    assert all(
        first[key] == 0
        for key in ("resume_page_count", "review_page_count", "review_all_page_count")
    )
    assert await deck(client, base, headers) == first
    async with async_session_factory() as session:
        row = await session.get(Project, project_id)
        assert row.image_deck == before
        assert row.status == "outline_ready"
        assert row.outline.status == "confirmed"
        assert len(row.outline.pages) == 5
        assert not (
            await session.scalars(select(AgentRun).where(AgentRun.project_id == project_id))
        ).all()


@pytest.mark.parametrize(
    "state,targets",
    [
        ({}, ["page"]),
        ({"pages": [{"id": "page"}]}, ["page"]),
        ({"signature": None, "pages": [{"id": "page"}]}, ["page"]),
        ({"signature": "", "pages": [{"id": "page"}]}, ["page"]),
        ({"signature": "saved-inputs", "pages": []}, ["page"]),
        ({"signature": "saved-inputs", "pages": [{"id": "page"}]}, []),
    ],
)
async def test_recovery_without_saved_inputs_or_targets_needs_no_database(state, targets):
    from app.modules.image_decks.recovery import saved_candidates

    assert await saved_candidates(None, None, state, targets, None) == {}
    assert await saved_candidates(None, None, state, targets, None, review_only=True) == {}


async def test_unsigned_saved_images_are_preserved_but_not_offered_for_recovery(
    client, planner, monkeypatch
):
    headers = await _sign_up(client)
    base = await project(client, headers, "baoyu-slide-deck")
    images = Images()
    run, _ = await launch(client, base, headers)
    await execute(run, images)
    async with async_session_factory() as session:
        row = await session.get(Project, uuid.UUID(base.split("/")[-1]))
        unsigned = copy.deepcopy(row.image_deck)
        unsigned.pop("signature")
        row.image_deck = unsigned
        await session.commit()
    monkeypatch.setattr(get_settings(), "multi_agent_enabled", True)
    state = await deck(client, base, headers)
    assert all(p["url"] for p in state["pages"])
    assert all(
        state[key] == 0
        for key in ("resume_page_count", "review_page_count", "review_all_page_count")
    )
    assert not state.get("signature")
    assert len(images.calls) == 5
    async with async_session_factory() as session:
        row = await session.get(Project, uuid.UUID(base.split("/")[-1]))
        assert row.image_deck == unsigned


@pytest.mark.parametrize("location", ["visible_text", "prompt"])
async def test_legacy_citations_require_new_pixels_before_export(client, planner, location):
    headers = await _sign_up(client)
    base = await project(client, headers, "baoyu-slide-deck")
    images = Images()
    run, _ = await launch(client, base, headers)
    await execute(run, images)
    project_id = uuid.UUID(base.split("/")[-1])
    async with async_session_factory() as session:
        row = await session.get(Project, project_id)
        state = copy.deepcopy(row.image_deck)
        page = state["pages"][0]
        original = page["versions"][0]
        if location == "visible_text":
            original["visible_text"][-1] += " [S1:3]"
        else:
            original["prompt"] += "\nPlace [S1:3] in the bottom left footer."
        # Only the immutable version is tainted; editing page metadata cannot fix its pixels.
        old_version = copy.deepcopy(original)
        page_id = page["id"]
        row.image_deck = state
        await session.commit()
    state = await deck(client, base, headers)
    assert state["repair_page_ids"] == [page_id]
    assert state["pages"][0]["requires_regeneration"]
    assert state["pages"][0]["status"] == "failed"
    assert state["pages"][0]["versions"][0] == old_version
    assert all(p["status"] == "ready" for p in state["pages"][1:])
    for format in ("pptx", "pdf"):
        response = await client.get(base + f"/image-deck/export?format={format}", headers=headers)
        assert response.status_code == 409
        assert "内部来源编号" in response.json()["detail"]
    response = await client.post(
        base + f"/image-deck/pages/{page_id}/version",
        headers=headers,
        json={"revision": state["revision"], "version_id": old_version["id"]},
    )
    assert response.status_code == 409
    run, _ = await launch(client, base, headers)
    async with async_session_factory() as session:
        job = await session.get(AgentRun, uuid.UUID(run["id"]))
        assert job.input["targets"] == [page_id]
    await execute(run, images)
    repaired = await deck(client, base, headers)
    assert repaired["repair_page_ids"] == []
    assert repaired["pages"][0]["selected_version"] != old_version["id"]
    assert repaired["pages"][0]["versions"][0] == old_version
    assert repaired["pages"][1:] == state["pages"][1:]
    assert len(images.calls) == 6
    assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 200


async def test_legacy_citation_sample_cannot_be_approved_or_continued(client, planner, monkeypatch):
    headers = await _sign_up(client)
    base = await project(client, headers)
    images = Images()
    run, _ = await launch(client, base, headers, "sample")
    await execute(run, images)
    async with async_session_factory() as session:
        row = await session.get(Project, uuid.UUID(base.split("/")[-1]))
        state = copy.deepcopy(row.image_deck)
        sample = next(p for p in state["pages"] if p["id"] == state["sample_id"])
        sample["versions"][0]["visible_text"].append("[S1:3]")
        version_id = sample["selected_version"]
        state.update(sample_approved=True, approved_sample_version=version_id)
        row.image_deck = state
        await session.commit()
    state = await deck(client, base, headers)
    assert not state["sample_approved"]
    assert state["sample_candidate_version_id"] is None
    response = await client.post(
        base + "/image-deck/approve-sample",
        headers=headers,
        json={"revision": state["revision"], "version_id": version_id},
    )
    assert response.status_code == 409
    assert "内部来源编号" in response.json()["detail"]
    monkeypatch.setattr(get_settings(), "multi_agent_enabled", True)
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={
            "request_key": "tainted-sample",
            "revision": state["revision"],
            "action": "all",
            "sample_version_id": version_id,
        },
    )
    assert response.status_code == 409
    assert "内部来源编号" in response.json()["detail"]
    monkeypatch.setattr(get_settings(), "multi_agent_enabled", False)
    run, _ = await launch(client, base, headers, "sample")
    await execute(run, images)
    state = await deck(client, base, headers)
    assert state["repair_page_ids"] == [] and len(images.calls) == 2


async def test_visual_review_rejects_internal_refs_even_when_model_would_approve():
    from app.modules.image_decks.planner import review_visual_slide

    class Chat:
        async def complete(self, *args, **kwargs):
            raise AssertionError("A known contaminated image must fail before model review")

    result = await review_visual_slide(
        Chat(),
        data=png(),
        visible_text=["准确标题", "观点 [S1:3]"],
        visual_system="米白背景",
        references=[],
    )
    assert not result.acceptable and "内部来源编号" in result.issues[0]


@pytest.mark.parametrize("method", ["baoyu-slide-deck", "codex-ppt"])
async def test_skill_planners_drop_native_fields_and_replace_legacy_design_cache(
    client, planner, monkeypatch, method
):
    from app.engine.content.image_outline import IMAGE_OUTLINE_CONTRACT

    design_inputs = []
    fake_complete = StructuredChatClient.complete

    async def capture(self, schema, **kwargs):
        if schema is DeckDesignPlan:
            design_inputs.append(json.loads(kwargs["user"]))
        return await fake_complete(self, schema, **kwargs)

    monkeypatch.setattr(StructuredChatClient, "complete", capture)
    headers = await _sign_up(client)
    base = await project(client, headers, method)
    project_id = uuid.UUID(base.rsplit("/", 1)[1])
    async with async_session_factory() as session:
        outline = await session.scalar(
            select(ProjectOutline).where(ProjectOutline.project_id == project_id)
        )
        legacy_pages = copy.deepcopy(outline.pages)
        for page in legacy_pages:
            page.update(
                visual="用自由构图呈现系统组件关系",
                narrative_role="performance",
                evidence_kind="trend",
                visual_type="line",
                evidence=[{"source_ref": "S1:1", "quote": "旧图表证据"}],
                planning_notes=["旧版布局要求"],
                image_plan={"subject": "旧图库对象", "queries": ["legacy stock"]},
            )
        outline.pages = legacy_pages
        await session.commit()

    first, _ = await launch(client, base, headers, "sample")
    images = Images()
    await execute(first, images)
    assert len(design_inputs) == 1
    async with async_session_factory() as session:
        row = await session.get(Project, project_id)
        state = copy.deepcopy(row.image_deck)
        state.pop("outline_contract")
        assert state["design_plan"]
        row.image_deck = state
        await session.commit()
    second, _ = await launch(client, base, headers, "sample")
    async with async_session_factory() as session:
        run = await session.get(AgentRun, uuid.UUID(second["id"]))
        assert run.input["outline_contract"] == IMAGE_OUTLINE_CONTRACT
        assert run.input["design_plan"] is None
        assert "layout_id" not in run.input["pages"][0]
        # Old runs can still carry native fields in frozen input. The actual
        # model boundaries must filter these too, without changing the source.
        run.input = {**run.input, "pages": legacy_pages}
        await session.commit()
    await execute(second, images)
    assert len(design_inputs) == 2
    for page in [p for call in design_inputs for p in call["pages"]] + [
        call["page"] for call in planner
    ]:
        assert page["visual"] == "用自由构图呈现系统组件关系"
        assert page["source_refs"] == ["S1:1"]
        assert not {
            "layout_id",
            "narrative_role",
            "evidence_kind",
            "visual_type",
            "image_plan",
            "evidence",
            "planning_notes",
        }.intersection(page)
    assert "image_plan" in legacy_pages[0]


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
        assert skill.tools == [
            "generate_slide_image",
            "repair_internal_citations",
            "inspect_slide_text",
            "edit_slide_regions",
            "list_capabilities",
            "load_skill",
            "read_task_artifact",
            "submit_result",
        ]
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
    monkeypatch.setattr(settings, "skill_image_base_url", "https://images.example/v1")
    monkeypatch.setattr(settings, "image_api_key", "ordinary-secret")
    config = {**model_config(), "model": "skill-model"}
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
    monkeypatch.setattr(get_settings(), "skill_image_base_url", "https://images.example/v1")
    config = {
        **model_config(),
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
    assert planner[0]["design_rules"]["docs/outline-style-and-sample.md"]
    assert planner[0]["design_rules"]["docs/project-assembly-and-reporting.md"]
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


async def test_partial_failure_retry_preserves_success_and_frozen_inputs(
    client, planner, monkeypatch
):
    settings = get_settings()
    monkeypatch.setattr(settings, "skill_image_model", "historical-image-model")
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
        assert row.input["model_config"]["model"] == "historical-image-model"
        assert "api_key" not in row.input["model_config"]
        assert row.input["text_model_config"]["model"] == "deepseek-flash"
        assert "api_key" not in row.input["text_model_config"]
    monkeypatch.setattr(settings, "skill_image_model", "gpt-image-2.5-flare")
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
        assert p["versions"][-1]["model"] == "historical-image-model"
        if p["id"] in ready:
            assert p["url"] == ready[p["id"]]["url"] and p["versions"] == ready[p["id"]]["versions"]
    await execute(retry, images)
    assert len(images.calls) == 6
    new_run, _ = await launch(
        client, base, headers, action="slide", slide_id=state["pages"][0]["id"]
    )
    await execute(new_run, images)
    state = await deck(client, base, headers)
    assert state["pages"][0]["versions"][-1]["model"] == "gpt-image-2.5-flare"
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


async def test_source_gate_stops_images_until_all_copy_can_be_verified(
    client, planner, monkeypatch
):
    from app.infrastructure.llm.errors import InvalidModelOutputError

    original = StructuredChatClient.complete

    async def complete(self, schema, **kwargs):
        payload = json.loads(kwargs["user"])
        if schema is VisualSlidePlan:
            if payload["page"]["title"] == "验证第 3 页":
                raise InvalidModelOutputError("模拟单页规划失败")
        return await original(self, schema, **kwargs)

    monkeypatch.setattr(StructuredChatClient, "complete", complete)
    headers = await _sign_up(client)
    base = await project(client, headers, "baoyu-slide-deck")
    run, _ = await launch(client, base, headers)
    images = Images()
    await execute(run, images)
    state = await deck(client, base, headers)
    assert state["phase"] == "partial" and not images.calls
    assert all(p["status"] == "failed" for p in state["pages"])
    assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 409


async def test_slow_review_does_not_hold_an_image_generation_slot(client, planner, monkeypatch):
    monkeypatch.setattr(get_settings(), "skill_image_concurrency", 1)
    review_started, next_image, finish_review = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = StructuredChatClient.complete

    async def complete(self, schema, **kwargs):
        if schema is SlideVisualReview and not review_started.is_set():
            review_started.set()
            await finish_review.wait()
        return await original(self, schema, **kwargs)

    class ConcurrentImages(Images):
        active = 0
        peak = 0

        async def generate(self, prompt, references=None):
            self.active += 1
            self.peak = max(self.peak, self.active)
            try:
                if review_started.is_set():
                    next_image.set()
                await asyncio.sleep(0)
                return await super().generate(prompt, references)
            finally:
                self.active -= 1

    monkeypatch.setattr(StructuredChatClient, "complete", complete)
    headers = await _sign_up(client)
    base = await project(client, headers, "baoyu-slide-deck")
    run, _ = await launch(client, base, headers)
    images = ConcurrentImages()
    task = asyncio.create_task(execute(run, images))
    try:
        await asyncio.wait_for(next_image.wait(), timeout=10)
        assert not finish_review.is_set()
    finally:
        finish_review.set()
        await asyncio.wait_for(task, timeout=10)
    assert images.peak == 1 and len(images.calls) == 5
    assert (await deck(client, base, headers))["phase"] == "ready"


async def test_approved_sample_reuses_compositions_and_checkpoints_style_alignment(
    client, planner, monkeypatch
):
    calls = []
    original = StructuredChatClient.complete

    async def complete(self, schema, **kwargs):
        if schema in {DeckDesignPlan, SampleVisualStyle}:
            calls.append(schema)
        return await original(self, schema, **kwargs)

    monkeypatch.setattr(StructuredChatClient, "complete", complete)
    headers = await _sign_up(client)
    base = await project(client, headers)
    images = Images()
    sample_run, _ = await launch(client, base, headers, "sample")
    assert sample_run["input"]["image_action"] == "sample"
    assert sample_run["input"]["page_count"] == 1
    await execute(sample_run, images)
    state = await deck(client, base, headers)
    sample = next(p for p in state["pages"] if p["id"] == state["sample_id"])
    response = await client.post(
        base + "/image-deck/approve-sample",
        headers=headers,
        json={"revision": state["revision"], "version_id": sample["selected_version"]},
    )
    assert response.status_code == 200
    run, _ = await launch(client, base, headers)
    await execute(run, images)
    assert calls == [DeckDesignPlan, SampleVisualStyle]
    # A later single-page edit uses the aligned style without another model call.
    state = await deck(client, base, headers)
    run, _ = await launch(client, base, headers, "slide", slide_id=state["pages"][0]["id"])
    await execute(run, images)
    assert calls == [DeckDesignPlan, SampleVisualStyle]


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


@pytest.mark.parametrize("repairable", [True, False])
async def test_visual_planning_contract_and_repair_before_image_calls(
    client, repairable, monkeypatch
):
    monkeypatch.setattr(get_settings(), "image_content_pipeline_enabled", False)
    headers = await _sign_up(client)
    base = await project(client, headers, "baoyu-slide-deck")
    run, _ = await launch(client, base, headers)
    requests = []

    def respond(request):
        payload = json.loads(request.content)
        requests.append(payload)
        assert request.url.path == "/responses"
        assert request.headers["authorization"] == "Bearer skill-text-test-key"
        assert payload["model"] == "deepseek-flash"
        assert payload["reasoning"] == {"effort": "high"}
        assert payload["text"]["format"] == {"type": "json_object"}
        system = payload["input"][0]["content"]
        user = payload["input"][1]["content"]
        if '"visual_system"' in system and '"slides"' in system:
            content = design_plan(json.loads(user)["pages"]).model_dump()
        elif '"acceptable"' in system:
            assert user[1]["type"] == "input_image"
            content = {"acceptable": True}
        elif '"ReviewReport"' in system:
            content = {"issues": []}
        elif len(requests) == 2 or not repairable:
            content = {"deck_title": "unexpected deck output", "pages": []}
        else:
            assert '"visible_text"' in system
            content = {
                "prompt": "Create a readable 16:9 slide with the exact supplied title and points.",
                "visible_text": ["项目目标", "提高效率"],
                "speaker_notes": "解释本页有来源支持的要点。",
            }
        return httpx.Response(
            200,
            json={
                "id": "resp_plan_test",
                "object": "response",
                "created_at": 0,
                "status": "completed",
                "model": "deepseek-flash",
                "usage": {"input_tokens": 1200, "output_tokens": 250, "total_tokens": 1450},
                "output": [
                    {
                        "id": "msg_plan_test",
                        "type": "message",
                        "status": "completed",
                        "role": "assistant",
                        "content": [
                            {"type": "output_text", "text": json.dumps(content), "annotations": []}
                        ],
                    }
                ],
            },
        )

    images = Images()
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        model = create_skill_chat_model(http_async_client=transport)
        await execute_agent_run(
            {"skill_chat_model": model, "skill_image_provider": images}, run["id"]
        )

    state = await deck(client, base, headers)
    assert any("prompt: missing" in request["input"][0]["content"] for request in requests)
    assert not state.get("active_run_id")
    if repairable:
        assert len(requests) == 13 and len(images.calls) == 5
        assert state["phase"] == "ready"
        assert all(p["status"] == "ready" and p["prompt"] for p in state["pages"])
    else:
        assert len(requests) >= 3 and len(images.calls) == 0
        assert all(p["status"] == "failed" and not p["versions"] for p in state["pages"])
        assert all("整页生图尚未开始" in p["error"] for p in state["pages"])


@pytest.mark.parametrize("method", ["native", "baoyu-slide-deck", "codex-ppt"])
async def test_outline_routes_by_project_method_without_using_the_other_model(
    client, method, monkeypatch
):
    monkeypatch.setattr(get_settings(), "image_content_pipeline_enabled", False)
    headers = await _sign_up(client)
    base = await project(client, headers, method)
    project_id = uuid.UUID(base.rsplit("/", 1)[1])
    job_id = "outline-independent-model-check"
    async with async_session_factory() as session:
        row = await session.get(Project, project_id)
        row.outline.status = "generating"
        row.outline.job_id = job_id
        await session.commit()
    native, skill = FakeOutlineGenerator(), FakeOutlineGenerator()
    await generate_outline(
        {"outline_generator": native, "skill_outline_generator": skill}, str(project_id), job_id
    )
    expected = native if method == "native" else skill
    unused = skill if method == "native" else native
    assert len(expected.calls) == 1 and not unused.calls
    assert expected.calls[0].generation_method == method
    response = await client.get(base + "/outline", headers=headers)
    assert response.json()["status"] == "draft", response.text


async def test_missing_skill_text_key_never_falls_back_to_default_llm(client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "skill_llm_api_key", "")
    monkeypatch.setattr(settings, "llm_base_url", "https://unrelated-text.example")
    headers = await _sign_up(client)
    base = await project(client, headers, "baoyu-slide-deck")
    state = await deck(client, base, headers)
    assert not state["configured"] and not state["text_configured"]
    assert state["image_configured"]
    response = await client.post(
        base + "/image-deck/generate", headers=headers, json={"request_key": "missing-text-key"}
    )
    assert response.status_code == 422 and "文本模型的凭据" in response.text


@pytest.mark.parametrize("repairable", [True, False])
async def test_visual_review_repairs_once_and_retains_failed_candidates(
    client, planner, monkeypatch, repairable
):
    original = StructuredChatClient.complete
    reviews = 0

    async def complete(self, schema, **kwargs):
        nonlocal reviews
        if schema is SlideVisualReview:
            payload = json.loads(kwargs["user"])
            if payload["visible_text"][0] == "验证第 1 页":
                reviews += 1
                return SlideVisualReview(
                    acceptable=repairable and reviews > 1,
                    issues=["标题被截断"],
                    repair_instruction="增大标题区域并完整显示标题",
                )
        return await original(self, schema, **kwargs)

    monkeypatch.setattr(StructuredChatClient, "complete", complete)
    headers = await _sign_up(client)
    base = await project(client, headers, "baoyu-slide-deck")
    run, _ = await launch(client, base, headers)
    images = Images()
    await execute(run, images)
    state = await deck(client, base, headers)
    first = state["pages"][0]
    assert reviews == 2 and len(images.calls) == 6
    assert len(first["versions"]) == 2
    assert "增大标题区域" in first["versions"][1]["prompt"]
    assert not first["versions"][0]["review"]["acceptable"]
    if repairable:
        assert first["status"] == "ready" and state["phase"] == "ready"
    else:
        assert first["status"] == "failed" and "图片检查未通过" in first["error"]
        assert state["phase"] == "partial"
        assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 409


@pytest.mark.parametrize(
    "error_type,not_sent",
    [
        (httpx.ConnectError, True),
        (httpx.ConnectTimeout, True),
        (httpx.PoolTimeout, True),
        (httpx.ReadTimeout, False),
        (httpx.WriteError, False),
    ],
)
async def test_image_provider_distinguishes_unsent_from_unknown(monkeypatch, error_type, not_sent):
    monkeypatch.setattr(get_settings(), "skill_image_api_key", "test-key")
    monkeypatch.setattr(get_settings(), "skill_image_base_url", "https://images.example/v1")

    def handle(request):
        raise error_type("network unavailable", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(SlideImageError) as caught:
            await SlideImageProvider(model_config(), client).generate("test")
    assert isinstance(caught.value, SlideImageNotSent) == not_sent
