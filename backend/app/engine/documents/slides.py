"""Reuse the native PPT exporter and support scoped edits on uploaded slides."""

import uuid
from io import BytesIO

from pptx import Presentation
from pydantic import BaseModel, ConfigDict, Field

from app.engine.content.content import BulletsBlock, Deck, Slide, TextBlock
from app.engine.documents.common import MAX_PAGES, DocumentError, validate_file
from app.engine.pptx.pptx import render_deck_to_pptx
from app.engine.pptx.verify import verify_pptx


class SlideContent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=54)
    bullets: list[str] = Field(min_length=1, max_length=6)


class SlidesContent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slides: list[SlideContent] = Field(min_length=1, max_length=40)


class SlideEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slide_id: int = Field(ge=1)
    shape_id: int = Field(ge=1)
    paragraph: int = Field(default=1, ge=1)
    old_text: str = Field(min_length=1, max_length=3000)
    new_text: str = Field(max_length=3000)


def _open(data: bytes):
    validate_file("pptx", data)
    try:
        presentation = Presentation(BytesIO(data))
        if not 1 <= len(presentation.slides) <= MAX_PAGES:
            raise DocumentError(f"演示文稿必须包含 1–{MAX_PAGES} 页")
        return presentation
    except DocumentError:
        raise
    except Exception as error:
        raise DocumentError("无法读取演示文稿") from error


def create_slides(content: SlidesContent) -> bytes:
    deck = Deck(
        id=uuid.uuid4().hex,
        title=content.slides[0].title,
        theme_id="ivory",
        slides=[
            Slide(
                id=uuid.uuid4().hex,
                layout_id="bullets",
                blocks=[
                    TextBlock(id=uuid.uuid4().hex, slot_id="title", text=item.title),
                    BulletsBlock(id=uuid.uuid4().hex, slot_id="body", items=item.bullets),
                ],
            )
            for item in content.slides
        ],
    )
    data = render_deck_to_pptx(deck).getvalue()
    if not verify_pptx(data, deck).passed:
        raise DocumentError("演示文稿未通过回读检查")
    return data


def slides_info(data: bytes, *, offset: int = 0, limit: int = 6) -> dict:
    deck = _open(data)
    slides = []
    for index, slide in enumerate(list(deck.slides)[offset : offset + limit], offset + 1):
        shapes = []
        for shape in list(slide.shapes)[:30]:
            if shape.has_text_frame:
                shapes.append(
                    {
                        "shape_id": shape.shape_id,
                        "paragraphs": [
                            item.text[:1200] for item in shape.text_frame.paragraphs[:20]
                        ],
                    }
                )
            elif shape.has_table:
                shapes.append(
                    {
                        "shape_id": shape.shape_id,
                        "table": [
                            [cell.text[:100] for cell in list(row.cells)[:8]]
                            for row in list(shape.table.rows)[:12]
                        ],
                    }
                )
        slides.append(
            {
                "slide_id": slide.slide_id,
                "locator": f"第 {index} 页",
                "shapes": shapes,
                "title": slide.shapes.title.text if slide.shapes.title else "",
            }
        )
    return {
        "slide_count": len(deck.slides),
        "slides": slides,
        "next_offset": offset + len(slides) if offset + len(slides) < len(deck.slides) else None,
    }


def edit_slides(data: bytes, operations: list[SlideEdit]) -> tuple[bytes, list[dict]]:
    deck = _open(data)
    changes = []
    for op in operations:
        slide = deck.slides.get(op.slide_id)
        shape = (
            next((item for item in slide.shapes if item.shape_id == op.shape_id), None)
            if slide
            else None
        )
        if not shape or not shape.has_text_frame or op.paragraph > len(shape.text_frame.paragraphs):
            raise DocumentError("找不到 PPT 的目标文本框或段落", "ambiguous_target")
        para = shape.text_frame.paragraphs[op.paragraph - 1]
        text = para.text
        runs = [run for run in para.runs if op.old_text in run.text]
        if text.count(op.old_text) != 1 or len(runs) != 1:
            raise DocumentError("原文需在目标段落的单一文本片段中唯一匹配", "ambiguous_target")
        runs[0].text = runs[0].text.replace(op.old_text, op.new_text, 1)
        changes.append(
            {"slide_id": op.slide_id, "shape_id": op.shape_id, "paragraph": op.paragraph}
        )
    output = BytesIO()
    deck.save(output)
    return output.getvalue(), changes
