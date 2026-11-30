"""Shared evidence and versioned, independently reviewed page preparation.

No image calls live here. Successful drafts and reviews survive cancellation and
are reusable across outline edits, sample generation and subsequent deck runs.
"""

import asyncio
import copy
import json
import re
import time
import uuid
from contextlib import asynccontextmanager

from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from app.core.config import get_settings
from app.engine.content.image_outline import image_outline_page
from app.engine.content.outline import EvidenceItem
from app.infrastructure.database.session import async_session_factory, engine
from app.infrastructure.llm.client import StructuredChatClient
from app.infrastructure.llm.errors import (
    EvidenceValidationError,
    InvalidModelOutputError,
    VisibleTextLimitError,
)
from app.infrastructure.llm.skill import create_skill_chat_model, skill_api_key, skill_model_config
from app.modules.agents.budgets import root_limits
from app.modules.agents.contracts import fingerprint
from app.modules.agents.registry import AgentSpec, load_agent
from app.modules.agents.runtime import ExecutionContext, execution_context
from app.modules.image_decks.citations import visible_copy, without_internal_refs
from app.modules.image_decks.content_models import ContentCheckpoint
from app.modules.image_decks.schemas import DeckVisualSystem

CONTRACT = "shared-content-v1"


class ContentBaseline(DeckVisualSystem):
    terminology: list[str] = Field(default_factory=list, max_length=100)
    facts: list[EvidenceItem] = Field(default_factory=list, max_length=100)


class PreparedCopy(BaseModel):
    page_id: str
    visible_text: list[str] = Field(min_length=1, max_length=20)
    speaker_notes: str = Field(max_length=12000)
    composition: str = Field(min_length=10, max_length=2000)


class PreparedCopyCorrections(BaseModel):
    pages: list[PreparedCopy] = Field(min_length=1, max_length=3)


class PreparedPage(PreparedCopy):
    evidence: list[EvidenceItem] = Field(default_factory=list, max_length=30)
    gaps: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="当前文案中无依据的事实、来源冲突或明确要求缺失的关键内容；不含已删去的断言",
    )
    warnings: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="不阻止本页成立的资料提示、已省略的无依据内容及其他页面负责的细节",
    )


class PreparedContentBatch(BaseModel):
    pages: list[PreparedPage] = Field(min_length=1, max_length=100)


def project_context(project, *, pages=None, sources=None, blueprint=None):
    from app.modules.agents.service import source_snapshot
    from app.modules.image_decks.resources import bundle

    return {
        "title": project.title,
        "audience": project.audience,
        "tone": project.tone,
        "content_density": project.content_density,
        "instructions": [item["content"] for item in project.instructions or []],
        "report_brief": project.report_brief or {},
        "pages": copy.deepcopy(pages if pages is not None else project.outline.pages),
        "blueprint": copy.deepcopy(
            blueprint if blueprint is not None else project.outline.blueprint
        ),
        "sources": copy.deepcopy(sources if sources is not None else source_snapshot(project)),
        "text_model_config": skill_model_config(),
        "method": project.generation_method,
        "style": project.skill_style,
        "style_resources_hash": bundle(project.generation_method, project.skill_style)[
            "content_hash"
        ],
        "role_specs": {
            r: load_agent(r).model_dump(mode="json")
            for r in ("coordinator", "content", "reviewer", "researcher")
        },
    }


def page_id(page):
    return str(page["id"])


def outline_index(context):
    return [
        {
            "id": page_id(p),
            "title": p["title"],
            "objective": p.get("objective", ""),
            "key_message": p.get("key_message", ""),
            "key_points": p.get("key_points", []),
            "source_refs": p.get("source_refs", []),
            "review_with": p.get("review_with", []),
        }
        for p in context["pages"]
    ]


def relevant_sources(context, pages):
    refs = {ref for p in pages for ref in p.get("source_refs", [])}
    return [s for s in context["sources"] if s["ref"] in refs]


def evidence_versions(sources):
    # A change in an unrelated section must not invalidate this page's text.
    return [
        {
            "ref": s["ref"],
            "source_id": s.get("source_id"),
            "section_id": s.get("section_id"),
            "content_hash": fingerprint(
                {k: v for k, v in s.items() if k not in {"source_version", "content_hash"}}
            ),
        }
        for s in sources
    ]


def brief(context):
    return {
        k: context.get(k)
        for k in (
            "title",
            "audience",
            "tone",
            "instructions",
            "content_density",
            "report_brief",
            "blueprint",
            "method",
        )
    }


