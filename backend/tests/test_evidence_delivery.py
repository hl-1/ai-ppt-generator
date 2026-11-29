"""Evidence handoff, bounded correction, and sample isolation through the real scheduler."""

import copy
import json
import uuid
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from sqlalchemy import select

from app.core.config import get_settings
from app.engine.content.outline import EvidenceItem
from app.infrastructure.database.session import async_session_factory
from app.infrastructure.llm.errors import EvidenceValidationError
from app.modules.agents.models import AgentArtifact, AgentCall, AgentRun
from app.modules.agents.react_execution import RoleTools
from app.modules.image_decks import evidence_selection as evidence
from app.modules.image_decks.content_center import validate_evidence
from tests.test_fixed_image_delivery import FixedModel, start
from tests.test_image_decks import Images, project
from tests.test_multi_agents import drain
from tests.test_slide_ai_edit_api import _sign_up

pytest_plugins = ["tests.test_multi_agents"]


def test_audit_sources_and_nested_supplements_reach_the_writer():
    role = object.__new__(RoleTools)
    role.root = SimpleNamespace(
        input={
            "execution_policy": "fixed-image-v1",
            "pages": [
                {"id": "page", "source_refs": ["S1:1"]},
                {"id": "other", "source_refs": ["S1:3"]},
            ],
            "sources": [{"ref": f"S1:{i}", "text": f"真实原文 {i}"} for i in range(1, 5)],
        }
    )
    role.run = SimpleNamespace(input={"page_ids": ["page"], "feedback": []})
    role.payloads = {
        "content_plan_review": {
            "issues": [
                {"page_id": "page", "evidence": "依据S1:2原文；不能误读为 S1:20。"},
                {"page_id": "other", "evidence": "S1:3"},
            ]
        },
        "content_batch": {
            "pages": {
                "page": {
                    "source_entries": [{"ref": "S1:4", "text": "补充来源"}],
                }
            }
        },
    }
    role.candidate = {}
    sources = role.sources()
    assert {s["ref"] for s in sources} == {"S1:1", "S1:2", "S1:4"}
    assert next(s for s in sources if s["ref"] == "S1:4")["text"] == "补充来源"


def test_excerpts_are_exact_and_cannot_be_rebound_to_changed_material():
    text = "开头。\n" + "中文表格｜数字 1.5% 与代码 .builder()\n" * 40
    sources = [{"ref": "S1:1", "text": text}]
    catalog = evidence.excerpt_sources(sources)
    assert len(catalog[0]["excerpts"]) > 1
    pointer = {"source_ref": "S1:1", "excerpt_id": catalog[0]["excerpts"][1]["excerpt_id"]}
    batch = evidence.SelectedContentBatch(
        pages=[
            {
                "page_id": "page",
                "visible_text": ["标题"],
                "speaker_notes": "讲稿",
                "composition": "标题在上方，原文内容展示在中央。",
                "evidence": [pointer],
            }
        ]
    )
    resolved = evidence.resolve(batch, sources)
    assert resolved.pages[0].evidence[0].quote == catalog[0]["excerpts"][1]["quote"]
    validate_evidence(resolved.pages[0].evidence, sources, page_id="page")
    with pytest.raises(EvidenceValidationError):
        evidence.resolve(batch, [{"ref": "S1:1", "text": text.replace("中文", "不同内容")}])
    with pytest.raises(EvidenceValidationError) as caught:
        validate_evidence(
            [EvidenceItem(source_ref="S1:1", quote="不存在的原文")], sources, page_id="page"
        )
    assert caught.value.issues == [
        {"page_id": "page", "evidence_index": 0, "source_ref": "S1:1", "reason": "quote_not_found"}
    ]


