"""Committed file changes and bounded comparisons of immutable document versions."""

import uuid
from difflib import unified_diff
from hashlib import sha256
from io import BytesIO

from docx.text.paragraph import Paragraph
from pptx import Presentation

from app.engine.documents.sheets import open_sheet
from app.engine.documents.slides import _all_shapes
from app.engine.documents.word import _objects, open_word


def build_file_changes(work, output_ids):
    changes = []
    for key in output_ids:
        candidate = work.candidates[key]
        if candidate.published:
            continue
        file = candidate.file
        chain = [candidate]
        parent_id = file.parent_id
        while parent_id in work.candidates and not work.candidates[parent_id].published:
            parent = work.candidates[parent_id]
            chain.append(parent)
            parent_id = parent.file.parent_id
        action = "edited" if parent_id in work.inputs else chain[-1].summary.get("kind", "created")
        if action not in {"edited", "converted", "restored"}:
            action = "created"
        locators = []
        for step in reversed(chain):
            for locator in step.summary.get("changes", []):
                if locator not in locators:
                    locators.append(locator)
        changes.append(
            {
                "change_id": str(uuid.uuid5(work.run_id, str(key))),
                "action": action,
                "filename": file.filename,
                "format": file.format,
                "root_id": str(file.root_id),
                "before_file_id": str(parent_id) if parent_id in work.inputs else None,
                "after_file_id": str(key),
                "version": file.version,
                "summary": {"modified": len(locators), "locators": locators},
                "undo": {
                    "available": action == "edited" and parent_id in work.inputs,
                    "status": "ready",
                },
            }
        )
    return changes


def _word_items(data):
    result = {}
    for key, block in _objects(open_word(data)):
        if isinstance(block, Paragraph):
            result[key] = block.text
        else:
            for r, row in enumerate(block.rows, 1):
                for c, cell in enumerate(row.cells, 1):
                    for p, paragraph in enumerate(cell.paragraphs, 1):
                        result[f"{key}.r{r}.c{c}.p{p}"] = paragraph.text
    return result


def _shape_value(shape):
    if shape.has_text_frame:
        return {"text": shape.text}
    if shape.has_table:
        return {"rows": [[cell.text for cell in row.cells] for row in shape.table.rows]}
    if shape.has_chart:
        chart = shape.chart
        return {
            "categories": [str(item.label) for item in chart.plots[0].categories],
            "series": [
                {"name": series.name, "values": list(series.values)} for series in chart.series
            ],
        }
    if hasattr(shape, "image"):
        return {"image_sha256": sha256(shape.image.blob).hexdigest()}
    return {"object": str(shape.shape_type)}


def compare_versions(kind, before, after, locators):
    """Only compare known edited locations; cap displayed values and total items."""
    items = []
    if kind == "docx":
        left, right = _word_items(before), _word_items(after)
        keys = list(dict.fromkeys(item["target_id"] for item in locators if "target_id" in item))
        for key in keys:
            if left.get(key) != right.get(key):
                items.append(
                    {
                        "locator": key,
                        "label": f"段落 / 表格 {key}",
                        "before": left.get(key),
                        "after": right.get(key),
                    }
                )
    elif kind == "xlsx":
        left, right = open_sheet(before), open_sheet(after)
        try:
            keys = dict.fromkeys(
                (item["sheet"], item["cell"])
                for item in locators
                if "sheet" in item and "cell" in item
            )
            for sheet, cell in keys:

                def value(book, sheet=sheet, cell=cell):
                    if sheet not in book.sheetnames:
                        return None
                    item = book[sheet][cell]
                    return {"value": item.value, "number_format": item.number_format}

                a, b = value(left), value(right)
                if a != b:
                    items.append(
                        {
                            "locator": f"{sheet}!{cell}",
                            "label": f"{sheet}!{cell}",
                            "before": a,
                            "after": b,
                        }
                    )
        finally:
            left.close()
            right.close()
    elif kind == "pptx":
        left, right = Presentation(BytesIO(before)), Presentation(BytesIO(after))
        keys = dict.fromkeys(
            (item["slide_id"], item["shape_id"])
            for item in locators
            if "slide_id" in item and "shape_id" in item
        )
        for slide_id, shape_id in keys:

            def value(deck, slide_id=slide_id, shape_id=shape_id):
                for page, slide in enumerate(deck.slides, 1):
                    if slide.slide_id == slide_id:
                        for shape in _all_shapes(slide.shapes):
                            if shape.shape_id == shape_id:
                                return page, _shape_value(shape)
                return None, None

            page, a = value(left)
            new_page, b = value(right)
            if a != b:
                items.append(
                    {
                        "locator": f"{slide_id}:{shape_id}",
                        "label": f"第 {new_page or page} 页 · 对象 {shape_id}",
                        "page": new_page or page,
                        "before": a,
                        "after": b,
                    }
                )
    elif kind in {"md", "txt", "html", "tex"}:
        difference = list(
            unified_diff(
                before.decode("utf-8-sig").splitlines(),
                after.decode("utf-8-sig").splitlines(),
                lineterm="",
            )
        )
        return {
            "mode": "text",
            "diff": "\n".join(difference[:2000]),
            "truncated": len(difference) > 2000,
            "items": [],
        }
    return {
        "mode": "structured",
        "items": items[:200],
        "truncated": len(items) > 200,
        "message": "未发现定位范围内的内容差异；可查看前后版本。" if not items else "",
    }