def contract(context):
    return {
        "version": CONTRACT,
        "brief": brief(context),
        "model": context["text_model_config"],
        "style_resources": context.get("style_resources_hash"),
        "roles": {
            r: context.get("role_specs", {}).get(r, {}).get("content_hash")
            or load_agent(r).content_hash
            for r in ("coordinator", "content", "reviewer", "researcher")
        },
    }


def page_input(context, page):
    return fingerprint(
        {
            "contract": contract(context),
            "page": image_outline_page(page),
            "sources": evidence_versions(relevant_sources(context, [page])),
        }
    )


def review_groups(context, size=3):
    """Keep declared dependencies together; pack independent components into small batches."""
    pages = context["pages"]
    parents = list(range(len(pages)))

    def find(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    for i, page in enumerate(pages):
        for position in page.get("review_with", []):
            if not 1 <= position <= len(pages):
                raise ValueError("审核依赖指向不存在的页面")
            parents[find(i)] = find(position - 1)
    components = {}
    for i, page in enumerate(pages):
        components.setdefault(find(i), []).append(page_id(page))
    groups, pending = [], []
    for component in components.values():
        if pending and len(pending) + len(component) > size:
            groups.append(pending)
            pending = []
        pending.extend(component)
        if len(pending) >= size:
            groups.append(pending)
            pending = []
    if pending:
        groups.append(pending)
    return groups


async def read(project_id, kind, key):
    started = time.monotonic()
    hit = None
    async with async_session_factory() as session:
        row = await session.scalar(
            select(ContentCheckpoint).where(
                ContentCheckpoint.project_id == project_id,
                ContentCheckpoint.kind == kind,
                ContentCheckpoint.input_hash == key,
            )
        )
        if row and row.content_hash == fingerprint(row.payload):
            hit = copy.deepcopy(row.payload)
    if current := execution_context.get():
        memory = current.state.setdefault("memory", {"lookups": 0, "hits": 0, "lookup_ms": 0})
        memory["lookups"] += 1
        memory["hits"] += int(hit is not None)
        memory["lookup_ms"] += round((time.monotonic() - started) * 1000, 2)
        memory["hit_kind"] = kind if hit is not None else None
    return hit


async def save(project_id, kind, key, payload):
    async with async_session_factory() as session:
        await session.execute(
            insert(ContentCheckpoint)
            .values(
                id=uuid.uuid4(),
                project_id=project_id,
                kind=kind,
                input_hash=key,
                content_hash=fingerprint(payload),
                payload=payload,
            )
            .on_conflict_do_nothing(constraint="uq_image_content_checkpoint")
        )
        if kind == "approved_group" and payload.get("acceptable"):
            from app.modules.knowledge.capture import capture_ppt

            await session.run_sync(lambda sync: capture_ppt(sync.connection(), project_id))
        await session.commit()
    return await read(project_id, kind, key)


def research_key(context, ids):
    return fingerprint(
        {
            "version": 2,
            "contract": contract(context),
            "ids": ids,
            "inputs": [page_input(context, p) for p in context["pages"] if page_id(p) in ids],
            "sources": evidence_versions(context["sources"]),
        }
    )


def bound_web_sections(sources, used, issues):
    from app.modules.projects.web_sources import WEB_LOCATOR_PREFIX

    feedback = json.dumps(issues, ensure_ascii=False)
    explicit_refs = set(re.findall(r"(?<![A-Za-z0-9_:])S\d+:\d+(?![A-Za-z0-9_:])", feedback))
    bound = [s for s in sources if s["ref"] in (explicit_refs or used)]
    by_url = {}
    for source in bound:
        locator = source.get("locator", "")
        if locator.startswith(WEB_LOCATOR_PREFIX) and "｜" in locator:
            url = locator.removeprefix(WEB_LOCATOR_PREFIX).split("｜", 1)[0]
            by_url.setdefault(url, set()).add(source.get("heading"))
    return by_url


async def refresh_bound_web_evidence(provider, sources, by_url):
    """Retrieve the original section when its saved excerpt cannot support a claim."""
    from app.modules.projects.web_sources import _page_sections

    existing = {(s.get("locator"), s.get("text")) for s in sources}
    entries = []
    for url, headings in list(by_url.items())[:3]:
        page = await provider.scrape_page(url, url)
        if not page:
            continue
        for section in _page_sections(url, page.text):
            if (
                section["heading"] not in headings
                or not section["text"].strip()
                or (section["locator"], section["text"]) in existing
            ):
                continue
            digest = fingerprint(section)
            entries.append({**section, "ref": f"R:{digest[:12]}", "source_id": digest, "url": url})
    return entries


async def research_sources(project_id, context, ids, issues):
    """Only unresolved evidence issues activate the research Skill and its bounded tools."""
    key = research_key(context, ids)
    async with preparation_lock(project_id, "research:" + key):
        cached = await read(project_id, "group_research", key)
        if cached is not None:
            return cached
        async with role_context("researcher", context):
            current = execution_context.get()

            async def use_tool(name):
                if name not in current.role_spec.tools_for(current.skill):
                    raise ValueError("研究角色或Skill未授权此工具")
                current.check_budget()
                if current.usage["tool_calls"] >= current.max_tool_calls:
                    from app.modules.agents.runtime import BudgetExhausted

                    raise BudgetExhausted("任务达到工具调用次数上限")
                if current.durable_run:
                    from app.modules.agents.budgets import reserve, settle

                    call = await reserve(current.durable_run, "tool")
                    await settle(current.durable_run, call)
                current.usage["tool_calls"] += 1
                await current.emit(
                    "tool_started", {"tool": name, "message": "正在补充当前分片的证据"}
                )

            await use_tool("search_project_sources")
            pages = [p for p in context["pages"] if page_id(p) in ids]
            used = {ref for p in pages for ref in p.get("source_refs", [])}
            query = " ".join([p["title"] for p in pages] + [i["message"] for i in issues])[:300]
            terms = {query[i : i + 2] for i in range(len(query) - 1) if " " not in query[i : i + 2]}
            ranked = sorted(
                (s for s in context["sources"] if s["ref"] not in used),
                key=lambda s: sum(term in s.get("text", "") for term in terms),
                reverse=True,
            )
            entries = [s for s in ranked if any(t in s.get("text", "") for t in terms)][:5]
            refreshed = []
            web_sections = bound_web_sections(context["sources"], used, issues)
            if (web_sections or not entries) and get_settings().firecrawl_api_key:
                await use_tool("search_web")
                import httpx

                from app.infrastructure.providers.travel import TravelProviders
                from app.modules.travel.schemas import ResearchData

                async with httpx.AsyncClient() as http:
                    provider = TravelProviders(
                        http, get_settings(), ResearchData(), preserve_web_text=True
                    )
                    refreshed = await refresh_bound_web_evidence(
                        provider, context["sources"], web_sections
                    )
                    if not refreshed and not entries:
                        await provider.search(query)
                        for source in provider.data.sources:
                            data = source.model_dump(mode="json")
                            digest = fingerprint(data)
                            entries.append({"ref": f"R:{digest[:12]}", "source_id": digest, **data})
            result = {"entries": [*refreshed, *entries], "skill_hash": current.skill.content_hash}
            # A failed or unchanged web refresh must remain retryable in subsequent runs.
            if web_sections and not refreshed:
                return result
            return await save(
                project_id,
                "group_research",
                key,
                result,
            )


@asynccontextmanager
async def role_context(role, snapshot=None):
    """Separate author/reviewer instructions while retaining the parent's durable budget."""
    parent = execution_context.get()
    frozen = (snapshot or {}).get("role_specs", {}).get(role)
    spec = AgentSpec.model_validate(frozen) if frozen else load_agent(role)
    skill = spec.skills[
        {
            "coordinator": "outline-planning",
            "content": "slide-content",
            "reviewer": "deck-review",
            "researcher": "material-research",
        }[role]
    ]
    if parent:
        from dataclasses import replace

        state = copy.deepcopy(parent.state)
        state["usage"] = parent.usage
        context = replace(parent, skill=skill, role_spec=spec, state=state)
    else:
        context = ExecutionContext(
            skill=skill, role_spec=spec, max_model_calls=50, max_tokens=512000, timeout_seconds=3600
        )
    token = execution_context.set(context)
    try:
        yield
    finally:
        execution_context.reset(token)


def chat(model=None, config=None):
    return StructuredChatClient(
        model=model or create_skill_chat_model(config),
        api_key=skill_api_key(config),
        credential_name="SKILL_LLM_API_KEY",
    )


def validate_evidence(items, sources, *, page_id=None):
    originals = {s["ref"]: s.get("text", "") for s in sources}
    issues = []
    for index, item in enumerate(items):
        reason = (
            "empty_quote"
            if not item.quote.strip()
            else "unknown_source"
            if item.source_ref not in originals
            else "quote_not_found"
            if "".join(item.quote.split()) not in "".join(originals[item.source_ref].split())
            else None
        )
        if reason:
            issues.append(
                {
                    "page_id": page_id,
                    "evidence_index": index,
                    "source_ref": item.source_ref,
                    "reason": reason,
                }
            )
    if issues:
        raise EvidenceValidationError(issues)


@asynccontextmanager
async def preparation_lock(project_id, key):
    """Deduplicate concurrent outline/background/image preparation, across Workers."""
    lock = int.from_bytes(
        bytes.fromhex(fingerprint([str(project_id), key]))[:8], "big", signed=True
    )
    async with engine.begin() as connection:
        while not await connection.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": lock}
        ):
            current = execution_context.get()
            if current:
                current.check_budget()
            await asyncio.sleep(0.2)
        yield


