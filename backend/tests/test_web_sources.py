import copy
import json
import uuid

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.api.deps import get_queue
from app.core.config import Settings, get_settings
from app.infrastructure.database.session import async_session_factory
from app.main import app
from app.modules.agents.models import AgentRun
from app.modules.outlines.inputs import project_input_signature
from app.modules.outlines.models import ProjectOutline
from app.modules.outlines.tasks import _load_generation_input
from app.modules.projects import web_sources
from app.modules.projects.ingest.plain import PlainTextParser
from app.modules.projects.models import Project, ProjectSource
from app.modules.projects.sources import prepare_outline_sources

URL = "https://java.agentscope.io/v2/zh/docs/harness/architecture"
REQUEST = f"{URL}你去提取这个网站的内容，然后整理成ppt"
BODY = (
    "# Harness 架构\n\nHarness 通过统一执行上下文协调模型、工具和状态。"
    "\n\n## 状态管理\n\n检查点保存执行状态。"
)


@pytest.fixture
def firecrawl(monkeypatch):
    settings = Settings(
        _env_file=None,
        firecrawl_api_key="web-source-test-key",
        travel_service_retries=0,
        travel_web_requests_per_minute=60_000,
    )
    calls = []
    response = {"success": True, "data": {"markdown": BODY}}

    def handler(request):
        assert str(request.url) == "https://api.firecrawl.dev/v2/scrape"
        calls.append(json.loads(request.content))
        return httpx.Response(200, json=response)

    client_type = httpx.AsyncClient
    monkeypatch.setattr(web_sources, "get_settings", lambda: settings)
    monkeypatch.setattr(
        web_sources.httpx,
        "AsyncClient",
        lambda: client_type(transport=httpx.MockTransport(handler)),
    )
    return calls, response, settings


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (URL, [URL]),
        (REQUEST, [URL]),
        (f"{URL}\n你去提取这个网站的内容，然后整理成ppt", [URL]),
        (f"{URL}你去提取这个网站的内容", [URL]),
        (f"{URL}请提取网页内容并整理成ppt", [URL]),
        (f"{URL}帮我读取这个网页，整理成ppt", [URL]),
        (f"{URL}提取这个网站的内容，然后整理成ppt", [URL]),
        (f"请根据[网站]({URL})整理成 PPT", [URL]),
        (f"Read {URL} and make slides", [URL]),
        ("https://例子.中国/技术/架构?q=状态", ["https://例子.中国/技术/架构?q=状态"]),
        ("https://example.com/提取网页内容", ["https://example.com/提取网页内容"]),
        ("https://example.com/?q=总结网站", ["https://example.com/?q=总结网站"]),
        (
            f"{URL}你去提取这个网站的内容\nhttps://example.com/资料帮我整理这个网页",
            [URL, "https://example.com/资料"],
        ),
        (f"参考文献：{URL}。Harness 管理运行状态。", []),
        ("普通主题输入", []),
    ],
)
def test_detects_url_requests_without_fetching_document_citations(text, expected):
    assert web_sources.requested_web_urls(text) == expected


def test_rejects_unsupported_urls_and_excessive_requests():
    for text in ["https://localhost/private", "http://example.com/page"]:
        with pytest.raises(HTTPException, match="HTTPS"):
            web_sources.requested_web_urls(text)
    with pytest.raises(HTTPException, match="最多"):
        web_sources.requested_web_urls("\n".join(f"https://example.com/{i}" for i in range(6)))


async def test_imports_structured_body_and_reuses_it_on_regeneration(firecrawl):
    calls, response, _ = firecrawl
    response["data"]["markdown"] += "\n" + "状态持久化。" * 2500 + "\n正文结尾标记。"
    parsed = PlainTextParser().parse(REQUEST.encode())
    source = ProjectSource(
        kind="text",
        sections=[s.model_dump() for s in parsed.sections],
        char_count=parsed.char_count,
    )
    project = Project(title="Harness", sources=[source])

    await prepare_outline_sources(project)
    saved = copy.deepcopy(source.sections)
    await prepare_outline_sources(project)

    assert len(calls) == 1 and calls[0]["url"] == URL
    assert calls[0]["formats"] == ["markdown"]
    assert calls[0]["onlyMainContent"] is True
    assert source.sections == saved
    assert any(s["heading"] == "状态管理" for s in saved)
    assert "正文结尾标记。" in "".join(s["text"] for s in saved)
    assert source.char_count == sum(len(s["text"]) for s in saved)
    assert all(len(s["text"]) <= 1800 for s in saved[1:])
    assert all(URL in s["locator"] for s in saved[1:])


async def test_research_refreshes_the_bound_section_without_replacing_frozen_excerpt(firecrawl):
    from app.infrastructure.providers.travel import TravelProviders
    from app.modules.image_decks.content_center import (
        bound_web_sections,
        refresh_bound_web_evidence,
    )
    from app.modules.travel.schemas import ResearchData

    calls, response, settings = firecrawl
    response["data"]["markdown"] = (
        "# 项目背景\n\n" + "背景说明。" * 2500 + "\n\n## 设计依据\n\n完整设计依据及结尾标记。"
    )
    sections = web_sources._page_sections(URL, "## 设计依据\n\n完整设计依")
    sources = [{**sections[0], "ref": "S1:2"}]
    original = copy.deepcopy(sources)
    requested = bound_web_sections(sources, {"S1:2"}, [{"message": "S1:2在句中截断"}])
    async with httpx.AsyncClient() as http:
        provider = TravelProviders(http, settings, ResearchData(), preserve_web_text=True)
        entries = await refresh_bound_web_evidence(provider, sources, requested)
    assert len(calls) == 1 and calls[0]["url"] == URL
    assert sources == original
    assert len(entries) == 1 and entries[0]["ref"].startswith("R:")
    assert entries[0]["text"] == "完整设计依据及结尾标记。"
    assert entries[0]["url"] == URL


