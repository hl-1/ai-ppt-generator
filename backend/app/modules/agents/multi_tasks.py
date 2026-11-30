"""Leased, isolated role execution on the existing ARQ Worker."""

import asyncio
import copy
import json
import logging
import uuid
from contextlib import suppress
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.config import get_settings
from app.core.skill_catalog import is_image_method
from app.infrastructure.database.session import async_session_factory
from app.infrastructure.llm.client import (
    StructuredChatClient,
    chat_api_key,
    chat_model_config,
    create_chat_model,
)
from app.infrastructure.llm.errors import InvalidModelOutputError, ModelOutputTruncatedError
from app.infrastructure.llm.skill import create_skill_chat_model, skill_api_key, skill_model_config
from app.modules.agents import image_workflow, outbox, planning_cache
from app.modules.agents.artifacts import inputs_for, publish
from app.modules.agents.budgets import CapacityDeferred, TokenSettlementDeferred
from app.modules.agents.contracts import fingerprint
from app.modules.agents.leases import claim, fenced, renew
from app.modules.agents.models import AgentCall, AgentRun
from app.modules.agents.native import draft_content, draft_design, review_candidates, with_evidence
from app.modules.agents.orchestrator import (
    REACT_VERSION,
    VERSION,
    advance,
    cancel_tree,
    finish_root,
    initialize,
)
from app.modules.agents.registry import AgentSpec
from app.modules.agents.runtime import (
    BudgetExhausted,
    ExecutionContext,
    RunCancelled,
    execution_context,
)
from app.modules.agents.service import TERMINAL, add_event
from app.modules.agents.skills import Skill
from app.modules.projects.models import Project

logger = logging.getLogger(__name__)


class DeckPlanSummary(BaseModel):
    goal: str = Field(description="本次演示文稿的目标")
    audience_summary: str = Field(description="目标受众及其需要理解或决定的内容")
    terminology: list[str] = Field(default_factory=list, description="术语字符串列表，每项为纯文本")


class EvidenceAssessment(BaseModel):
    conflicts: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)


def chat_for(root, worker):
    cfg = get_settings()
    frozen = root.input["text_model_config"]
    if is_image_method(root.skill_name) or is_image_method(root.input.get("generation_method")):
        model = worker.get("skill_chat_model")
        current_config = skill_model_config(
            fixed_delivery=root.input.get("execution_policy") == "fixed-image-v1"
        )
        if model is None or worker.get("skill_model_config", current_config) != frozen:
            model = create_skill_chat_model(frozen)
        return StructuredChatClient(
            model=model, api_key=skill_api_key(frozen), credential_name="SKILL_LLM_API_KEY"
        )
    model = worker.get("chat_model")
    if model is None or worker.get("chat_model_config", chat_model_config(cfg)) != frozen:
        model = create_chat_model(cfg, config=frozen)
    return StructuredChatClient(model=model, api_key=chat_api_key(cfg, config=frozen))


async def require_tool(run, name):
    spec = AgentSpec.model_validate(run.agent_spec)
    if name not in spec.tools_for(Skill.model_validate(run.skill)):
        raise ValueError("角色或阶段未授权此工具")
    from app.modules.agents.budgets import reserve, settle

    call = await reserve(run, "tool")
    await settle(run, call)


async def perform(run, root, refs, worker):
    if run.stage == "auto_text_repair":
        from app.modules.image_decks.auto_text_repair import repair_candidate

        result = await repair_candidate(run, root, chat_for(root, worker))
        if root.input.get("image_action") != "review" and result.get("repaired"):
            return "image", result["candidate"]
        return "text_repair", result
    cached = await planning_cache.lookup(run, root, refs)
    if cached is not None:
        return cached
    if run.executor_version == REACT_VERSION and root.input.get("image_action") != "review":
        from app.modules.agents.react_execution import perform_react

        return await perform_react(run, root, refs, worker)
    return await _perform(run, root, refs, worker)