async def baseline(project_id, context, client):
    async with preparation_lock(
        project_id, fingerprint({"contract": contract(context), "index": outline_index(context)})
    ):
        return await _baseline(project_id, context, client)


async def _baseline(project_id, context, client):
    key = fingerprint(
        {
            "contract": contract(context),
            "index": outline_index(context),
            "sources": evidence_versions(relevant_sources(context, context["pages"])),
            "style": context.get("style"),
        }
    )
    cached = await read(project_id, "baseline", key)
    if cached:
        return cached
    sources = relevant_sources(context, context["pages"])
    from app.modules.image_decks.resources import bundle

    async with role_context("coordinator", context):
        value = await client.complete(
            ContentBaseline,
            system="规划共享内容基线与统一视觉规范。检查用户目标、页面分工、关键数字口径与术语。"
            "facts只提取各页实际需要的事实，quote必须逐字来自原文；不补全无依据数字。"
            "视觉规范明确配色、中文字体、层级、留白和图形语言，不逐页展开提示词。",
            user=json.dumps(
                {
                    "brief": brief(context),
                    "outline": outline_index(context),
                    "sources": sources,
                    "style": bundle(context["method"], context.get("style"))["style_text"],
                },
                ensure_ascii=False,
            ),
            purpose="建立整稿共享依据与视觉规范",
            max_tokens=6000,
        )
    validate_evidence(value.facts, sources)
    from app.modules.agents.contracts import ReviewReport

    async with role_context("reviewer", context):
        candidates = {
            page_id(p): {
                **image_outline_page(p),
                "shared_facts": [
                    f.model_dump() for f in value.facts if f.source_ref in p.get("source_refs", [])
                ],
            }
            for p in context["pages"]
        }
        review = await client.complete(
            ReviewReport,
            system="独立审核整稿规划和共享事实。检查用户要求覆盖、页面职责重复、关键结论冲突、"
            "事实与原文口径。当前只审核计划，不要求最终正文、讲稿或图片已经存在。"
            "只报告可定位的内容或证据问题，page_id只能使用候选键。"
            "主观风格偏好和可选背景资料记warning。",
            user=json.dumps(
                {"brief": brief(context), "candidates": candidates, "sources": sources},
                ensure_ascii=False,
            ),
            purpose="独立审核整稿内容计划",
            max_tokens=6000,
        )
        if any(issue.page_id not in candidates for issue in review.issues):
            raise InvalidModelOutputError("整稿审核引用未知页面")
        report = review.model_dump(mode="json")
    return await save(
        project_id,
        "baseline",
        key,
        {
            **value.model_dump(),
            "review": report,
            "key": key,
        },
    )


