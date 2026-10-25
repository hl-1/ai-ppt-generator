"""Documents, themes and editing must share the same lossless layout contract."""

import uuid
from collections import Counter

import pytest

from app.engine.content.content import (
    BulletsBlock,
    CardsBlock,
    Deck,
    DiagramBlock,
    Slide,
    TableBlock,
    TextBlock,
)
from app.engine.content.content_pagination import split_generated_slide
from app.engine.content.integrity import assert_layout_preserves_content
from app.engine.content.slide_draft import FlexSlideDraft
from app.engine.layout.flex_layout import iter_leaf_block_ids
from app.engine.layout.generated_layout import safe_layout, title_block
from app.engine.layout.theme import get_theme, load_themes
from app.engine.layout.theme_layout import reflow_slide_to_theme
from app.engine.pptx.pptx import render_deck_to_pptx
from app.engine.pptx.verify import verify_pptx
from app.engine.quality.validation import validate_slide
from app.infrastructure.database.session import async_session_factory
from app.infrastructure.llm.base import OutlineSourceSection, SlideGenerationInput
from app.infrastructure.llm.relayout import build_relayout_candidates
from app.modules.decks.models import Slide as SlideRow
from app.modules.decks.service import load_slides, sync_slides, to_content_slide
from app.modules.decks.table_pagination import paginate_generated_slides
from app.modules.decks.workflow import build_slide_workflow, run_slide_workflow
from app.modules.projects.ingest.markdown import MarkdownParser
from app.modules.projects.models import Project
from tests.test_deck_pages_api import _project_with_pages, _sign_up
from tests.test_deck_pages_api import client as client


def _slide(kind):
    heading = TextBlock(id="title", slot_id="title", text=f"完整的{kind}证据")
    if kind == "tables":
        body = [
            TextBlock(id="scope", slot_id="body", text="实施已完成，全天运行仍待验证。"),
            *[
                TableBlock(
                    id=f"table-{j}",
                    slot_id="body",
                    header=["参数", "口径"],
                    rows=[[f"限制 {j}-{i}", "保留完整口径与约束。" * 5] for i in range(14)],
                )
                for j in range(2)
            ],
            CardsBlock(
                id="boundary",
                slot_id="body",
                items=[{"title": "边界", "desc": "故障时保留已有结果，独立记录重试预算。"}],
            ),
        ]
    elif kind == "cards":
        body = [
            CardsBlock(
                id="cards",
                slot_id="body",
                items=[
                    {"title": f"完整事项 {i}", "desc": "保留现状、目标、措施和验证条件。" * 5}
                    for i in range(12)
                ],
            )
        ]
    else:
        pairs = {
            "linear": [("a", "b"), ("b", "c")],
            "branch": [("a", "b"), ("b", "c"), ("b", "d")],
            "cycle": [("a", "b"), ("b", "c"), ("c", "a")],
        }[kind]
        ids = list(dict.fromkeys(n for pair in pairs for n in pair))
        body = [
            DiagramBlock(
                id="flow",
                slot_id="body",
                diagram_type="cycle" if kind == "cycle" else "flow",
                nodes=[{"id": n, "title": f"校验阶段 {n}", "desc": "完整约束"} for n in ids],
                edges=[
                    {"source": a, "target": b, "label": f"条件 {i}"}
                    for i, (a, b) in enumerate(pairs)
                ],
            )
        ]
    return safe_layout(
        Slide(
            id=kind,
            layout_id="bullets",
            layout_mode="flex",
            blocks=[heading, *body],
            speaker_notes="来源验证范围保持不变。",
        )
    )


def _inventory(slides):
    """Compare authored values independently of cloned block ids and geometry."""
    result = Counter()
    for slide in slides:
        slide = slide if isinstance(slide, Slide) else to_content_slide(slide)
        heading = title_block(slide)
        for raw in slide.blocks:
            if raw is heading:
                continue
            block = raw.model_dump()
            kind = block["type"]
            if kind == "table":
                result.update(("table", tuple(block["header"]), tuple(r)) for r in block["rows"])
            elif kind == "cards":
                result.update(("card", i["title"], i["desc"]) for i in block["items"])
            elif kind == "bullets":
                result.update(("bullet", i) for i in block["items"])
            elif kind == "diagram":
                result.update(("node", n["id"], n["title"], n["desc"]) for n in block["nodes"])
                result.update(
                    ("edge", e["source"], e["target"], e["label"]) for e in block["edges"]
                )
            else:
                result[(kind, block.get("text", ""))] += 1
    return result