async def _perform(run, root, refs, worker):
    if root.input.get("workflow_phase"):
        from app.modules.agents.presentation_workflow import perform_preparation

        return await perform_preparation(run, root, worker)
    chat = chat_for(root, worker)
    payloads = {r["kind"]: r["payload"] for r in refs}
    sid = run.input.get("page_id")
    image = is_image_method(root.skill_name)
    feedback = run.input.get("feedback")
    if run.stage == "content_research":
        from app.modules.image_decks.content_center import research_sources

        return "content_research", await research_sources(
            root.project_id, root.input["content_context"], run.input["page_ids"], feedback
        )
    if run.stage in {
        "content_baseline",
        "content_batch",
        "content_batch_review",
        "approved_content",
    }:
        from app.modules.image_decks import content_center

        context = root.input["content_context"]
        if run.stage == "content_baseline":
            await require_tool(run, "generate_outline")
            return "content_baseline", await content_center.baseline(root.project_id, context, chat)
        if run.stage == "approved_content":
            approval = payloads["content_batch_review"]
            from app.modules.agents.fixed_image import enabled, page_passed

            if not (page_passed(approval, sid) if enabled(root) else approval["acceptable"]):
                raise ValueError("当前分片文案尚未通过审核")
            return "content", {
                **approval["pages"][sid],
                "approval_key": approval["key"],
                "approval_hash": approval["content_hash"],
            }
        shared = payloads["content_baseline"]
        previous = copy.deepcopy(payloads.get("content_batch", {}).get("pages", {}))
        if run.stage == "content_batch":
            await require_tool(run, "draft_page_content")
            for page_id in run.input["page_ids"]:
                saved = root.input.get("saved_candidates", {}).get(page_id)
                if saved and page_id not in previous:
                    value = copy.deepcopy(saved["version"])
                    value.setdefault("composition", "沿用已保存页面的构图，仅核对现有文字与来源")
                    previous[page_id] = value
        else:
            await require_tool(run, "review_deck")
        value = await content_center.prepare_group(
            root.project_id,
            context,
            run.input["page_ids"],
            shared,
            chat,
            draft_only=run.stage == "content_batch",
            audit_only=run.stage == "content_batch_review",
            previous_pages=previous,
            feedback_issues=feedback,
        )
        return run.stage, value
    if run.stage == "saved_review":
        from app.modules.image_decks.review_tools import build_saved_review_tool

        await require_tool(run, "review_saved_slide")
        version = (
            run.input.get("repair_candidate") or root.input["saved_candidates"][sid]["version"]
        )
        design = (
            root.input.get("saved_design")
            or root.input.get("design_plan")
            or {"visual_system": root.input["bundle"]["style_text"]}
        )
        review = build_saved_review_tool(run, root, chat, version, design)
        return "saved_review", await review.ainvoke({"page_id": sid, "version_id": version["id"]})
    saved = (
        root.input.get("saved_candidates", {}).get(sid) if run.input.get("reuse_saved") else None
    )
    if saved and root.input.get("image_pipeline_version", 1) >= 5:
        content = payloads.get("content") or payloads.get("visual_plan")
        if content and content["visible_text"] != saved["version"]["visible_text"]:
            saved = None
    if saved and run.stage in {"content", "visual_plan", "image"}:
        version = copy.deepcopy(saved["version"])
        if root.input.get("image_pipeline_version", 1) >= 5:
            version.update(
                {
                    k: content[k]
                    for k in ("speaker_notes", "composition", "approval_key", "approval_hash")
                    if k in content
                }
            )
        execution_context.get().state["restored_artifact_id"] = saved["artifact_id"]
        if saved.get("repair_run_id"):
            execution_context.get().state["restored_repair_run_id"] = saved["repair_run_id"]
        await execution_context.get().emit(
            "image_reused", {"message": "已沿用本页保存的图片与文案，正在补齐审核"}
        )
        if run.stage == "image":
            version["source_review"] = await image_workflow.approved_source_review(
                run, root, version
            )
            return "image", version
        return ("content" if run.stage == "content" else "visual_plan"), version
    if run.stage == "plan":
        if image and root.input.get("image_pipeline_version", 1) >= 2:
            # The user has already confirmed the page manifest; dispatch needs no model decision.
            return "deck_plan", {
                "goal": root.input["title"],
                "audience_summary": root.input.get("audience")
                or "按已确认大纲面向既定受众说明主题",
                "terminology": [],
                "targets": root.input["targets"],
                "page_count_mode": root.input.get("page_count_mode", "fixed"),
            }
        data = {
            "title": root.input["title"],
            "audience": root.input.get("audience", ""),
            "pages": root.input["outline_pages"],
            "instruction": root.instruction,
        }
        # Retry only malformed plan output, within the same run and root budget.
        # Provider failures, cancellation and exhausted budgets are not retried here.
        for attempt in range(2):
            try:
                summary = await chat.complete(
                    DeckPlanSummary,
                    system=(
                        "已确认大纲，本阶段仅总结协作计划，不生成、增删或重排页面。"
                        "返回JSON：goal、audience_summary为字符串，terminology为字符串数组。"
                    ),
                    user=json.dumps(data, ensure_ascii=False),
                    purpose="纠正协作计划格式" if attempt else "确认协作计划",
                    max_tokens=2000,
                )
                break
            except BudgetExhausted:
                raise
            except InvalidModelOutputError as error:
                if attempt:
                    raise
                data["format_feedback"] = (
                    f"上次输出未通过校验：{error}。请按当前阶段 JSON Schema 重新输出完整计划摘要。"
                )
        return "deck_plan", {
            **summary.model_dump(),
            "targets": root.input["targets"],
            "page_count_mode": root.input.get("page_count_mode", "fixed"),
        }
    if run.stage == "evidence":
        await require_tool(run, "search_project_sources")
        entries = copy.deepcopy(root.input.get("sources", []))
        if (
            set(root.input["targets"]) <= root.input.get("saved_candidates", {}).keys()
            and not feedback
        ):
            return "evidence", {"entries": entries, "conflicts": [], "gaps": []}
        gaps = []
        if feedback and get_settings().firecrawl_api_key:
            await require_tool(run, "search_web")
            import httpx

            from app.infrastructure.providers.travel import TravelProviders
            from app.modules.travel.schemas import ResearchData

            async with httpx.AsyncClient() as client:
                provider = TravelProviders(client, get_settings(), ResearchData())
                await provider.search(str(feedback)[:300])
                for source in provider.data.sources:
                    data = source.model_dump(mode="json")
                    digest = fingerprint(data)
                    entries.append(
                        {
                            "ref": f"R:{digest[:12]}",
                            "source_id": digest,
                            "source_version": digest,
                            "section_id": digest,
                            "content_hash": digest,
                            **data,
                        }
                    )
        assessment = await chat.complete(
            EvidenceAssessment,
            system=(
                "只根据材料输出JSON conflicts和gaps。判断材料冲突及明确要求尚缺的证据，"
                "不编造新来源；普通主题知识允许明确为概念性说明。"
            ),
            user=json.dumps({"sources": entries, "questions": feedback}, ensure_ascii=False),
            purpose="核对证据",
            max_tokens=2000,
        )
        return "evidence", {
            "entries": entries,
            "conflicts": assessment.conflicts,
            "gaps": gaps + assessment.gaps,
        }
    if run.stage == "sample_bundle":
        await require_tool(run, "plan_sample_slide")
        return "sample_bundle", await image_workflow.sample_bundle(
            chat, root.input, root.instruction
        )
    if run.stage == "sample_review":
        await require_tool(run, "review_visual_slide")
        candidate = root.input["continuation_sample"]
        image = copy.deepcopy(candidate["version"])
        await require_tool(run, "review_deck")
        gap_assessment = None
        if image.get("gaps"):
            gap_assessment = (
                await image_workflow.reassess_sample_gaps(chat, root.input, image)
            ).model_dump()
            image["gaps"] = gap_assessment["blocking_gaps"]
            if image["gaps"]:
                raise ValueError("已有样张仍有待补充的事实依据：" + "；".join(image["gaps"]))
        # Review the saved image itself; never resend the original paid image request.
        design = root.input.get("design_plan") or {
            "visual_system": root.input["bundle"]["style_text"]
        }
        visual = await image_workflow.review_image(
            chat, {**root.input, "sample_key": None}, image, design
        )
        if not visual["acceptable"]:
            raise ValueError(
                "已有样张审核未通过，请修改或重新生成样张：" + "；".join(visual["issues"])
            )
        sources = {s["ref"]: s for s in root.input["sources"] + image.get("source_entries", [])}
        report = await review_candidates(
            chat,
            {candidate["page_id"]: image_workflow.review_candidate(image, visual)},
            list(sources.values()),
        )
        errors = [i["message"] for i in report["issues"] if i["severity"] == "error"]
        if errors:
            raise ValueError("已有样张内容审核未通过，请修改或重新生成样张：" + "；".join(errors))
        if gap_assessment:
            report["issues"].extend(
                {
                    "issue_id": f"sample-gap:{i}",
                    "severity": "warning",
                    "owner": "researcher",
                    "page_id": candidate["page_id"],
                    "message": message,
                    "acceptance": "保持本页只使用已有来源支持的内容",
                }
                for i, message in enumerate(gap_assessment["warnings"])
            )
        return "sample_review", {
            "version_id": image["id"],
            "visual_review": visual,
            "review": report,
            "issues": report["issues"],
            "gap_assessment": gap_assessment,
        }
    if run.stage == "visual_system":
        if "content_baseline" in payloads:
            shared = payloads["content_baseline"]
            return "visual_system", {
                k: shared[k] for k in ("core_message", "visual_system", "speaking_style")
            } | {"slides": []}
        if "sample_bundle" in payloads:
            return "visual_system", payloads["sample_bundle"]["visual_system"]
        if root.input.get("saved_design"):
            return "visual_system", root.input["saved_design"]
        if set(root.input["targets"]) <= root.input.get("saved_candidates", {}).keys():
            return "visual_system", {
                "core_message": root.input["title"],
                "visual_system": root.input["bundle"]["style_text"],
                "speaking_style": "沿用已有页面的讲稿与风格",
                "slides": [],
            }
        await require_tool(run, "plan_deck_design")
        return "visual_system", await image_workflow.design_deck(chat, root.input, root.instruction)
    if run.stage == "content_review":
        await require_tool(run, "review_deck")
        by_producer = {r["producer_run_id"]: r["payload"] for r in refs if r["kind"] == "content"}
        candidates = {
            page_id: {
                **by_producer[producer_id],
                "source_refs": next(
                    p.get("source_refs", []) for p in root.input["pages"] if p["id"] == page_id
                ),
            }
            for page_id, producer_id in root.state["content"].items()
        }
        sources = {s["ref"]: s for s in root.input["sources"]}
        for candidate in candidates.values():
            sources.update({s["ref"]: s for s in candidate.get("source_entries", [])})
        report = await review_candidates(
            chat, candidates, list(sources.values()), assess_legacy_gaps=True, content_only=True
        )
        return "content_review", {**report, "content_run_ids": root.state["content"]}
    if run.stage == "content":
        if "sample_bundle" in payloads:
            return "content", payloads["sample_bundle"]["content"]
        await require_tool(run, "draft_page_content")
        evidence = payloads.get("evidence", {})
        feedback = {
            "issues": feedback,
            "evidence_gaps": evidence.get("gaps", []),
            "evidence_conflicts": evidence.get("conflicts", []),
            "brief": payloads.get("deck_plan"),
            "previous": payloads.get("content"),
            "specialist_artifacts": {
                k: payloads[k] for k in ("flowchart", "visual_assets") if k in payloads
            },
        }
        # Repair nodes inherit the evidence already bound to the previous content artifact.
        entries = evidence.get("entries") or payloads.get("content", {}).get("source_entries", [])
        supplemental = [entry for entry in entries if entry["ref"].startswith("R:")]
        if image:
            page = next(p for p in root.input["pages"] if p["id"] == sid)
            snapshot = {**root.input, "sources": root.input["sources"] + supplemental}
            result = await image_workflow.content_page(chat, snapshot, page, feedback)
        else:
            payload = with_evidence(root.input["payloads"][sid], supplemental)
            result = await draft_content(chat, payload, feedback)
        return "content", {**result, "source_entries": supplemental}
    if run.stage == "design":
        await require_tool(run, "draft_page_design")
        return "design", await draft_design(
            chat,
            root.input["payloads"][sid],
            payloads["content"],
            sid,
            {"id": root.input["theme_id"], "overrides": root.input["theme_overrides"]},
            {
                "issues": feedback,
                "specialist_artifacts": {
                    k: payloads[k] for k in ("flowchart", "visual_assets") if k in payloads
                },
            },
        )
    if run.stage == "assets":
        await require_tool(run, "generate_slide_image")
        from app.modules.agents.assets import resolve_assets

        return "design", await resolve_assets(run, root, payloads["design"], worker)
    if run.stage == "visual_plan":
        if "sample_bundle" in payloads:
            return "visual_plan", payloads["sample_bundle"]["visual_plan"]
        await require_tool(run, "plan_visual_slide")
        page = next(p for p in root.input["pages"] if p["id"] == sid)
        return "visual_plan", await image_workflow.plan_page(
            chat,
            root.input,
            page,
            payloads["visual_system"],
            payloads["content"],
            root.instruction
            + json.dumps(
                {
                    "feedback": feedback,
                    "specialist_artifacts": {
                        k: payloads[k] for k in ("flowchart", "visual_assets") if k in payloads
                    },
                },
                ensure_ascii=False,
            ),
        )
    if run.stage == "image":
        await require_tool(run, "generate_slide_image")
        return "image", await image_workflow.generate_image(
            run,
            root,
            payloads["visual_plan"],
            worker,
            feedback,
            previous_image=payloads.get("image"),
        )
    if run.stage == "review_image":
        if root.input.get("image_action") == "review":
            from app.modules.image_decks.review_tools import build_saved_review_tool

            await require_tool(run, "review_saved_slide")
            review = build_saved_review_tool(
                run, root, chat, payloads["image"], payloads["visual_system"]
            )
            return "visual_review", await review.ainvoke(
                {
                    "page_id": sid,
                    "version_id": payloads["image"]["id"],
                }
            )
        await require_tool(run, "review_visual_slide")
        return "visual_review", await image_workflow.review_image(
            chat, root.input, payloads["image"], payloads["visual_system"]
        )
    if run.stage == "review":
        await require_tool(run, "review_deck")
        if image:
            async with async_session_factory() as session:
                candidates = {}
                for page_id, image_id in root.state["image"].items():
                    image_run = await session.get(AgentRun, uuid.UUID(image_id))
                    review_run = await session.get(
                        AgentRun, uuid.UUID(root.state["reviews"][page_id])
                    )
                    candidates[page_id] = image_workflow.review_candidate(
                        image_run.result, review_run.result
                    )
        else:
            by_producer = {ref["producer_run_id"]: ref["payload"] for ref in refs}
            candidates = {sid: by_producer[rid] for sid, rid in root.state["design"].items()}
        sources = {s["ref"]: s for s in root.input["sources"]}
        for candidate in candidates.values():
            sources.update({s["ref"]: s for s in candidate.get("source_entries", [])})
        prechecked = image and root.input.get("image_pipeline_version", 1) >= 4
        if prechecked and root.input.get("image_pipeline_version", 1) < 5:
            # Source verification already gated every image. Finalization only aggregates visual QA.
            async with async_session_factory() as session:
                preflight = await session.get(AgentRun, uuid.UUID(root.state["preflight_task"]))
            if preflight.status != "completed" or any(
                i["severity"] == "error" for i in preflight.result["issues"]
            ):
                raise ValueError("来源校验尚未通过，不能发布图片")
        result = await review_candidates(
            chat,
            candidates,
            list(sources.values()),
            assess_legacy_gaps=image,
            model_review=not prechecked,
        )
        if prechecked and root.input.get("image_pipeline_version", 1) >= 5:
            async with async_session_factory() as session:
                approvals = [
                    await session.get(AgentRun, uuid.UUID(value))
                    for value in set(root.state["preflight_tasks"].values())
                ]
            from app.modules.agents.fixed_image import page_passed

            if any(
                row.status != "completed"
                or not all(
                    page_passed(row.result, sid)
                    for sid in root.state["targets"]
                    if root.state["preflight_tasks"][sid] == str(row.id)
                )
                for row in approvals
            ):
                raise ValueError("分片来源审核尚未通过，不能发布图片")
            result["issues"].extend(
                i
                for row in approvals
                for i in row.result["issues"]
                if root.state["preflight_tasks"].get(i["page_id"]) == str(row.id)
            )
        elif prechecked:
            seen = {fingerprint(i) for i in result["issues"]}
            result["issues"].extend(
                i for i in preflight.result["issues"] if fingerprint(i) not in seen
            )
        if not image:
            from app.modules.decks.models import Slide
            from app.modules.decks.quality import build_quality_report
            from app.modules.decks.service import load_slides

            async with async_session_factory() as session:
                project = await session.get(Project, root.project_id)
                rows = await load_slides(session, root.project_id)
                shadows = []
                for row in rows:
                    value = candidates.get(str(row.id))
                    if value:
                        content = value["slide"]
                        shadows.append(
                            Slide(
                                id=row.id,
                                project_id=row.project_id,
                                outline_page_id=row.outline_page_id,
                                position=row.position,
                                title=row.title,
                                status="ready",
                                revision=row.revision,
                                **{
                                    k: content.get(k)
                                    for k in [
                                        "blocks",
                                        "layout_tree",
                                        "layout_mode",
                                        "layout_id",
                                        "speaker_notes",
                                    ]
                                },
                                issues=value["issues"],
                            )
                        )
                    else:
                        shadows.append(row)
                quality = build_quality_report(project, shadows)
            for index, issue in enumerate(quality.issues):
                if issue.slide_id in candidates or not issue.slide_id:
                    result["issues"].append(
                        {
                            "issue_id": f"delivery:{index}",
                            "severity": issue.severity,
                            "owner": "design",
                            "page_id": issue.slide_id or next(iter(candidates)),
                            "block_id": issue.slot_id,
                            "message": issue.message,
                            "evidence": issue.code or "export_check",
                            "acceptance": "通过原有交付校验",
                        }
                    )
        return "review", result
    raise ValueError("执行器不支持此阶段")