def validate_batch(result, pages, sources, context):
    expected = {page_id(p): p for p in pages}
    ids = [p.page_id for p in result.pages]
    if len(ids) != len(expected) or set(ids) != set(expected):
        raise InvalidModelOutputError("分片必须恰好覆盖指定页面，不得增删或重复")
    positions = {page_id(p): i for i, p in enumerate(context["pages"], 1)}
    over_limit = []
    for value in result.pages:
        value.visible_text = visible_copy(value.visible_text)
        if not value.visible_text or not any(t.strip() for t in value.visible_text):
            raise InvalidModelOutputError("分片上屏文案不能为空")
        if not value.speaker_notes.strip():
            raise InvalidModelOutputError("分片必须准备完整讲稿")
        value.speaker_notes = without_internal_refs(value.speaker_notes)
        value.composition = without_internal_refs(value.composition)
        used = sum(len("".join(t.split())) for t in value.visible_text)
        limit = 120 if positions[value.page_id] == 1 else 360
        if used > limit:
            over_limit.append(
                {
                    "page_id": value.page_id,
                    "page_number": positions[value.page_id],
                    "title": expected[value.page_id]["title"],
                    "used": used,
                    "limit": limit,
                }
            )
        validate_evidence(value.evidence, sources, page_id=value.page_id)
    if over_limit:
        raise VisibleTextLimitError(over_limit)


