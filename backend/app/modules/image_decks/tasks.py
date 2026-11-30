"""Per-slide planning and image jobs, checkpointed in the project's database state."""

import asyncio
import copy
import hashlib
import uuid

import httpx
from sqlalchemy import select

from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.infrastructure.llm.client import StructuredChatClient
from app.infrastructure.llm.skill import skill_api_key
from app.infrastructure.storage import get_storage
from app.infrastructure.storage.media import load_image, media_key_from_url, media_url, store_image
from app.modules.agents.models import AgentArtifact, AgentRun
from app.modules.agents.native import review_candidates
from app.modules.agents.runtime import BudgetExhausted, RunCancelled, execution_context
from app.modules.image_decks.citations import visible_copy, without_internal_refs
from app.modules.image_decks.planner import (
    align_sample_style,
    image_prompt,
    plan_deck_design,
    plan_visual_slide,
    review_visual_slide,
)
from app.modules.image_decks.provider import SlideImageProvider, validate_image
from app.modules.image_decks.resources import planning_resources
from app.modules.image_decks.schemas import DeckDesignPlan
from app.modules.image_decks.service import signature
from app.modules.projects.models import Project


async def _update(run, page_id, *, publish_delivery=False, **changes):
    async with async_session_factory() as session:
        project = await session.get(Project, run.project_id, with_for_update=True)
        row = await session.get(AgentRun, run.id)
        if (
            not project
            or not row
            or row.cancel_requested
            or row.status not in {"queued", "running"}
        ):
            raise RunCancelled()
        state = copy.deepcopy(project.image_deck)
        if (
            state.get("signature") != run.input["signature"]
            or signature(project) != run.input["signature"]
            or state.get("active_run_id") != str(run.id)
        ):
            raise ValueError("大纲或风格已变化，请重新发起任务")
        page = next((p for p in state["pages"] if p["id"] == page_id), None)
        if page_id is None:
            state.update(changes)
            if publish_delivery:
                from app.modules.image_decks.delivery import ensure_delivery

                await ensure_delivery(session, project, state)
        else:
            page.update(changes)
            if run.input.get("image_pipeline_version", 1) >= 5:
                from app.modules.agents.contracts import fingerprint

                for version in changes.get("versions", []):
                    if version["url"] != changes.get("url"):
                        continue
                    artifact_key = f"image:{page_id}:{version['id']}"
                    exists = await session.scalar(
                        select(AgentArtifact.id).where(
                            AgentArtifact.run_id == run.id,
                            AgentArtifact.artifact_key == artifact_key,
                        )
                    )
                    if not exists:
                        session.add(
                            AgentArtifact(
                                run_id=run.id,
                                artifact_key=artifact_key,
                                kind="image",
                                data={
                                    "schema_version": 1,
                                    "page_id": page_id,
                                    "sample_version": row.state.get("image_design_sample_version"),
                                    "input_hash": fingerprint(run.input),
                                    "content_hash": fingerprint(version),
                                    "payload": copy.deepcopy(version),
                                },
                            )
                        )
        state["revision"] += 1
        project.image_deck = state
        await session.commit()
        return copy.deepcopy(page)