async def projection(session, project, root, run, kind, result):
    """One-way compatibility projection, in the fenced artifact transaction."""
    if root.input.get("preparation_only"):
        if (
            kind == "content_batch_review"
            and result.get("acceptable")
            and project.outline
            and project.outline.content_preparation.get("context_hash")
            == root.input["preparation_hash"]
        ):
            preparation = copy.deepcopy(project.outline.content_preparation)
            preparation.setdefault("pages", {}).update(result["pages"])
            preparation["prepared_pages"] = len(preparation["pages"])
            project.outline.content_preparation = preparation
        return
    if (
        kind == "react_decision"
        or root.input.get("workflow_phase")
        or not is_image_method(root.skill_name)
    ):
        return
    from app.modules.image_decks.service import signature

    state = copy.deepcopy(project.image_deck)
    if signature(project) != root.input["signature"] or state.get("active_run_id") != str(root.id):
        raise ValueError("图片项目输入或运行归属已变化")
    sid = run.input.get("page_id")
    page = next((p for p in state["pages"] if p["id"] == sid), None)
    if kind == "saved_review":
        original = root.input["saved_candidates"][sid]["version"]
        candidate = run.input.get("repair_candidate")
        if page.get("url") != original["url"]:
            raise ValueError("当前图片版本已变化，不能写入过期审核结果")
        version = candidate or next(v for v in page["versions"] if v["id"] == result["version_id"])
        if candidate and result["acceptable"]:
            page["versions"].append(copy.deepcopy(candidate))
            version = page["versions"][-1]
            page.update(selected_version=version["id"], url=version["url"])
            if state.get("approved_sample_version") == original["id"]:
                state["approved_sample_version"] = version["id"]
        version["review"] = result["visual_review"]
        version["source_review"] = result["source_review"]
        page.update(
            source_review=result["source_review"],
            review_attempt={
                "status": "passed" if result["acceptable"] else "rejected",
                "run_id": str(root.id),
                "version_id": result["version_id"],
            },
            status="ready" if result["acceptable"] else "failed",
            stage="ready" if result["acceptable"] else "failed",
            error=None if result["acceptable"] else "本页有待处理的审核意见",
            completed_run_id=str(root.id),
        )
    elif kind in {"content_review", "content_batch_review"}:
        errors = [i for i in result["issues"] if i["severity"] == "error"]
        for target in state["pages"]:
            if target["id"] in root.input["targets"] and (
                kind != "content_batch_review" or target["id"] in run.input["page_ids"]
            ):
                target["source_review"] = {
                    "acceptable": not any(i["page_id"] == target["id"] for i in errors),
                    "run_id": str(run.id),
                    "issues": [i for i in result["issues"] if i["page_id"] == target["id"]],
                }
                if root.input.get("image_action") == "review":
                    page_errors = [i for i in errors if i["page_id"] == target["id"]]
                    target["source_review"]["acceptable"] = not page_errors
                    version = next(
                        (
                            v
                            for v in target.get("versions", [])
                            if v.get("url") == target.get("url")
                        ),
                        None,
                    )
                    if version:
                        version["source_review"] = copy.deepcopy(target["source_review"])
                    if page_errors:
                        target.update(
                            status="failed",
                            stage="failed",
                            error="来源复核未通过：" + "；".join(i["message"] for i in page_errors),
                        )
    elif kind == "visual_system":
        state["design_plan"] = result
        state["design_sample_version"] = root.input.get("sample_version")
        state["design_instruction"] = root.instruction
        state["design_pipeline_version"] = root.input.get("image_pipeline_version", 1)
        state["design_contract"] = root.input["role_specs"]["design"]["content_hash"]
    elif kind == "sample_review":
        version = next(v for v in page["versions"] if v["id"] == result["version_id"])
        version["review"] = result["visual_review"]
        if result.get("gap_assessment"):
            version["original_gaps"] = version.get("original_gaps", version.get("gaps", []))
            version["gap_assessment"] = result["gap_assessment"]
            version["gaps"] = result["gap_assessment"]["blocking_gaps"]
        page.update(
            selected_version=version["id"],
            url=version["url"],
            status="ready",
            stage="ready",
            visible_text=version["visible_text"],
            speaker_notes=version["speaker_notes"],
            prompt=version["prompt"],
            completed_run_id=str(root.id),
            error=None,
        )
        state.update(sample_approved=True, approved_sample_version=version["id"])
    elif kind == "visual_plan":
        if result.get("direction") and state.get("design_plan"):
            design = state["design_plan"]
            design["slides"] = [s for s in design.get("slides", []) if s["page_id"] != sid] + [
                result["direction"]
            ]
        page.update(
            prompt=result["prompt"],
            visible_text=result["visible_text"],
            speaker_notes=result["speaker_notes"],
            stage="image",
        )
    elif kind == "image" and run.stage == "auto_text_repair":
        pass
    elif kind == "image":
        existing = next((v for v in page.get("versions", []) if v["id"] == result["id"]), None)
        if existing:
            if existing["url"] != result["url"] or existing["sha256"] != result["sha256"]:
                raise ValueError("已有图片版本内容已变化，不能覆盖")
            existing["source_review"] = result.get("source_review")
            if root.input.get("image_pipeline_version", 1) >= 5:
                existing["speaker_notes"] = result["speaker_notes"]
        else:
            page["versions"] = [*page.get("versions", []), result]
        page.update(url=result["url"], stage="reviewing", status="generating")
    elif kind == "text_repair":
        # Candidates stay private until an independent reviewer accepts their pixels.
        pass
    elif kind == "visual_review":
        if run.input.get("repair_candidate"):
            original = run.input["repair_original"]
            if page.get("url") != original["url"]:
                raise ValueError("当前图片版本已变化，不能写入过期修复结果")
            if result["acceptable"]:
                page["versions"].append(copy.deepcopy(run.input["repair_candidate"]))
            else:
                page.update(status="pending", stage="repairing", error="；".join(result["issues"]))
                state["revision"] = state.get("revision", 0) + 1
                project.image_deck = state
                return
        version = next(v for v in page["versions"] if v["id"] == result["version_id"])
        version["review"] = result
        if result["acceptable"]:
            relation_pending = (version.get("source_review") or {}).get("relation_pending", False)
            page.update(
                selected_version=version["id"],
                url=version["url"],
                status="awaiting_review" if relation_pending else "ready",
                stage="awaiting_review" if relation_pending else "ready",
                completed_run_id=str(root.id),
                error=None,
            )
        else:
            review_only = root.input.get("image_action") == "review"
            page.update(
                status="failed" if review_only else "pending",
                stage="failed" if review_only else "repairing",
                error="；".join(result["issues"]) or "图片审核未通过，请查看审核意见",
            )
    state["revision"] = state.get("revision", 0) + 1
    project.image_deck = state


