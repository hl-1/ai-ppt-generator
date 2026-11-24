"""Derive readable conversation names without changing frozen generation inputs."""

from __future__ import annotations

import hashlib
import json
import re
import time
import unicodedata
from html import unescape
from pathlib import PurePath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.modules.projects.models import Project

_URL = re.compile(r"https?://[^\s<>\"'`，。；！？]+", re.I)
_REQUEST = re.compile(
    r"^(?:(?:请帮我|请(?:你)?|帮我|麻烦(?:你)?|你)(?:去|来)?\s*"
    r"(?:根据|基于|提取|抓取|读取|爬取|访问|打开|获取|解析|总结|整理|生成|制作|做)|"
    r"(?:根据|基于)(?:这个|这些|该|https?://)|"
    r"(?:生成|制作|整理|总结|做)(?:一份|一个|一套|成|为)|"
    r"(?:read|summari[sz]e|extract|create|make)\s)",
    re.I,
)
_PLACEHOLDERS = {"未命名 ppt", "新建 ppt", "网页内容解读", "文档内容解读"}
_BOILERPLATE = {
    "主题与要求",
    "样稿说明",
    "目录",
    "首页",
    "正文",
    "概述",
    "概览",
    "介绍",
    "introduction",
    "overview",
    "contents",
    "home",
    "untitled",
    "404",
    "404 not found",
    "page not found",
    "access denied",
    "just a moment...",
}
TITLE_LIMIT = 40
TITLE_WIDTH_LIMIT = 22
TITLE_PROVIDER_POLICY = 1


def _clean(value: str) -> str:
    value = unescape(value)
    value = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", value)
    value = re.sub(r"<[^>]+>", "", value)
    value = re.sub(r"^\s*#{1,6}\s+", "", value)
    value = re.sub(r"[*`]+", "", value)
    return re.sub(r"\s+", " ", value).strip(" \t\r\n\"'“”‘’《》#：:，,。.")


def _shorten(value: str) -> str:
    value = plain_title(value)
    if title_width(value) <= TITLE_WIDTH_LIMIT:
        return value
    prefix = ""
    for char in value:
        if title_width(prefix + char) > TITLE_WIDTH_LIMIT:
            break
        prefix += char
    if prefix and prefix[-1].isascii() and prefix[-1].isalpha():
        boundary = prefix.rfind(" ")
        if boundary > TITLE_WIDTH_LIMIT // 2:
            prefix = prefix[:boundary]
    return prefix.rstrip()


def title_width(value: str) -> int:
    return sum(2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1 for char in value)


def _candidate(value: str) -> str | None:
    value = _clean(value)
    if (
        not value
        or value.casefold() in _BOILERPLATE | _PLACEHOLDERS
        or _URL.search(value)
        or _REQUEST.match(value)
    ):
        return None
    return plain_title(_shorten(value))


def plain_title(value: str) -> str:
    return " ".join(
        "".join(char if char.isalnum() or char.isspace() else " " for char in value).split()
    )


