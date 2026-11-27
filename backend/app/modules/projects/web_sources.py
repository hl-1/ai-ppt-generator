"""Import explicitly requested web pages using the existing Firecrawl provider."""

from __future__ import annotations

import asyncio
import re

import httpx
from fastapi import HTTPException

from app.core.config import get_settings
from app.engine.content.source import SourceSection
from app.infrastructure.providers.travel import TravelProviders, public_url
from app.modules.projects.ingest.markdown import MarkdownParser
from app.modules.projects.models import Project
from app.modules.travel.schemas import ResearchData

WEB_LOCATOR_PREFIX = "网页来源："
_URL = re.compile(r"https?://(?:[^\s<>\"'`\[\]{}()（）。，、；！？“”‘’]+|\([^\s<>\"'`]*\))+", re.I)
# A pasted URL can run straight into a Chinese request. Keep Unicode URL paths,
# but stop at an instruction suffix rather than sending that prose to Firecrawl.
_URL_REQUEST_SUFFIX = re.compile(
    r"(?<![/=?&#%])(?:"
    r"(?:请(?:你)?|你|帮我|请帮我|麻烦(?:你)?)(?:去|来)?"
    r"(?:提取|抓取|读取|爬取|访问|打开|获取|解析|总结|整理|生成|制作)|"
    r"(?:提取|抓取|读取|解析|总结|整理)(?:这个|该|一下|网页|网站|链接|网址)"
    r")"
)
_FETCH_INTENT = re.compile(
    r"(?:提取|抓取|读取|爬取|访问|打开|获取|解析|总结|整理|根据|基于).{0,25}"
    r"(?:网页|网站|链接|页面|网址|内容|ppt|幻灯片)|"
    r"\b(?:fetch|scrape|read|summarize|summarise|extract)\b",
    re.I | re.S,
)
MAX_WEB_URLS = 5
MAX_WEB_SECTION_CHARS = 1_800


def requested_web_urls(text: str) -> list[str]:
    """A URL or a short fetch request is actionable; document citations are not."""
    urls = []

    def extract(match: re.Match[str]) -> str:
        candidate = match.group()
        suffix = _URL_REQUEST_SUFFIX.search(candidate)
        url = (candidate[: suffix.start()] if suffix else candidate).rstrip(".,;:!?)")
        urls.append(url)
        return candidate[len(url) :]

    remainder = _URL.sub(extract, text).strip(" \n\t.,;:!?()[]<>#-*，。；：！？（）")
    if not urls:
        return []
    if remainder and (len(remainder) > 500 or not _FETCH_INTENT.search(remainder)):
        return []
    urls = list(dict.fromkeys(urls))
    if len(urls) > MAX_WEB_URLS:
        raise HTTPException(422, f"一次最多提取 {MAX_WEB_URLS} 个网页，请分批添加")
    if any(not public_url(url, allow_official_http=True) for url in urls):
        raise HTTPException(422, "请提供可公开访问的 HTTPS 网页链接")
    return urls


def _page_sections(url: str, markdown: str) -> list[dict]:
    parsed = MarkdownParser().parse(markdown.encode("utf-8"))
    sections = []
    for section in parsed.sections:
        # Avoid losing the body to the outline workflow's per-section excerpt limit.
        chunks = [
            section.text[offset : offset + MAX_WEB_SECTION_CHARS]
            for offset in range(0, len(section.text), MAX_WEB_SECTION_CHARS)
        ] or [""]
        for index, chunk in enumerate(chunks):
            locator = f"{WEB_LOCATOR_PREFIX}{url}｜{section.locator} · {index + 1}"
            sections.append(
                SourceSection(
                    heading=section.heading,
                    level=section.level,
                    text=chunk,
                    locator=locator,
                    diagrams=section.diagrams if index == 0 else [],
                    tables=section.tables if index == 0 else [],
                ).model_dump()
            )
    return sections


def _failure(provider: TravelProviders, url: str) -> HTTPException:
    code = provider.page_error(url)
    messages = {
        "not_configured": "网页抓取服务未配置，请联系管理员配置 FIRECRAWL_API_KEY",
        "http_401": "网页抓取服务凭证无效，请联系管理员检查 Firecrawl 配置",
        "http_403": "网页抓取服务拒绝访问，请联系管理员检查 Firecrawl 权限",
        "http_402": "网页抓取服务额度不足，请联系管理员检查 Firecrawl 额度",
        "http_429": "网页抓取服务请求受限，请稍后重试",
        "timeout": "网页正文提取超时，请稍后重试或上传网页正文",
    }
    if code and code.startswith("source_http_"):
        message = f"来源网页返回 HTTP {code.removeprefix('source_http_')}，未取得正文"
    else:
        message = messages.get(code, "未取得可用的网页正文，请检查链接后重试或上传网页正文")
    return HTTPException(503 if code else 422, f"{message}（{url}）")


async def resolve_web_sources(project: Project) -> None:
    """Resolve URL requests before freezing task inputs; reuse saved page bodies."""
    pending = []
    for source in project.sources:
        if source.kind not in {"topic", "text"}:
            continue
        request = "\n\n".join(
            section.get("text", "")
            for section in source.sections
            if not section.get("locator", "").startswith(WEB_LOCATOR_PREFIX)
        )
        for url in requested_web_urls(request):
            if not any(
                section.get("locator", "").startswith(f"{WEB_LOCATOR_PREFIX}{url}｜")
                and section.get("text", "").strip()
                for section in source.sections
            ):
                pending.append((source, url))
    if not pending:
        return
    settings = get_settings()
    async with httpx.AsyncClient() as client:
        provider = TravelProviders(client, settings, ResearchData(), preserve_web_text=True)
        additions = []
        semaphore = asyncio.Semaphore(3)

        async def fetch(source, url):
            async with semaphore:
                page = await provider.scrape_page(url, url)
                sections = _page_sections(url, page.text) if page else []
                if not any(section["text"].strip() for section in sections):
                    raise _failure(provider, url)
                return source, sections

        results = await asyncio.gather(
            *(fetch(s, url) for s, url in pending), return_exceptions=True
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result
            additions.append(result)
    # Do not leave partially imported sources when any requested page fails.
    for source, sections in additions:
        source.sections = [*source.sections, *sections]
        source.char_count = sum(len(section.get("text", "")) for section in source.sections)
        # Fetched evidence uses the material-based flow rather than topic expansion.
        if source.kind == "topic":
            source.kind = "text"
            source.warnings = [
                warning
                for warning in source.warnings
                if warning != "主题内容由 AI 基于通用知识扩展，事实与数据请核实。"
            ]