async def finish_child(run, context, refs, kind=None, result=None, error=None, status="completed"):
    async with async_session_factory() as session:
        project = await session.get(Project, run.project_id, with_for_update=True)
        root = await session.get(AgentRun, run.root_run_id, with_for_update=True)
        row = await fenced(session, run.id, run.lease_owner, run.fencing_token)
        if root.cancel_requested or root.status in TERMINAL:
            raise RunCancelled()
        uncertain = await session.scalar(
            select(AgentCall).where(
                AgentCall.run_id == row.id,
                AgentCall.kind == "image",
                AgentCall.status == "reserved",
            )
        )
        if uncertain:
            uncertain.status = "external_outcome_unknown"
            from app.modules.agents.budgets import refresh_image_accounting

            await refresh_image_accounting(session, root)
            status = "waiting_user"
            error = "生图请求结果不确定，重发可能再次计费"
            result = None
            if not root.input.get("delivery_capacity"):
                state = copy.deepcopy(root.state)
                state.setdefault("paused_at", datetime.now(UTC).isoformat())
                root.state = state
        if status != "completed" and not error:
            error = context.state.get("failure", {}).get("message") or "当前阶段未完成"
        if result is not None:
            artifact = await publish(session, row, kind, result, refs)
            await projection(session, project, root, row, kind, result)
            row.result = result
            if (
                root.input.get("execution_policy") == "fixed-image-v1"
                and row.stage == "content_batch_review"
            ):
                from app.modules.agents.repair_memory import learn

                await learn(session, row, root, result)
            event = {"artifact_id": str(artifact.id), "content_hash": artifact.data["content_hash"]}
        else:
            event = {}
        row.status, row.error, row.finish_reason = status, error, status
        row.lease_owner, row.lease_until = None, None
        row.state = copy.deepcopy(context.state)
        row.state["elapsed_seconds"] = context.elapsed
        if error:
            failure = context.state.get("failure", {"code": "stage_failed", "message": error})
            root.state = {
                **root.state,
                "failure": {**failure, "stage": row.stage, "child_run_id": str(row.id)},
            }
        data = {
            **event,
            "child_run_id": str(row.id),
            "agent_role": row.agent_role,
            "stage": row.stage,
            "page_id": row.input.get("page_id"),
            "status": status,
            "message": error or "阶段产物已保存",
            "failure": copy.deepcopy(row.state.get("failure", {})),
            "elapsed_ms": round(context.elapsed * 1000, 2),
            "delivery_id": root.input.get("delivery_id"),
            "input_hash": row.input_hash,
            "artifact_refs": [r["id"] for r in refs],
        }
        await add_event(session, row, status, data)
        await add_event(session, root, "child_completed", data)
        await session.commit()