@pytest.mark.parametrize("failure", ["missing_config", "empty", "not_found"])
async def test_fetch_failure_keeps_input_and_never_requests_authorization(firecrawl, failure):
    calls, response, settings = firecrawl
    if failure == "missing_config":
        settings.firecrawl_api_key = ""
    elif failure == "not_found":
        response["data"]["metadata"] = {"statusCode": 404}
    else:
        response["data"]["markdown"] = ""
    sections = [{"level": 0, "heading": None, "text": REQUEST, "locator": "第 1 段"}]
    source = ProjectSource(kind="text", sections=copy.deepcopy(sections), char_count=len(REQUEST))
    project = Project(title="Harness", sources=[source])

    with pytest.raises(HTTPException) as error:
        await prepare_outline_sources(project)
    assert "授权" not in error.value.detail
    assert source.sections == sections
    assert len(calls) == (0 if failure == "missing_config" else 1)
    if failure == "missing_config":
        assert "FIRECRAWL_API_KEY" in error.value.detail
    elif failure == "not_found":
        assert "404" in error.value.detail


@pytest.fixture
async def api(monkeypatch):
    class Queue:
        async def enqueue_job(self, *args, **kwargs):
            return object()

    async def ignore_progress(*args, **kwargs):
        pass

    monkeypatch.setattr("app.modules.outlines.progress.outline_events.publish", ignore_progress)
    app.dependency_overrides[get_queue] = Queue
    # Preserve the real ASGI client; the provider fixture patches its constructor.
    client_type = httpx.AsyncClient
    async with client_type(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client
    app.dependency_overrides.pop(get_queue, None)


async def _create_url_project(api, kind):
    registered = await api.post(
        "/api/v1/auth/register",
        json={"email": f"web_{uuid.uuid4().hex}@example.com", "password": "password123"},
    )
    headers = {"Authorization": f"Bearer {registered.json()['access_token']}"}
    created = await api.post(
        "/api/v1/projects", json={"title": "Harness 架构", "page_count": 5}, headers=headers
    )
    project_id = created.json()["id"]
    source = await api.post(
        f"/api/v1/projects/{project_id}/sources",
        json={"kind": kind, "content": REQUEST},
        headers=headers,
    )
    assert source.status_code == 201
    return project_id, headers


@pytest.mark.parametrize("kind", ["topic", "text"])
@pytest.mark.parametrize("entry", ["legacy", "tracked", "agent"])
async def test_every_outline_entry_freezes_web_body_before_starting(
    api, firecrawl, monkeypatch, kind, entry
):
    monkeypatch.setattr(get_settings(), "agent_runs_enabled", entry != "legacy")
    project_id, headers = await _create_url_project(api, kind)
    # Existing URL-only drafts must be repaired by the same regeneration entry.
    async with async_session_factory() as session:
        session.add(ProjectOutline(project_id=uuid.UUID(project_id), status="draft"))
        await session.commit()
    if entry == "agent":
        accepted = await api.post(
            f"/api/v1/projects/{project_id}/agent-runs",
            json={"skill": "outline-planning", "request_key": uuid.uuid4().hex},
            headers=headers,
        )
    else:
        accepted = await api.post(
            f"/api/v1/projects/{project_id}/outline/generate", headers=headers
        )
    assert accepted.status_code == 202, accepted.text

    async with async_session_factory() as session:
        project = await session.get(Project, uuid.UUID(project_id))
        assert project.sources[0].kind == "text"
        assert any("统一执行上下文" in s["text"] for s in project.sources[0].sections)
        signature = project_input_signature(project)
        if entry != "legacy":
            run = await session.scalar(select(AgentRun).where(AgentRun.project_id == project.id))
            assert run.input["input_version"] == signature
            assert any("统一执行上下文" in s["text"] for s in run.input["sources"])
        if entry != "agent":
            loaded = await _load_generation_input(project.id, accepted.json()["job_id"])
            assert loaded is not None
            payload, input_signature, _ = loaded
            assert input_signature == signature
            assert payload.topic_mode is False
            assert any("统一执行上下文" in s.text and URL in s.locator for s in payload.sections)
    assert len(firecrawl[0]) == 1


async def test_outline_fetch_failure_does_not_start_or_replace_outline(api, firecrawl):
    firecrawl[1]["data"]["markdown"] = ""
    project_id, headers = await _create_url_project(api, "text")
    failed = await api.post(f"/api/v1/projects/{project_id}/outline/generate", headers=headers)
    assert failed.status_code == 422
    assert "未取得可用的网页正文" in failed.json()["detail"]
    async with async_session_factory() as session:
        project = await session.get(Project, uuid.UUID(project_id))
        assert project.outline is None
        assert len(project.sources[0].sections) == 1