@pytest.mark.parametrize("theme_id", list(load_themes()))
@pytest.mark.parametrize("kind", ["tables", "cards", "linear", "branch", "cycle"])
def test_content_and_native_export_survive_every_theme(kind, theme_id):
    source = _slide(kind)
    original = source.model_dump()
    theme = get_theme(theme_id)
    chunks = split_generated_slide(source, theme)
    assert source.model_dump() == original
    assert _inventory(chunks) == _inventory([source])
    for chunk in chunks:
        twice = reflow_slide_to_theme(reflow_slide_to_theme(chunk, theme), theme)
        assert_layout_preserves_content(chunk, twice)
        assert not [i for i in validate_slide(twice, theme=theme) if i.severity == "error"]
        assert chunk.speaker_notes == source.speaker_notes
    deck = Deck(id="regression", title="跨主题证据", theme_id=theme_id, slides=chunks)
    report = verify_pptx(render_deck_to_pptx(deck).getvalue(), deck)
    assert report.passed, [issue.message for issue in report.issues]


@pytest.mark.parametrize("kind", ["tables", "branch"])
def test_layout_contract_rejects_semantic_loss(kind):
    source = _slide(kind)
    corrupted = source.model_copy(deep=True)
    block = next(b for b in corrupted.blocks if b.type in {"table", "diagram"})
    if block.type == "table":
        block.rows.pop()
    else:
        block.edges.pop()
    with pytest.raises(ValueError, match="排版修改改变了正文内容"):
        assert_layout_preserves_content(source, corrupted)


@pytest.mark.parametrize("theme_id", list(load_themes()))
@pytest.mark.parametrize("kind", ["tables", "branch", "cycle"])
def test_relayout_candidates_preserve_evidence_and_fit_the_final_theme(theme_id, kind):
    theme = get_theme(theme_id)
    source = split_generated_slide(_slide(kind), theme)[0]
    corrupt_tree = source.layout_tree.model_copy(deep=True)
    corrupt_tree.children.append(corrupt_tree.children[0].model_copy(deep=True))
    candidates = build_relayout_candidates(
        llm_trees=[corrupt_tree, source.layout_tree],
        blocks=[b.model_dump(mode="json") for b in source.blocks],
        current_tree=source.layout_tree,
        theme=theme,
    )
    assert candidates
    for _, tree in candidates:
        leaves = iter_leaf_block_ids(tree)
        assert len(leaves) == len(set(leaves)) == len(source.blocks)
        result = source.model_copy(update={"layout_tree": tree})
        assert_layout_preserves_content(source, result)
        assert not [i for i in validate_slide(result, theme=theme) if i.severity == "error"]


@pytest.mark.parametrize("theme_id", list(load_themes()))
@pytest.mark.parametrize(
    "filename,kind,source_text,topic_mode",
    [
        (
            "生产验收.md",
            "tables",
            "# 生产验收\n实施已完成，全天运行仍待验证。保留完整参数口径。",
            False,
        ),
        ("招生审核.md", "branch", "# 招生审核\n如果校验通过则进入录取，否则返回补充材料。", False),
        ("培训方案.md", "linear", "# 培训方案\n按输入、处理、输出的顺序展示培训流程。", True),
    ],
)
async def test_different_documents_use_the_same_generation_contract(
    theme_id, filename, kind, source_text, topic_mode
):
    source = _slide(kind)
    draft = FlexSlideDraft.model_validate(
        {
            "blocks": [b.model_dump(mode="json") for b in source.blocks],
            "layout_tree": source.layout_tree.model_dump(mode="json"),
        }
    )
    parsed = MarkdownParser().parse(source_text.encode("utf-8"))

    class Generator:
        async def generate(self, payload):
            return draft

    payload = SlideGenerationInput(
        deck_title=filename,
        tone="professional",
        position=2,
        total_pages=5,
        page_title=source.blocks[0].text,
        objective="完整展示来源约束",
        key_points=["完整保留来源证据", "明确当前状态和处理流程"],
        layout_id="bullets",
        layout_mode="flex",
        topic_mode=topic_mode,
        evidence_kind="table" if kind == "tables" else "flow",
        visual_type="auto" if kind == "tables" else "flow",
        sections=[
            OutlineSourceSection(ref=f"S1:{i}", **s.model_dump())
            for i, s in enumerate(parsed.sections, 1)
        ],
    )
    generated, _ = await run_slide_workflow(
        build_slide_workflow(Generator()), payload, uuid.uuid4(), theme_id=theme_id
    )
    chunks = split_generated_slide(generated, get_theme(theme_id))
    assert _inventory(chunks) == _inventory([source])
    assert not [
        i for c in chunks for i in validate_slide(c, theme_id=theme_id) if i.severity == "error"
    ]