async def prepare_group(project_id, context, ids, shared, client, checkpoint=None, **kwargs):
    inputs = [page_input(context, p) for p in context["pages"] if page_id(p) in ids]
    async with preparation_lock(project_id, fingerprint(inputs)):
        return await _prepare_group(project_id, context, ids, shared, client, checkpoint, **kwargs)


async def _prepare_group(
    project_id,
    context,
    ids,
    shared,
    client,
    checkpoint=None,
    *,
    draft_only=False,
    audit_only=False,
    previous_pages=None,
    feedback_issues=None,
):
    """An independently audited shard. Failure never authorizes an image."""
    pages = [p for p in context["pages"] if page_id(p) in ids]
    inputs = {page_id(p): page_input(context, p) for p in pages}
    policy = {k: shared[k] for k in ("core_message", "terminology")}
    policy["facts"] = [
        f
        for f in shared["facts"]
        if f["source_ref"] in {r for p in pages for r in p.get("source_refs", [])}
    ]
    errors = [
        i for i in shared["review"]["issues"] if i["severity"] == "error" and i["page_id"] in ids
    ]
    research = await read(project_id, "group_research", research_key(context, ids))
    key = fingerprint(
        {"inputs": inputs, "policy": policy, "global_issues": errors, "research": research}
    )
    cached = await read(project_id, "approved_group", key)
    if cached:

        def text_contract(value):
            return {
                k: value.get(
                    k,
                    []
                    if k in {"visible_text", "gaps", "warnings", "evidence", "source_entries"}
                    else "",
                )
                for k in (
                    "visible_text",
                    "speaker_notes",
                    "composition",
                    "gaps",
                    "warnings",
                    "evidence",
                    "source_entries",
                )
            }

        changed = {
            sid: text_contract(value)
            for sid, value in (previous_pages or {}).items()
            if text_contract(value) != text_contract(cached["pages"][sid])
        }
        if not changed:
            return cached
        key = fingerprint({"base": key, "overrides": changed})
        override = await read(project_id, "approved_group", key)
        if override:
            return override
    sources = relevant_sources(context, pages)
    supplemental = (research or {}).get("entries", [])
    sources = list({s["ref"]: s for s in [*sources, *supplemental]}.values())
    previous, feedback = copy.deepcopy(previous_pages or {}), feedback_issues or errors
    for p in pages:
        draft = await read(project_id, "page_draft", inputs[page_id(p)])
        if draft and page_id(p) not in previous:
            previous[page_id(p)] = draft
    from app.modules.agents.native import review_candidates

    report = {"issues": []}
    for attempt in range(3):
        if checkpoint:
            await checkpoint()
        evidence_issues = [i for i in feedback if i.get("owner") == "researcher"]
        if evidence_issues and research is None and not (draft_only or audit_only):
            research = await research_sources(project_id, context, ids, evidence_issues)
            supplemental = research["entries"]
            sources = list({s["ref"]: s for s in [*sources, *supplemental]}.values())
            key = fingerprint(
                {"inputs": inputs, "policy": policy, "global_issues": errors, "research": research}
            )
        revise = (set(ids) - previous.keys()) | {i["page_id"] for i in feedback}
        if revise and not audit_only:
            payload = {
                "brief": brief(context),
                "shared": policy,
                "outline": outline_index(context),
                "pages": [image_outline_page(p) for p in pages if page_id(p) in revise],
                "sources": sources,
                "previous": previous,
                "feedback": feedback,
            }
            async with role_context("content", context):
                result = await client.complete(
                    PreparedContentBatch,
                    system="一次准备当前分片的最终上屏文案、讲稿、逐页构图与证据。"
                    "visible_text包含标题及所有图表标签；封面最多120字符，其余页360字符。"
                    "speaker_notes承载解释。composition描述真实图示关系与布局，"
                    "只能使用visible_text中的文字与有依据数据，不增加新事实。"
                    "与整稿页面分工保持一致，避免重复；gaps只列实际断言缺乏依据或必需内容缺失。"
                    "不能自动修正用户要求，资料建议记warnings。quote逐字来自原文。"
                    "只返回pages，不输出图片提示词。根据feedback只修改指定页面。",
                    user=json.dumps(payload, ensure_ascii=False),
                    purpose="分片定稿文案、讲稿与构图",
                    max_tokens=12000,
                )
            try:
                validate_batch(result, [p for p in pages if page_id(p) in revise], sources, context)
            except InvalidModelOutputError as error:
                feedback = [
                    {
                        "issue_id": f"format:{sid}",
                        "severity": "error",
                        "owner": "content",
                        "page_id": sid,
                        "message": str(error),
                        "acceptance": "只返回指定页面，保留页面ID，满足字数与原文引用约束",
                    }
                    for sid in revise
                ]
                report = {"issues": feedback}
                continue
            for value in result.pages:
                data = {
                    **value.model_dump(),
                    "gap_policy_version": 2,
                    "source_entries": supplemental,
                    "source_refs": next(
                        p.get("source_refs", []) for p in pages if page_id(p) == value.page_id
                    ),
                    "input_hash": inputs[value.page_id],
                }
                previous[value.page_id] = data
                if attempt == 0:
                    await save(project_id, "page_draft", inputs[value.page_id], data)
        if draft_only:
            return {
                "key": key,
                "pages": previous,
                "input_hashes": inputs,
                "acceptable": False,
                "issues": [],
            }
        if set(previous) != set(ids):
            raise ValueError("分片缺少已保存文案，不能审核或生图")
        audit_key = fingerprint({"key": key, "pages": previous})
        report = await read(project_id, "content_review", audit_key)
        if report is None:
            async with role_context("reviewer", context):
                report = await review_candidates(
                    client,
                    previous,
                    sources,
                    content_only=True,
                    assess_legacy_gaps=True,
                    review_context={
                        "brief": brief(context),
                        "shared": policy,
                        "outline": outline_index(context),
                        "requirements": "检查最终文案、讲稿、构图关系和关联页，修复先前意见",
                        "previous_issues": errors,
                    },
                )
            report = await save(project_id, "content_review", audit_key, report)
        feedback = [i for i in report["issues"] if i["severity"] == "error"]
        if not feedback:
            if checkpoint:
                await checkpoint()
            return await save(
                project_id,
                "approved_group",
                key,
                {
                    "key": key,
                    "pages": previous,
                    "issues": report["issues"],
                    "acceptable": True,
                    "input_hashes": inputs,
                    "review_hash": audit_key,
                    "content_hash": fingerprint(previous),
                },
            )
        if audit_only:
            break
    return {"key": key, "pages": previous, "issues": report["issues"], "acceptable": False}