async def test_waiting_for_capacity_does_not_consume_a_correction_or_regenerate_text():
    from app.modules.agents.budgets import CapacityDeferred

    role = object.__new__(RoleTools)
    role.candidate = {}
    checkpoints = []

    async def record(kind, data):
        checkpoints.append(copy.deepcopy(role.candidate))

    role.context = SimpleNamespace(emit=record)
    sources = [{"ref": "S1:1", "text": "项目目标是提高效率。"}]
    good = {
        "source_ref": "S1:1",
        "excerpt_id": evidence.excerpt_sources(sources)[0]["excerpts"][0]["excerpt_id"],
    }

    class Chat:
        drafts = corrections = 0

        async def complete(self, schema, **kwargs):
            if schema is evidence.SelectedContentBatch:
                self.drafts += 1
                return schema(
                    pages=[
                        {
                            "page_id": "page",
                            "visible_text": ["提高效率"],
                            "speaker_notes": "原讲稿",
                            "composition": "标题置顶，中央展示项目要点。",
                            "evidence": [{**good, "excerpt_id": "bad"}],
                        }
                    ]
                )
            self.corrections += 1
            if self.corrections == 1:
                raise CapacityDeferred()
            return schema(corrections=[{"page_id": "page", "evidence_index": 0, **good}])

    chat = Chat()
    with pytest.raises(CapacityDeferred):
        await role.selected_content(chat, "write", {"sources": sources})
    assert checkpoints[-1]["content_draft"]["repair_attempt"] == 0
    result = await role.selected_content(chat, "write", {"sources": sources})
    assert chat.drafts == 1 and chat.corrections == 2
    assert result.pages[0].evidence[0].quote == sources[0]["text"]


async def test_planning_feedback_brings_its_original_source_without_research(client, monkeypatch):
    _, _, root_id = await start(client, monkeypatch, pages=1)
    async with async_session_factory() as session:
        row = await session.get(AgentRun, uuid.UUID(root_id))
        sources = [*row.input["sources"], {"ref": "S1:20", "text": "项目目标是提高效率。"}]
        row.input = {
            **row.input,
            "sources": sources,
            "content_context": {
                **row.input["content_context"],
                "sources": sources,
            },
        }
        await session.commit()

    class HandoffModel(FixedModel):
        def with_structured_output(self, schema, **kwargs):
            original = super().with_structured_output(schema, **kwargs)

            async def invoke(inputs):
                from app.modules.agents.runtime import execution_context

                stage = execution_context.get().durable_run.stage
                if stage == "content_plan_review":
                    page = json.loads(inputs.to_messages()[-1].content)["pages"][0]
                    return {
                        "raw": AIMessage(
                            content=json.dumps(
                                {
                                    "issues": [
                                        {
                                            "issue_id": "source-handoff",
                                            "severity": "warning",
                                            "owner": "content",
                                            "page_id": page["id"],
                                            "message": "按S1:20原文核对目标。",
                                            "evidence": "S1:20",
                                            "acceptance": "目标有原文依据",
                                        }
                                    ]
                                }
                            )
                        )
                    }
                result = await original.ainvoke(inputs)
                if schema is evidence.SelectedContentBatch:
                    payload = json.loads(inputs.to_messages()[-1].content)
                    source = next(s for s in payload["sources"] if s["ref"] == "S1:20")
                    value = json.loads(result["raw"].content)
                    value["pages"][0]["evidence"] = [
                        {"source_ref": "S1:20", "excerpt_id": source["excerpts"][0]["excerpt_id"]}
                    ]
                    result["raw"].content = json.dumps(value)
                return result

            return RunnableLambda(invoke)

    root = await drain(
        root_id, {"skill_chat_model": HandoffModel(), "skill_image_provider": Images()}
    )
    assert root.status == "completed", root.error
    async with async_session_factory() as session:
        children = list(
            await session.scalars(select(AgentRun).where(AgentRun.root_run_id == root.id))
        )
    assert not any(c.stage == "content_research" for c in children)
    draft = next(c for c in children if c.stage == "content_batch")
    page = next(iter(draft.result["pages"].values()))
    assert page["evidence"][0]["source_ref"] == "S1:20"
    assert "S1:20" in page["source_refs"]