async def execute_multi_agent_run(worker, run_id):
    run = await claim(uuid.UUID(run_id))
    if run is None:
        return
    if run.executor_version not in {VERSION, REACT_VERSION}:
        return
    root = run
    if run.root_run_id:
        async with async_session_factory() as session:
            root = await session.get(AgentRun, run.root_run_id)
            refs = await inputs_for(session, run)
    else:
        refs = []
    spec = AgentSpec.model_validate(run.agent_spec)
    context = ExecutionContext(
        skill=Skill.model_validate(run.skill),
        role_spec=spec,
        durable_run=run if run.root_run_id else None,
        state=copy.deepcopy(run.state),
        max_model_calls=max(50, root.state.get("limits", {}).get("model_calls", 0)),
        max_tool_calls=max(400, root.state.get("limits", {}).get("tool_calls", 0)),
        max_tokens=max(512000, root.state.get("limits", {}).get("tokens", 0)),
        timeout_seconds=run.state.get("elapsed_seconds", 0)
        + max(1, int((run.deadline - datetime.now(UTC)).total_seconds())),
    )
    context.state["task_instruction"] = run.instruction
    context.state["execution_policy"] = root.input.get("execution_policy")
    context.state["text_model_config"] = root.input.get("text_model_config", {})
    context.state["react_executor"] = run.executor_version == REACT_VERSION
    parent = asyncio.current_task()

    async def record(kind, data, current):
        async with async_session_factory() as session:
            parent_row = await session.get(AgentRun, root.id, with_for_update=True)
            row = await fenced(session, run.id, run.lease_owner, run.fencing_token)
            if parent_row.cancel_requested or parent_row.status in TERMINAL:
                raise RunCancelled()
            row.state = copy.deepcopy(current)
            row.state["elapsed_seconds"] = context.elapsed
            safe = {
                "message": data.get("message", "正在执行角色任务"),
                "child_run_id": str(run.id),
                "agent_role": run.agent_role,
                "stage": run.stage,
                "page_id": run.input.get("page_id"),
            }
            safe.update(
                {
                    k: data[k]
                    for k in (
                        "tool",
                        "ok",
                        "code",
                        "usage",
                        "call_id",
                        "round",
                        "retryable",
                        "used",
                        "requested",
                        "limit",
                        "skill",
                        "version",
                        "content_hash",
                        "memory_lookup_ms",
                        "hit_kind",
                        "avoided_model_calls",
                        "delivery_id",
                        "started_at",
                        "queue_ms",
                        "stage_timeout_seconds",
                    )
                    if k in data
                }
            )
            if data.get("tool") == "review_saved_slide":
                safe.update(tool="review_saved_slide", version_id=data.get("version_id"))
                if kind == "tool_completed":
                    safe["acceptable"] = data.get("result", {}).get("acceptable")
            await add_event(session, row, kind, safe)
            if row.id != parent_row.id:
                parent_row.state = {**parent_row.state, "progress": safe["message"]}
                await add_event(session, parent_row, "child_progress", safe)
            await session.commit()

    context.record = record
    token = execution_context.set(context)

    async def heartbeat():
        while True:
            await asyncio.sleep(10)
            try:
                await renew(run.id, run.lease_owner, run.fencing_token)
            except Exception:
                parent.cancel("lease_lost")
                return

    monitor = asyncio.create_task(heartbeat())
    from app.modules.agents.delivery_policy import call_timeout

    stage_timeout = call_timeout(run, root)
    if stage_timeout is not None:
        context.timeout_seconds = context.elapsed + stage_timeout
    try:
        if stage_timeout is not None and stage_timeout <= 0:
            raise BudgetExhausted("剩余时间不足以完成当前阶段及后续交付", code="time_limit")
        await context.emit(
            "stage_started",
            {
                "message": "开始执行当前阶段",
                "delivery_id": root.input.get("delivery_id"),
                "started_at": datetime.now(UTC).isoformat(),
                "queue_ms": max(0, (datetime.now(UTC) - run.created_at).total_seconds() * 1000),
                "stage_timeout_seconds": stage_timeout,
            },
        )
        async with asyncio.timeout(max(1, context.timeout_seconds - context.elapsed)):
            if not run.root_run_id:
                from app.modules.knowledge.context import prepare_agent_run

                await prepare_agent_run(run, worker)
                if run.input.get("knowledge_context_id"):
                    context.state.update(
                        knowledge_context_id=run.input["knowledge_context_id"],
                        knowledge_user_id=run.input["knowledge_user_id"],
                        knowledge_tools_enabled=run.input.get("knowledge_tools_enabled", True),
                    )
                await context.emit(
                    "running", {"skill": run.skill_name, "message": "协调 Agent 开始分派任务"}
                )
                await initialize(run)
            else:
                if root.input.get("knowledge_context_id"):
                    context.state.update(
                        knowledge_context_id=root.input["knowledge_context_id"],
                        knowledge_user_id=root.input["knowledge_user_id"],
                        knowledge_tools_enabled=root.input.get("knowledge_tools_enabled", True),
                    )
                kind, result = await perform(run, root, refs, worker)
                await finish_child(run, context, refs, kind, result)
    except CapacityDeferred as error:
        if isinstance(error, TokenSettlementDeferred):
            await context.emit(
                "budget_waiting", {"message": "等待在途模型调用结算 Token 预留，已有任务继续执行"}
            )
        async with async_session_factory() as session:
            await session.get(AgentRun, root.id, with_for_update=True)
            row = await fenced(session, run.id, run.lease_owner, run.fencing_token)
            row.status = "pending"
            row.state = {
                **row.state,
                "not_before": (datetime.now(UTC) + timedelta(seconds=3)).isoformat(),
            }
            row.lease_owner, row.lease_until = None, None
            await session.commit()
    except RunCancelled:
        pass
    except asyncio.CancelledError:
        # A crashed/retired worker cannot commit. Lease recovery decides whether reissuing is safe.
        raise
    except Exception as error:
        from app.infrastructure.llm.errors import (
            MODEL_ERROR_LABELS,
            EvidenceValidationError,
            ReviewScopeError,
            VisibleTextLimitError,
            safe_error_details,
        )

        details = safe_error_details(error)
        if isinstance(error, BudgetExhausted):
            context.state["failure"] = error.details
        elif isinstance(error, VisibleTextLimitError):
            context.state["failure"] = {
                "code": "visible_text_limit",
                "message": str(error),
                "page_ids": [item["page_id"] for item in error.issues],
                "issues": error.issues,
            }
        elif isinstance(error, ReviewScopeError):
            context.state["failure"] = {
                "code": "invalid_output",
                "reason": "review_page_scope",
                "message": "审核页面范围校验未通过，已保留失败候选",
                "allowed_page_ids": error.allowed_page_ids,
                "invalid_page_ids": error.invalid_page_ids,
            }
        elif isinstance(error, EvidenceValidationError):
            context.state["failure"] = {
                "code": "evidence_invalid",
                "message": "原文引用校验未通过",
                "issues": error.issues,
            }
        elif isinstance(error, ModelOutputTruncatedError):
            context.state["failure"] = {
                "code": "invalid_output",
                "reason": "max_output_tokens",
                "output_limit": error.output_limit,
                "message": "模型输出达到本次响应上限，未返回完整结果",
            }
        elif isinstance(error, TimeoutError):
            context.state["failure"] = {
                "code": "time_limit",
                "message": "当前阶段执行超时，已停止任务",
                "used": round(context.elapsed, 2),
                "limit": stage_timeout,
            }
        else:
            context.state.setdefault(
                "failure",
                {
                    "code": details["error_code"],
                    "message": MODEL_ERROR_LABELS.get(details["error_code"], "阶段执行失败"),
                },
            )
        logger.warning(
            "multi-agent stage failed run=%s stage=%s details=%s", run.id, run.stage, details
        )
        message = (
            str(error).strip()[:500] or context.state["failure"]["message"]
            if isinstance(error, (ValueError, BudgetExhausted, TimeoutError))
            else MODEL_ERROR_LABELS.get(details["error_code"], "阶段执行失败，可重试失败任务")
        )
        status = (
            "budget_exhausted"
            if isinstance(error, BudgetExhausted) and error.details.get("code") != "time_limit"
            else "failed"
        )
        if run.root_run_id:
            with suppress(RunCancelled):
                await finish_child(run, context, refs, error=message, status=status)
        else:
            async with async_session_factory() as session:
                project = await session.get(Project, run.project_id, with_for_update=True)
                row = await fenced(session, run.id, run.lease_owner, run.fencing_token)
                await cancel_tree(session, row)
                row.cancel_requested = False
                await finish_root(session, project, row, status, message)
                await session.commit()
    finally:
        monitor.cancel()
        with suppress(asyncio.CancelledError):
            await monitor
        execution_context.reset(token)
    await advance(root.id)
    await publish_domain_progress(root.id)
    await outbox.flush(worker.get("redis"))