async def prepare_outline(project_id, context, client, checkpoint):
    parent = execution_context.get()
    token = None
    if parent is None:
        limits = root_limits(len(context["pages"]))
        local = ExecutionContext(
            skill=load_agent("coordinator").skills["outline-planning"],
            max_model_calls=limits["model_calls"],
            max_tokens=limits["tokens"],
            timeout_seconds=get_settings().skill_deck_timeout_seconds,
        )
        token = execution_context.set(local)
    current = execution_context.get()
    try:
        async with asyncio.timeout(max(1, current.timeout_seconds - current.elapsed)):
            return await _prepare_outline(project_id, context, client, checkpoint)
    finally:
        if token is not None:
            execution_context.reset(token)


async def _prepare_outline(project_id, context, client, checkpoint):
    await checkpoint()
    shared = await baseline(project_id, context, client)
    semaphore = asyncio.Semaphore(max(1, get_settings().skill_llm_concurrency))

    async def prepare(ids):
        async with semaphore:
            return await prepare_group(project_id, context, ids, shared, client, checkpoint)

    results = await asyncio.gather(
        *(prepare(ids) for ids in review_groups(context)), return_exceptions=True
    )
    for result in results:
        if isinstance(result, BaseException):
            raise result
    errors = [i for result in results for i in result["issues"] if i["severity"] == "error"]
    if errors:
        raise InvalidModelOutputError("内容审核未通过：" + "；".join(i["message"] for i in errors))
    return {
        "status": "ready",
        "groups": len(results),
        "prepared_pages": len(context["pages"]),
        "pages": {
            sid: {
                k: page[k] for k in ("visible_text", "speaker_notes", "composition", "input_hash")
            }
            for result in results
            for sid, page in result["pages"].items()
        },
    }
