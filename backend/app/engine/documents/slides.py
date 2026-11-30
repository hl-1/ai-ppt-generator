"""Reuse the native PPT exporter and support scoped edits on uploaded slides."""

import uuid
from hashlib import sha256
from io import BytesIO
from typing import Annotated, Literal

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import MSO_SHAPE_TYPE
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
    row: int | None = Field(default=None, ge=1)
    column: int | None = Field(default=None, ge=1)


class SlideImageEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["replace_picture"]
    slide_id: int = Field(ge=1)
    shape_id: int = Field(ge=1)
    expected_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    image_file_id: uuid.UUID


ChartLabel = Annotated[str, Field(max_length=500)]
ChartValues = Annotated[list[float | None], Field(min_length=1, max_length=50)]


class SlideChartEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    kind: Literal["replace_chart_data"]
    slide_id: int = Field(ge=1)
    shape_id: int = Field(ge=1)
    expected_categories: list[ChartLabel] = Field(min_length=1, max_length=50)
    expected_series: list[ChartLabel] = Field(min_length=1, max_length=8)
    categories: list[ChartLabel] = Field(min_length=1, max_length=50)
    values: list[ChartValues] = Field(min_length=1, max_length=8)


SlideOperation = SlideEdit | SlideImageEdit | SlideChartEdit
_CATEGORY_CHARTS = {
    XL_CHART_TYPE.BAR_CLUSTERED,
    XL_CHART_TYPE.BAR_STACKED,
    XL_CHART_TYPE.COLUMN_CLUSTERED,
    XL_CHART_TYPE.COLUMN_STACKED,
    XL_CHART_TYPE.LINE,
    XL_CHART_TYPE.LINE_MARKERS,
    XL_CHART_TYPE.PIE,
    XL_CHART_TYPE.DOUGHNUT,
}


def _all_shapes(shapes):
    for shape in shapes:
        yield shape
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _all_shapes(shape.shapes)


def _chart_details(chart):
    supported = len(chart.plots) == 1 and chart.chart_type in _CATEGORY_CHARTS
    if not supported:
        return {"editable": False}
    plot = chart.plots[0]
    if len(plot.categories) > 50 or len(plot.series) > 8 or plot.categories.depth != 1:
        return {"editable": False}
    return {
        "editable": True,
        "categories": [category.label for category in plot.categories],
        "series": [
            {"name": series.name, "values": list(series.values)[:50]} for series in plot.series
        ],
    }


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


def slides_info(
    data: bytes,
    *,
    offset: int = 0,
    limit: int = 6,
    cursor: dict | None = None,
    max_characters: int = 14000,
) -> dict:
    from app.engine.documents.reading import read_window

    deck = _open(data)
    offset = cursor["offset"] if cursor else offset
    slides = []
    for index, slide in enumerate(list(deck.slides)[offset : offset + limit], offset + 1):
        shapes = []
        for shape in _all_shapes(slide.shapes):
            if shape.has_text_frame:
                shapes.append(
                    {
                        "shape_id": shape.shape_id,
                        "paragraphs": [item.text for item in shape.text_frame.paragraphs],
                    }
                )
            elif shape.has_table:
                shapes.append(
                    {
                        "shape_id": shape.shape_id,
                        "table": [[cell.text for cell in row.cells] for row in shape.table.rows],
                    }
                )
            elif shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                shapes.append(
                    {
                        "shape_id": shape.shape_id,
                        "picture": {"sha256": sha256(shape.image.blob).hexdigest()},
                    }
                )
            elif shape.has_chart:
                shapes.append({"shape_id": shape.shape_id, "chart": _chart_details(shape.chart)})
        slides.append(
            {
                "slide_id": slide.slide_id,
                "locator": f"第 {index} 页",
                "shapes": shapes,
                "title": slide.shapes.title.text if slide.shapes.title else "",
            }
        )
    window = read_window(
        slides, offset=offset, cursor=cursor, max_characters=max_characters, total=len(deck.slides)
    )
    return {
        "slide_count": len(deck.slides),
        "slides": window.pop("records"),
        **window,
    }


def edit_slides(
    data: bytes,
    operations: list[SlideOperation],
    images: dict[uuid.UUID, bytes] | None = None,
) -> tuple[bytes, list[dict]]:
    deck = _open(data)
    changes = []
    for op in operations:
        slide = deck.slides.get(op.slide_id)
        matches = (
            [shape for shape in _all_shapes(slide.shapes) if shape.shape_id == op.shape_id]
            if slide
            else []
        )
        if len(matches) != 1:
            raise DocumentError("找不到唯一的 PPT 对象", "ambiguous_target")
        shape = matches[0]
        detail = {"slide_id": op.slide_id, "shape_id": op.shape_id}
        if isinstance(op, SlideImageEdit):
            picture = (images or {}).get(op.image_file_id)
            if (
                not picture
                or shape.shape_type != MSO_SHAPE_TYPE.PICTURE
                or sha256(shape.image.blob).hexdigest() != op.expected_sha256
            ):
                raise DocumentError("图片不在授权范围内，或原图摘要不匹配", "ambiguous_target")
            _, relationship = slide.part.get_or_add_image_part(BytesIO(picture))
            shape._element.blipFill.blip.rEmbed = relationship
            detail["kind"] = op.kind
        elif isinstance(op, SlideChartEdit):
            current = _chart_details(shape.chart) if shape.has_chart else {}
            if (
                not current.get("editable")
                or current["categories"] != op.expected_categories
                or [series["name"] for series in current["series"]] != op.expected_series
                or len(op.values) != len(op.expected_series)
                or any(len(values) != len(op.categories) for values in op.values)
            ):
                raise DocumentError("图表类型、原分类或系列不匹配，或数据行列无效")
            if any(
                label.startswith(("=", "{=")) or any(not char.isprintable() for char in label)
                for label in (*op.categories, *op.expected_series)
            ):
                raise DocumentError("图表分类和系列须使用普通文字")
            dataset = CategoryChartData()
            dataset.categories = op.categories
            for name, values in zip(op.expected_series, op.values, strict=True):
                dataset.add_series(name, values)
            shape.chart.replace_data(dataset)
            detail["kind"] = op.kind
        else:
            _replace_slide_text(shape, op)
            detail.update(paragraph=op.paragraph, row=op.row, column=op.column)
        changes.append(detail)
    output = BytesIO()
    deck.save(output)
    return output.getvalue(), changes


def _replace_slide_text(shape, op):
    frame = shape.text_frame if shape.has_text_frame else None
    if op.row is not None or op.column is not None:
        if not (
            shape.has_table
            and op.row
            and op.column
            and op.row <= len(shape.table.rows)
            and op.column <= len(shape.table.columns)
        ):
            raise DocumentError("找不到 PPT 表格内的目标单元格", "ambiguous_target")
        cell = shape.table.cell(op.row - 1, op.column - 1)
        frame = None if cell.is_spanned else cell.text_frame
    if frame is None or op.paragraph > len(frame.paragraphs):
        raise DocumentError("找不到 PPT 的目标文本框或段落", "ambiguous_target")
    paragraph = frame.paragraphs[op.paragraph - 1]
    runs = [run for run in paragraph.runs if op.old_text in run.text]
    if paragraph.text.count(op.old_text) != 1 or len(runs) != 1:
        raise DocumentError("原文需在目标段落的单一文本片段中唯一匹配", "ambiguous_target")
    runs[0].text = runs[0].text.replace(op.old_text, op.new_text, 1)