async def test_theme_api_roundtrips_existing_continuations_and_regeneration(client):
    headers = await _sign_up(client)
    project, _ = await _project_with_pages(client, headers, ["数据规则", "真实流程"])
    project_id = uuid.UUID(project["id"])
    sources = [_slide("tables"), _slide("branch")]
    expected = _inventory(sources)
    try:
        async with async_session_factory() as session:
            record = await session.get(Project, project_id)
            rows = await load_slides(session, project_id)
            for row, source in zip(rows, sources, strict=True):
                row.blocks = [b.model_dump(mode="json") for b in source.blocks]
                row.layout_tree = source.layout_tree.model_dump(mode="json")
                row.speaker_notes = source.speaker_notes
            ordered = await paginate_generated_slides(session, record, rows)
            assert len(ordered) > 2
            await session.commit()

        # Real HTTP mutations, existing continuation families, custom typography
        # and a return to the original theme all exercise the persistence path.
        payloads = [
            *({"theme_id": t} for t in load_themes()),
            {"overrides": {"text_styles": {"title": {"size_pt": 40}}}},
            {"theme_id": "ivory"},
        ]
        for payload in payloads:
            response = await client.patch(
                f"/api/v1/projects/{project_id}/theme", headers=headers, json=payload
            )
            assert response.status_code == 200, response.text
            async with async_session_factory() as session:
                record = await session.get(Project, project_id)
                rows = await load_slides(session, project_id)
                assert _inventory(rows) == expected
                assert all(row.status == "ready" for row in rows)
                assert not [i for row in rows for i in row.issues if i["severity"] == "error"]
                assert len(set(row.outline_page_id for row in rows)) == len(rows)
                assert len(record.outline.pages) == record.page_count == len(rows)
                assert [row.position for row in rows] == list(range(1, len(rows) + 1))
                assert await sync_slides(session, record) == []

        # Regenerating a root replaces its old continuations once; retries do
        # not append another copy of their content.
        async with async_session_factory() as session:
            record = await session.get(Project, project_id)
            rows = await load_slides(session, project_id)
            root = rows[0]
            root.blocks = [b.model_dump(mode="json") for b in sources[0].blocks]
            root.layout_tree = sources[0].layout_tree.model_dump(mode="json")
            rows = await paginate_generated_slides(session, record, rows, generated_ids={root.id})
            assert _inventory(rows) == expected
            ids = [row.id for row in rows]
            again = await paginate_generated_slides(session, record, rows)
            assert [row.id for row in again] == ids
            child = again[1]
            child.blocks = [{**block, "locked": True} for block in child.blocks]
            locked_content = child.blocks
            root.blocks = [b.model_dump(mode="json") for b in sources[0].blocks]
            blocked = await paginate_generated_slides(
                session, record, again, generated_ids={root.id}
            )
            assert root.status == "failed"
            assert any(i["code"] == "table_pagination_locked" for i in root.issues)
            assert child in blocked and child.blocks == locked_content
            await session.commit()
    finally:
        await client.delete(f"/api/v1/projects/{project_id}", headers=headers)


async def test_layout_api_rejects_duplicate_references_without_saving(client):
    headers = await _sign_up(client)
    project, rows = await _project_with_pages(client, headers, ["完整内容"])
    row = rows[0]
    original = row.layout_tree
    duplicated = {**original, "children": [*original["children"], original["children"][0]]}
    try:
        response = await client.put(
            f"/api/v1/projects/{project['id']}/deck/slides/{row.id}/flex-layout",
            headers=headers,
            json={"revision": row.revision, "layout_tree": duplicated},
        )
        assert response.status_code == 400, response.text
        async with async_session_factory() as session:
            saved = await session.get(SlideRow, row.id)
            assert saved.layout_tree == original
            assert saved.revision == row.revision
    finally:
        await client.delete(f"/api/v1/projects/{project['id']}", headers=headers)


async def test_theme_cannot_race_a_running_generation(client):
    headers = await _sign_up(client)
    project, _ = await _project_with_pages(client, headers, ["生成中"], status="generating")
    try:
        response = await client.patch(
            f"/api/v1/projects/{project['id']}/theme",
            headers=headers,
            json={"theme_id": "midnight"},
        )
        assert response.status_code == 409, response.text
        async with async_session_factory() as session:
            saved = await session.get(Project, uuid.UUID(project["id"]))
            assert saved.theme_id == "ivory"
    finally:
        await client.delete(f"/api/v1/projects/{project['id']}", headers=headers)


async def test_theme_failure_rolls_back_content_and_theme(client):
    headers = await _sign_up(client)
    project, _ = await _project_with_pages(client, headers, ["锁定内容"])
    project_id = uuid.UUID(project["id"])
    try:
        async with async_session_factory() as session:
            row = (await load_slides(session, project_id))[0]
            row.blocks[-1]["locked"] = True
            row.blocks = [
                row.blocks[0],
                BulletsBlock(
                    id=row.blocks[-1]["id"],
                    slot_id=row.blocks[-1]["slot_id"],
                    locked=True,
                    items=["必须保留的完整约束。" * 100],
                ).model_dump(mode="json"),
            ]
            before_blocks = row.blocks
            before_tree = row.layout_tree
            before_revision = row.revision
            await session.commit()
        response = await client.patch(
            f"/api/v1/projects/{project_id}/theme",
            headers=headers,
            json={"theme_id": "financial-tech"},
        )
        assert response.status_code == 422, response.text
        async with async_session_factory() as session:
            record = await session.get(Project, project_id)
            row = (await load_slides(session, project_id))[0]
            assert record.theme_id == "ivory"
            assert row.blocks == before_blocks
            assert row.layout_tree == before_tree
            assert row.revision == before_revision
    finally:
        await client.delete(f"/api/v1/projects/{project_id}", headers=headers)