async def reconcile_multi_agent_runs(worker):
    async with async_session_factory() as session:
        roots = (
            await session.scalars(
                select(AgentRun)
                .where(
                    AgentRun.execution_mode == "multi",
                    AgentRun.parent_run_id.is_(None),
                    AgentRun.status.not_in(TERMINAL),
                )
                .limit(100)
            )
        ).all()
    for root in roots:
        if root.state.get("graph_initialized"):
            await advance(root.id)
        elif root.status == "queued" or (
            root.status == "running" and root.lease_until and root.lease_until <= datetime.now(UTC)
        ):
            async with async_session_factory() as session:
                row = await session.get(AgentRun, root.id, with_for_update=True)
                if row.status == "running" and row.lease_until > datetime.now(UTC):
                    continue
                row.status = "queued"
                await outbox.enqueue(session, row)
                await session.commit()
    await outbox.flush(worker.get("redis"))


async def publish_domain_progress(root_id):
    async with async_session_factory() as session:
        root = await session.get(AgentRun, root_id)
    if root and root.skill_name == "slide-writing":
        from app.modules.decks.tasks import _publish

        kind = (
            "completed"
            if root.status == "completed"
            else "failed"
            if root.status in TERMINAL
            else "slide_started"
        )
        await _publish(
            root.project_id, kind, root.state.get("progress", "各角色正在协作"), None, None
        )