async def execute_image_deck(run, worker, model):
    if run.input.get("image_action") == "edit":
        from app.modules.image_decks.edit_jobs import execute_image_edit

        return await execute_image_edit(run, model)
    if run.input.get("image_action") == "repair":
        from app.modules.image_decks.repair_jobs import execute_batch_repair

        return await execute_batch_repair(run)
    context = execution_context.get()
    snapshot = run.input
    optimized = snapshot.get("image_pipeline_version", 1) >= 5
    approved_pages = {}
    async with async_session_factory() as session:
        project = await session.get(Project, run.project_id)
        if signature(project) != snapshot["signature"]:
            raise ValueError("项目输入已变化，请重新生成")
        pages = copy.deepcopy(project.image_deck["pages"])
        user_id = project.user_id
        sample = next((p for p in pages if p["id"] == project.image_deck.get("sample_id")), None)
        sample_approved = project.image_deck.get("sample_approved", False)
    semaphore = asyncio.Semaphore(max(1, min(8, get_settings().skill_image_concurrency)))
    chat = StructuredChatClient(
        model=model,
        api_key=skill_api_key(snapshot.get("text_model_config")),
        credential_name="SKILL_LLM_API_KEY",
    )
    plans = {str(p["id"]): p for p in snapshot["pages"]}
    style = snapshot["bundle"]["style_text"]
    references = []
    if sample_approved and sample:
        key = media_key_from_url(sample.get("url", ""))
        if key:
            references.append(load_image(key))
    design_data = context.state.get("image_design") or snapshot.get("design_plan")
    sample_version = sample.get("selected_version") if sample_approved and sample else None
    design_sample_version = context.state.get(
        "image_design_sample_version", snapshot.get("design_sample_version")
    )
    if optimized:
        from app.modules.image_decks import content_center

        shared = await content_center.baseline(run.project_id, snapshot["content_context"], chat)
        design = DeckDesignPlan(
            **{k: shared[k] for k in ("core_message", "visual_system", "speaking_style")}
        )
    elif design_data:
        design = DeckDesignPlan.model_validate(design_data)
        if sample_version != design_sample_version and references:
            design = await align_sample_style(chat, design, references[0])
    else:
        design = await plan_deck_design(
            chat,
            {
                "title": snapshot["title"],
                "pages": snapshot["pages"],
                "sources": snapshot["sources"],
                "style": style,
                "design_resources": planning_resources(snapshot["bundle"]),
                "user_instruction": run.instruction,
            },
            images=references or None,
        )
    context.state["image_design"] = design.model_dump()
    context.state["image_design_sample_version"] = sample_version
    await _update(run, None, design_plan=design.model_dump(), design_sample_version=sample_version)
    await context.emit("artifact_ready", {"message": "视觉方案已就绪，正在逐页生成"})
    directions = {item.page_id: item.model_dump() for item in design.slides}
    planning_semaphore = asyncio.Semaphore(max(1, min(8, get_settings().skill_llm_concurrency)))

    async def prepare_page(page):
        if page["id"] not in snapshot["targets"] or page.get("job_run_id") == str(run.id):
            return
        async with planning_semaphore:
            await _update(run, page["id"], stage="planning")
            source = plans[page["id"]]
            if optimized:
                from app.modules.agents.image_workflow import plan_page

                approved = approved_pages[page["id"]]
                value = await plan_page(
                    chat, snapshot, source, design.model_dump(), approved, run.instruction
                )
                await _update(
                    run,
                    page["id"],
                    prompt=value["prompt"],
                    speaker_notes=approved["speaker_notes"],
                    visible_text=approved["visible_text"],
                    job_run_id=str(run.id),
                    status="pending",
                )
                return
            plan = await plan_visual_slide(
                chat,
                {
                    "deck_title": snapshot["title"],
                    "style": style,
                    "design_rules": planning_resources(snapshot["bundle"]),
                    "visual_system": design.visual_system,
                    "core_message": design.core_message,
                    "speaking_style": design.speaking_style,
                    "direction": directions[page["id"]],
                    "text_budget": 120 if page["position"] == 1 else 360,
                    "page": source,
                    "deck_outline": [
                        {"title": p["title"], "objective": p.get("objective")}
                        for p in snapshot["pages"]
                    ],
                    "sources": [
                        s for s in snapshot["sources"] if s["ref"] in source.get("source_refs", [])
                    ],
                    "user_instruction": run.instruction,
                },
            )
            plan = plan.model_copy(
                update={
                    "visible_text": visible_copy(plan.visible_text),
                    "speaker_notes": without_internal_refs(plan.speaker_notes),
                }
            )
            prompt = image_prompt(
                style,
                design,
                plan,
                style_reference=bool(
                    references and snapshot["model_config"].get("references_enabled")
                ),
            )
            key = (
                f"image-decks/{user_id}/{run.project_id}/{run.id}/prompts/{page['position']:02d}.md"
            )
            get_storage().save(key, prompt.encode())
            await _update(
                run,
                page["id"],
                prompt=prompt,
                prompt_key=key,
                speaker_notes=plan.speaker_notes,
                visible_text=plan.visible_text,
                job_run_id=str(run.id),
                status="pending",
            )
            await context.emit(
                "artifact_ready", {"message": f"第 {page['position']} 页提示词已保存"}
            )

    # Historical single-agent entry points use the same order: source approval before images.
    if not optimized:
        await _run_jobs([prepare_page(page) for page in pages])
    candidates = {}
    for page in pages:
        if (
            not optimized
            and page["id"] in snapshot["targets"]
            and page.get("completed_run_id") != str(run.id)
        ):
            current = await _current_page(run, page["id"])
            candidates[page["id"]] = {
                "visible_text": current["visible_text"],
                "speaker_notes": current["speaker_notes"],
                "source_refs": plans[page["id"]].get("source_refs", []),
            }
    approval = (
        {"issues": []}
        if optimized
        else await review_candidates(chat, candidates, snapshot["sources"], content_only=True)
    )
    if any(i["severity"] == "error" for i in approval["issues"]):
        raise ValueError(
            "生图前来源校验未通过，未发送生图请求："
            + "；".join(i["message"] for i in approval["issues"] if i["severity"] == "error")
        )
    await _update(run, None, source_review=approval)
    async with httpx.AsyncClient() as client:
        provider = worker.get("skill_image_provider") or SlideImageProvider(
            snapshot["model_config"], client
        )

        async def run_page(page):
            if page["id"] not in snapshot["targets"]:
                return
            try:
                current = await _current_page(run, page["id"])
                if current.get("completed_run_id") == str(run.id):
                    return
                # Each page advances as soon as its own prompt is checkpointed.
                await prepare_page(current)
                current = await _current_page(run, page["id"])
                current["visible_text"] = visible_copy(current["visible_text"])
                current["speaker_notes"] = without_internal_refs(current["speaker_notes"])
                await _update(
                    run,
                    page["id"],
                    visible_text=current["visible_text"],
                    speaker_notes=current["speaker_notes"],
                )
                if optimized and any(
                    current[k] != approved_pages[page["id"]][k]
                    for k in ("visible_text", "speaker_notes")
                ):
                    raise ValueError("待生成内容与已审核版本不一致")
                prompt = current["prompt"]
                versions = current.get("versions", [])
                saved = snapshot.get("saved_candidates", {}).get(page["id"]) if optimized else None
                if saved and saved["version"]["visible_text"] != current["visible_text"]:
                    saved = None
                for attempt in range(2):
                    if saved and not attempt:
                        version = copy.deepcopy(saved["version"])
                        data = load_image(media_key_from_url(version["url"]))
                        if hashlib.sha256(data).hexdigest() != version["sha256"]:
                            raise ValueError("保存的图片与审核文件不一致")
                        prompt = version["prompt"]
                    else:
                        async with semaphore:
                            context.check_budget()
                            if context.usage["tool_calls"] >= context.max_tool_calls:
                                raise BudgetExhausted("任务达到图片调用次数上限")
                            context.usage["tool_calls"] += 1
                            await _update(
                                run, page["id"], status="generating", stage="image", error=None
                            )
                            await context.emit(
                                "tool_started",
                                {
                                    "tool": "generate_slide_image",
                                    "page_id": page["id"],
                                    "message": (
                                        f"正在{'修正' if attempt else '生成'}"
                                        f"第 {page['position']} 页"
                                    ),
                                },
                            )
                            image_refs = (
                                references
                                if snapshot["model_config"].get("references_enabled")
                                else []
                            )
                            prompt = without_internal_refs(prompt)
                            data = await provider.generate(prompt, image_refs or None)
                        version = {"id": uuid.uuid4().hex}
                    width, height = validate_image(data)
                    url = version.get("url") or media_url(
                        await asyncio.to_thread(
                            store_image,
                            user_id=user_id,
                            project_id=run.project_id,
                            data=data,
                            extension=".png",
                        )
                    )
                    version = {
                        "id": version["id"],
                        "url": url,
                        "prompt": prompt,
                        "speaker_notes": current["speaker_notes"],
                        "model": snapshot["model_config"]["model"],
                        "text_model": snapshot.get("text_model_config", {}).get("model"),
                        "visible_text": current.get("visible_text", []),
                        "width": width,
                        "height": height,
                        "sha256": hashlib.sha256(data).hexdigest(),
                        "review": {"acceptable": False, "issues": ["图片检查尚未完成"]},
                        **(
                            {
                                "source_review": {
                                    "acceptable": True,
                                    "content_hash": approved_pages[page["id"]]["approval_hash"],
                                },
                                "composition": approved_pages[page["id"]]["composition"],
                            }
                            if optimized
                            else {}
                        ),
                    }
                    versions = [v for v in versions if v["id"] != version["id"]] + [version]
                    # Preview immediately; export and approval still require a passing review.
                    await _update(
                        run, page["id"], versions=versions, url=version["url"], stage="reviewing"
                    )
                    await context.emit(
                        "tool_completed", {"message": f"正在检查第 {page['position']} 页图片"}
                    )
                    async with planning_semaphore:
                        review = await review_visual_slide(
                            chat,
                            data=data,
                            visible_text=current.get("visible_text", []),
                            visual_system=design.visual_system,
                            references=references,
                            design_prompt=prompt,
                        )
                    version["review"] = review.model_dump()
                    await _update(
                        run,
                        page["id"],
                        url=version["url"],
                        selected_version=version["id"],
                        prompt=prompt,
                        versions=versions,
                    )
                    if review.acceptable:
                        await _update(
                            run,
                            page["id"],
                            status="ready",
                            stage="ready",
                            completed_run_id=str(run.id),
                            error=None,
                        )
                        await context.emit(
                            "artifact_ready",
                            {"message": f"第 {page['position']} 页已通过图片检查并保存"},
                        )
                        break
                    if attempt:
                        raise ValueError(
                            "图片检查未通过："
                            + "；".join(review.issues or [review.repair_instruction])
                        )
                    prompt = (
                        current["prompt"]
                        + "\n## Fix these observed problems; keep the exact text and style\n"
                        + review.repair_instruction
                        + "\n"
                        + "；".join(review.issues)
                    )
            except BudgetExhausted:
                raise
            except (ValueError, httpx.HTTPError, TimeoutError) as error:
                await _update(
                    run, page["id"], status="failed", stage="failed", error=str(error)[:300]
                )

        if optimized:

            async def run_group(ids):
                if not set(ids) & set(snapshot["targets"]):
                    return
                try:
                    async with planning_semaphore:
                        previous = {}
                        for sid in ids:
                            saved = snapshot.get("saved_candidates", {}).get(sid)
                            if saved:
                                previous[sid] = {
                                    **saved["version"],
                                    "composition": saved["version"].get(
                                        "composition", "沿用已保存页面的构图，仅核对现有文字与来源"
                                    ),
                                }
                        result = await content_center.prepare_group(
                            run.project_id,
                            snapshot["content_context"],
                            ids,
                            shared,
                            chat,
                            previous_pages=previous,
                        )
                    if not result["acceptable"]:
                        raise ValueError("分片文案审核未通过，相关页面未发送生图请求")
                    approved_pages.update(
                        {
                            sid: {
                                **value,
                                "approval_key": result["key"],
                                "approval_hash": result["content_hash"],
                            }
                            for sid, value in result["pages"].items()
                        }
                    )
                    await _run_jobs([run_page(page) for page in pages if page["id"] in ids])
                except (ValueError, httpx.HTTPError, TimeoutError) as error:
                    for sid in set(ids) & set(snapshot["targets"]):
                        await _update(
                            run, sid, status="failed", stage="failed", error=str(error)[:300]
                        )

            await _run_jobs(
                [
                    run_group(ids)
                    for ids in content_center.review_groups(snapshot["content_context"])
                ]
            )
        else:
            await _run_jobs([run_page(page) for page in pages])
    async with async_session_factory() as session:
        project = await session.get(Project, run.project_id)
        failed = [
            p
            for p in project.image_deck["pages"]
            if p["id"] in snapshot["targets"] and p["status"] != "ready"
        ]
    if failed:
        raise ValueError(f"{len(failed)} 页未生成成功，已保存成功页面，可逐页重试")
    if optimized and all(p["status"] == "ready" for p in project.image_deck["pages"]):
        await _update(run, None, publish_delivery=True)
    return {"image_deck": True, "generated": len(snapshot["targets"])}


async def _current_page(run, page_id):
    async with async_session_factory() as session:
        row = await session.get(AgentRun, run.id)
        if not row or row.cancel_requested:
            raise RunCancelled()
        project = await session.scalar(select(Project).where(Project.id == run.project_id))
        return copy.deepcopy(next(p for p in project.image_deck["pages"] if p["id"] == page_id))


async def _run_jobs(coroutines):
    jobs = [asyncio.create_task(job) for job in coroutines]
    try:
        await asyncio.gather(*jobs)
    finally:
        for job in jobs:
            if not job.done():
                job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
