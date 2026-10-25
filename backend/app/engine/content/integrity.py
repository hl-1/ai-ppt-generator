"""Content contracts for operations that only change presentation geometry."""

from app.engine.content.content import Slide


def assert_layout_preserves_content(before: Slide, after: Slide) -> None:
    # Geometry is recomputed from the final theme. Everything else, including
    # graph topology, table rows, locked flags and notes, belongs to the author.
    def payload(slide: Slide):
        return {
            "blocks": [block.model_dump(exclude={"geometry"}) for block in slide.blocks],
            "speaker_notes": slide.speaker_notes,
        }

    if payload(before) != payload(after):
        raise ValueError("排版修改改变了正文内容，已阻止保存；请保留完整文字、表格及流程关系")


def assert_pagination_preserves_content(
    before: Slide, parts: list[Slide], *, heading_id: str | None = None
) -> None:
    """Verify every item/row/character before cloned ids are assigned in storage."""

    def fail():
        raise ValueError("自动分页改变了正文内容，已阻止保存；请保留完整文字、表格及流程关系")

    expected = {block.id: block for block in before.blocks}
    actual = {}
    for part in parts:
        if part.speaker_notes != before.speaker_notes:
            fail()
        for block in part.blocks:
            actual.setdefault(block.id, []).append(block)
    if set(actual) != set(expected) or len(expected) != len(before.blocks):
        fail()
    for block_id, block in expected.items():
        pieces = actual[block_id]
        original = block.model_dump(exclude={"geometry"})
        snapshots = [piece.model_dump(exclude={"geometry"}) for piece in pieces]
        if block_id == heading_id:
            if any(snapshot != original for snapshot in snapshots):
                fail()
            continue
        # Fixed templates repeat their supporting slots on each table page.
        if before.layout_mode == "fixed" and block.type not in {"table", "financial_table"}:
            if all(snapshot == original for snapshot in snapshots):
                continue
        field = (
            "items"
            if block.type in {"bullets", "cards"}
            else "rows"
            if block.type in {"table", "financial_table"}
            else "text"
            if block.type == "text"
            else None
        )
        if field is None:
            if snapshots != [original]:
                fail()
            continue
        values = [snapshot.pop(field) for snapshot in snapshots]
        original_values = original.pop(field)
        combined = (
            "".join(values) if field == "text" else [item for group in values for item in group]
        )
        if combined != original_values or any(snapshot != original for snapshot in snapshots):
            fail()