async def test_overlong_copy_is_corrected_without_regenerating_the_draft(client, monkeypatch):
    _, _, root_id = await start(client, monkeypatch, pages=1)

    class LongCopyModel(FixedModel):
        drafts = corrections = 0

        def with_structured_output(self, schema, **kwargs):
            if schema.__name__ == "PreparedCopyCorrections":

                async def correct(inputs):
                    self.corrections += 1
                    payload = json.loads(inputs.to_messages()[-1].content)
                    page = payload["pages"][0]
                    return {
                        "raw": AIMessage(
                            content=json.dumps({"pages": [{**page, "visible_text": ["精简封面"]}]})
                        )
                    }

                return RunnableLambda(correct)
            original = super().with_structured_output(schema, **kwargs)
            if schema is not evidence.SelectedContentBatch:
                return original

            async def invoke(inputs):
                self.drafts += 1
                result = await original.ainvoke(inputs)
                if self.drafts == 1:
                    value = json.loads(result["raw"].content)
                    value["pages"][0]["visible_text"] = ["超出封面字数" * 30]
                    result["raw"].content = json.dumps(value)
                return result

            return RunnableLambda(invoke)

    model = LongCopyModel()
    root = await drain(root_id, {"skill_chat_model": model, "skill_image_provider": Images()})
    assert root.status == "completed", root.error
    assert model.drafts == model.corrections == 1


@pytest.mark.parametrize("persistent", [False, True])
async def test_truncation_and_evidence_correction_have_separate_bounded_attempts(
    client, monkeypatch, persistent
):
    headers, base, root_id = await start(client, monkeypatch, pages=1)

    class CitationModel(FixedModel):
        def __init__(self):
            super().__init__()
            self.sequence = []
            self.initial = []

        def model_copy(self, *, update=None, **kwargs):
            result = copy.copy(self)
            result.__dict__.update(update or {})
            return result

        def with_structured_output(self, schema, **kwargs):
            original = super().with_structured_output(schema, **kwargs)

            async def invoke(inputs):
                if schema.__name__ not in {"SelectedContentBatch", "EvidenceCorrections"}:
                    return await original.ainvoke(inputs)
                payload = json.loads(inputs.to_messages()[-1].content)
                self.sequence.append((schema.__name__, self.max_tokens))
                if len(self.sequence) == 1:
                    return {
                        "raw": AIMessage(
                            content="",
                            response_metadata={
                                "status": "incomplete",
                                "incomplete_details": {"reason": "max_output_tokens"},
                            },
                            usage_metadata={
                                "input_tokens": 100,
                                "output_tokens": self.max_tokens,
                                "total_tokens": 100 + self.max_tokens,
                            },
                        )
                    }
                source = payload["sources"][0]
                good = {
                    "source_ref": source["ref"],
                    "excerpt_id": source["excerpts"][0]["excerpt_id"],
                }
                if schema.__name__ == "SelectedContentBatch":
                    response = await original.ainvoke(inputs)
                    value = json.loads(response["raw"].content)
                    value["pages"][0]["evidence"] = [good, {**good, "excerpt_id": "invented"}]
                    self.initial.append(copy.deepcopy(value["pages"][0]))
                else:
                    assert len(payload["issues"]) == 1
                    issue = payload["issues"][0]
                    assert issue["evidence_index"] == 1
                    value = {
                        "corrections": [
                            {
                                "page_id": issue["page_id"],
                                "evidence_index": 1,
                                **(
                                    {**good, "excerpt_id": "still-invented"} if persistent else good
                                ),
                            }
                        ]
                    }
                return {
                    "raw": AIMessage(
                        content=json.dumps(value),
                        usage_metadata={
                            "input_tokens": 100,
                            "output_tokens": 100,
                            "total_tokens": 200,
                        },
                    )
                }

            return RunnableLambda(invoke)

    model, images = CitationModel(), Images()
    root = await drain(root_id, {"skill_chat_model": model, "skill_image_provider": images})
    assert root.status == ("failed" if persistent else "completed"), root.error
    assert model.sequence == [
        ("SelectedContentBatch", 16384),
        ("SelectedContentBatch", 32768),
        ("EvidenceCorrections", 32768),
    ]
    async with async_session_factory() as session:
        child = await session.scalar(
            select(AgentRun).where(
                AgentRun.root_run_id == root.id, AgentRun.stage == "content_batch"
            )
        )
        calls = list(
            await session.scalars(
                select(AgentCall).where(AgentCall.run_id == child.id, AgentCall.kind == "model")
            )
        )
        assert len(calls) == 3 and child.attempt == 2
        draft = child.state["react_candidate"]["content_draft"]
        assert draft["repair_attempt"] == 1
        # Correction cannot rewrite a good citation, page text, composition or notes.
        assert draft["payload"]["pages"][0]["evidence"][0] == model.initial[0]["evidence"][0]
        for field in ("visible_text", "speaker_notes", "composition"):
            assert draft["payload"]["pages"][0][field] == model.initial[0][field]
        if persistent:
            assert not images.calls
            assert root.state["failure"]["code"] == "evidence_invalid"
            assert root.state["failure"]["issues"][0]["evidence_index"] == 1
            assert not list(
                await session.scalars(select(AgentArtifact).where(AgentArtifact.run_id == child.id))
            )
        else:
            page = next(iter(child.result["pages"].values()))
            source = root.input["sources"][0]
            assert page["evidence"][1]["quote"] in source["text"]
            assert len(images.calls) == 1
    if not persistent:
        download = await client.get(base + "/image-deck/export", headers=headers)
        assert download.status_code == 200 and download.content.startswith(b"PK")