def title_input_hash(project: Project) -> str:
    payload = {
        "version": 3,
        "request": project.title,
        "brief": project.report_brief or {},
        "sources": [source.sections for source in project.sources],
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def title_status(project: Project) -> str:
    if not _automatic_title(project):
        return "ready"
    state = project.title_state or {}
    if state.get("input_hash") != title_input_hash(project):
        return "idle"
    status = state.get("status", "idle")
    if status == "failed" and state.get("provider_policy") != TITLE_PROVIDER_POLICY:
        return "idle"
    if status in {"queued", "running"} and time.time() - state.get("started_at", 0) > 120:
        return "idle"
    return status


def needs_title_generation(project: Project) -> bool:
    if title_status(project) != "idle" or not project.sources:
        return False
    sections = [section for source in project.sources for section in source.sections or []]
    # Wait for fetched evidence; a URL alone cannot establish the page's subject.
    has_web = any(section.get("locator", "").startswith("网页来源：") for section in sections)
    if has_web or any(source.kind == "document" for source in project.sources):
        return True
    from fastapi import HTTPException

    from app.modules.projects.web_sources import requested_web_urls

    try:
        return not any(
            requested_web_urls(
                "\n\n".join(section.get("text", "") for section in source.sections or [])
            )
            for source in project.sources
        )
    except HTTPException:
        return False


def _request_subject(value: str) -> str | None:
    value = _URL.sub(" ", value)
    value = re.sub(r"[（(\[\])]", " ", value)
    value = _clean(value)
    value = re.sub(r"^(?:请帮我|请(?:你)?|帮我|麻烦(?:你)?|你)(?:去|来)?\s*", "", value)
    value = re.sub(
        r"^(?:根据|基于)(?:这个|这些|该)?(?:网页|网站|链接|网址|内容|材料|文档)?[，,：:\s]*",
        "",
        value,
    )
    value = re.sub(r"^(?:制作|生成|做|整理)(?:一份|一个|一套)?(?:关于|有关)?\s*", "", value)
    value = re.sub(
        r"(?:的)?\s*(?:PPT|幻灯片|演示文稿|演示文档)(?:[，,。\s].*)?$", "", value, flags=re.I
    )
    if re.fullmatch(
        r"(?:根据|基于)?(?:这个|这些|该)?(?:网页|网站|链接|网址|内容|材料|文档)?", value
    ):
        return None
    return _candidate(value)


def _automatic_title(project: Project) -> bool:
    state = project.title_state or {}
    if "automatic" in state:
        return bool(state["automatic"])
    title = project.title.strip()
    if (
        title.casefold() in _PLACEHOLDERS
        or _URL.search(title)
        or _REQUEST.match(title)
        or title.startswith("#")
    ):
        return True
    for source in project.sources:
        if source.filename and title == PurePath(source.filename).stem[:60]:
            return True
        for section in source.sections or []:
            first = next(
                (line.strip() for line in section.get("text", "").splitlines() if line.strip()), ""
            )
            if len(title) > TITLE_LIMIT and title == first[:60]:
                return True
    return False


def project_display_title(project: Project) -> str:
    """Prefer an authored cover, then real source headings, then the request subject.

    Legacy URL names are resolved at read time. Mutating project.title here would
    invalidate confirmed outlines and image review signatures for existing decks.
    """
    if not _automatic_title(project):
        return project.title
    if title_status(project) == "ready":
        if title := plain_title((project.title_state or {}).get("title", "")):
            return title

    request_sections = [
        (source.kind, section.get("text", ""))
        for source in project.sources
        for section in source.sections or []
        if not section.get("locator", "").startswith("网页来源：")
    ]
    request_texts = [text for _, text in request_sections]
    # An explicit naming request takes precedence over inferred subject headings.
    for kind, text in request_sections:
        if kind == "document" or len(text) > 500 or (kind != "topic" and not _URL.search(text)):
            continue
        match = re.search(
            r"(?:标题|题目)(?:为|是|叫作|叫|[:：])\s*[《“\"]([^》”\"\n]{2,80})[》”\"]", text
        )
        if match and (title := _candidate(match.group(1))):
            return title

    if project.outline is not None:
        for page in project.outline.pages or []:
            if page.get("page_role") == "cover" and (title := _candidate(page.get("title", ""))):
                return title

    headings = [
        (section.get("level", 0), section.get("heading", ""))
        for source in project.sources
        for section in source.sections or []
        if section.get("level", 0) > 0 and section.get("heading")
    ]
    for _, heading in sorted(headings, key=lambda item: item[0]):
        if title := _candidate(heading):
            return title

    for text in request_texts:
        for line in text.splitlines():
            if title := _request_subject(line):
                return title
    if title := _request_subject(project.title):
        return title
    return (
        "网页内容解读"
        if any(_URL.search(text) for text in [project.title, *request_texts])
        else "文档内容解读"
    )


def refresh_draft_title(project: Project) -> None:
    """Name new drafts after extraction, before any generation signature is frozen."""
    if project.outline is None and project.status == "draft" and _automatic_title(project):
        project.title = project_display_title(project)