@pytest.mark.parametrize("legacy_failure", [False, True])
async def test_sample_does_not_prepare_transitively_related_pages(
    client, monkeypatch, legacy_failure
):
    monkeypatch.setattr(get_settings(), "agent_react_enabled", True)
    monkeypatch.setattr(get_settings(), "skill_fixed_image_enabled", True)
    monkeypatch.setattr(get_settings(), "image_content_pipeline_enabled", True)
    headers = await _sign_up(client)
    base = await project(client, headers)
    from app.modules.projects.models import Project

    async with async_session_factory() as session:
        row = await session.get(Project, uuid.UUID(base.rsplit("/", 1)[1]))
        pages = copy.deepcopy(row.outline.pages)
        for index, page in enumerate(pages[:-1]):
            page["review_with"] = [index + 2]
        row.outline.pages = pages
        await session.commit()
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={"request_key": "bounded-sample", "action": "sample"},
    )
    assert response.status_code == 202, response.text
    model, images = FixedModel(), Images()
    worker = {"skill_chat_model": model, "skill_image_provider": images}
    legacy_id = None
    if legacy_failure:
        from app.modules.agents.multi_tasks import execute_multi_agent_run
        from app.modules.agents.orchestrator import finish_root, node

        await execute_multi_agent_run(worker, response.json()["id"])
        async with async_session_factory() as session:
            row = await session.get(AgentRun, uuid.UUID(response.json()["id"]))
            peer = next(p["id"] for p in row.input["pages"] if p["id"] not in row.input["targets"])
            failed = await node(
                session,
                row,
                "fixed:legacy-repair",
                "content",
                "content_batch",
                {"page_ids": [peer]},
            )
            failed.status, failed.error = "failed", "旧任务的非目标页引用失败"
            failed.state = {"failure": {"code": "evidence_invalid", "message": failed.error}}
            row.state = {**row.state, "drafts": {peer: str(failed.id)}}
            legacy_id = failed.id
            project_row = await session.get(Project, row.project_id)
            await finish_root(session, project_row, row, "failed", failed.error)
            await session.commit()
        resumed = await client.post(
            base + f"/agent-runs/{response.json()['id']}/retry",
            headers=headers,
            json={"request_key": "resume-old-sample"},
        )
        assert resumed.status_code == 202, resumed.text
    root = await drain(response.json()["id"], worker)
    assert root.status == "completed", root.error
    assert len(images.calls) == 1
    async with async_session_factory() as session:
        children = list(
            await session.scalars(select(AgentRun).where(AgentRun.root_run_id == root.id))
        )
    drafts = [c for c in children if c.stage == "content_batch" and c.id != legacy_id]
    assert len(drafts) == 1 and drafts[0].input["page_ids"] == root.input["targets"]
    if legacy_id:
        old = next(c for c in children if c.id == legacy_id)
        assert old.status == "cancelled" and old.finish_reason == "sample_scope_reduced"
        assert old.state.get("usage", {}).get("model_calls", 0) == 0
    assert not any(c.stage == "dependency_review" for c in children)
    # Reviewers still get the complete outline, so sample transitions have context.
    reviews = [inputs for name, inputs in model.calls if name == "ReviewReport"]
    payloads = [json.loads(p.to_messages()[-1].content) for p in reviews]
    assert any(len(p.get("context", {}).get("outline", [])) == 5 for p in payloads)
