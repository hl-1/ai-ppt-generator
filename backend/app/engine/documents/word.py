"""Read, create and apply narrowly scoped Word edits using python-docx."""

import re
from io import BytesIO
from typing import Annotated, Literal

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt
from docx.table import Table
from docx.text.paragraph import Paragraph
from pydantic import BaseModel, ConfigDict, Field

from app.engine.documents.common import DocumentError, validate_file

HEADING_STYLE = re.compile(r"^(?:Heading|标题)\s*(\d+)$", re.IGNORECASE)


class Block(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["heading", "paragraph", "table", "image", "page_break"]
    text: str = Field(default="", max_length=12000)
    level: int = Field(default=1, ge=1, le=6)
    rows: list[list[str]] | None = Field(default=None, max_length=300)
    file_id: str | None = None


class WordContent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="", max_length=200)
    header: str = Field(default="", max_length=200)
    footer: str = Field(default="", max_length=200)
    table_of_contents: bool = False
    blocks: list[Block] = Field(min_length=1, max_length=300)


class ReplaceText(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_id: str = Field(pattern=r"^(p\d+|t\d+\.r\d+\.c\d+\.p\d+)$")
    old_text: Annotated[str, Field(min_length=1, max_length=6000)]
    new_text: Annotated[str, Field(max_length=6000)]


def open_word(data: bytes):
    validate_file("docx", data)
    try:
        return Document(BytesIO(data))
    except Exception as error:
        raise DocumentError("无法读取 Word 文档结构") from error


def _objects(document):
    paragraphs = tables = 0
    for block in document.iter_inner_content():
        if isinstance(block, Paragraph):
            paragraphs += 1
            yield f"p{paragraphs}", block
        elif isinstance(block, Table):
            tables += 1
            yield f"t{tables}", block


def word_info(data: bytes, *, offset: int = 0, limit: int = 80) -> dict:
    document = open_word(data)
    targets = list(_objects(document))
    blocks = []
    remaining = 14_000
    for identifier, block in targets[offset : offset + limit]:
        if isinstance(block, Paragraph):
            style = block.style.name if block.style else ""
            heading = HEADING_STYLE.fullmatch(style)
            text = block.text
            if len(text) > remaining and blocks and remaining < 200:
                break
            visible = text[: min(remaining, 6000)]
            item = {"id": identifier, "locator": f"第 {identifier[1:]} 段", "text": visible}
            if visible != text:
                item["truncated"] = True
            if heading or style == "Title":
                item["level"] = int(heading[1]) if heading else 0
            remaining -= len(visible)
        else:
            rows = []
            for r, row in enumerate(block.rows, 1):
                cells = []
                for c, cell in enumerate(row.cells, 1):
                    for p, para in enumerate(cell.paragraphs, 1):
                        if remaining <= 0 or len(cells) >= 20:
                            break
                        visible = para.text[: min(remaining, 700)]
                        cells.append(
                            {
                                "id": f"{identifier}.r{r}.c{c}.p{p}",
                                "text": visible,
                                **({"truncated": True} if visible != para.text else {}),
                            }
                        )
                        remaining -= len(visible) + 20
                    if remaining <= 0 or len(cells) >= 20:
                        break
                rows.append(cells)
                if remaining <= 0 or len(rows) >= 40:
                    break
            item = {
                "id": identifier,
                "locator": f"表 {identifier[1:]}",
                "rows": rows,
                "row_count": len(block.rows),
            }
        blocks.append(item)
        if remaining <= 0:
            break
    next_offset = offset + len(blocks)
    return {"blocks": blocks, "next_offset": next_offset if next_offset < len(targets) else None}


def _serialize(document) -> bytes:
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _toc(paragraph, headings: list[str]) -> None:
    start = OxmlElement("w:fldChar")
    start.set(qn("w:fldCharType"), "begin")
    start.set(qn("w:dirty"), "true")
    paragraph.add_run()._r.append(start)
    instruction = OxmlElement("w:instrText")
    instruction.set(qn("xml:space"), "preserve")
    instruction.text = r' TOC \o "1-3" \h \z \u '
    paragraph.add_run()._r.append(instruction)
    separator = OxmlElement("w:fldChar")
    separator.set(qn("w:fldCharType"), "separate")
    paragraph.add_run()._r.append(separator)
    paragraph.add_run("\n".join(headings))
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    paragraph.add_run()._r.append(end)


def create_word(
    content: WordContent, *, template: bytes | None = None, images: dict[str, bytes] | None = None
) -> bytes:
    document = open_word(template) if template else Document()
    if template:
        document._body.clear_content()
    else:
        for name in (
            "Normal",
            "Title",
            "Subtitle",
            "Caption",
            *(f"Heading {level}" for level in range(1, 7)),
        ):
            style = document.styles[name]
            style.font.name = "Noto Sans CJK SC"
            fonts = style.element.get_or_add_rPr().rFonts
            fonts.set(qn("w:eastAsia"), "Noto Sans CJK SC")
            for attribute in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
                fonts.attrib.pop(qn(f"w:{attribute}"), None)
        document.styles["Normal"].font.size = Pt(11)
    if content.title:
        document.add_heading(content.title, 0)
    section = document.sections[0]
    for value, part in ((content.header, section.header), (content.footer, section.footer)):
        if value:
            part.paragraphs[0].text = value
    if content.table_of_contents:
        document.add_paragraph("目录", style="Subtitle")
        _toc(
            document.add_paragraph(),
            [
                block.text
                for block in content.blocks
                if block.kind == "heading" and block.level <= 3
            ],
        )
        update = OxmlElement("w:updateFields")
        update.set(qn("w:val"), "true")
        document.settings.element.append(update)
    for block in content.blocks:
        if block.kind == "heading" and block.text.strip():
            document.add_heading(block.text, block.level)
        elif block.kind == "paragraph" and block.text.strip():
            document.add_paragraph(block.text)
        elif block.kind == "page_break":
            document.add_page_break()
        elif block.kind == "table" and block.rows:
            width = len(block.rows[0])
            if not 1 <= width <= 16 or any(
                len(row) != width or any(len(cell) > 5000 for cell in row) for row in block.rows
            ):
                raise DocumentError("表格必须为矩形，最多 16 列，每格最多 5000 字符")
            table = document.add_table(rows=0, cols=width)
            table.style = "Table Grid"
            for index, values in enumerate(block.rows):
                row = table.add_row()
                if index == 0:
                    row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
                for cell, value in zip(row.cells, values, strict=True):
                    cell.text = value
        elif block.kind == "image" and (image := (images or {}).get(block.file_id or "")):
            max_width = section.page_width - section.left_margin - section.right_margin
            document.add_picture(BytesIO(image), width=min(max_width, Inches(5.8)))
            if block.text:
                document.add_paragraph(block.text, style="Caption")
        else:
            raise DocumentError("段落缺少内容、表格为空或插图未授权", "invalid_arguments")
    return _serialize(document)


def _replace(paragraph: Paragraph, operation: ReplaceText) -> None:
    # Preserve markup by touching only text in ordinary runs covered by the match.
    if any(child.tag not in {qn("w:pPr"), qn("w:r")} for child in paragraph._p):
        raise DocumentError("目标包含链接、修订或字段，无法安全编辑", "unsupported_content")
    runs = paragraph.runs
    text = "".join(run.text for run in runs)
    start = text.find(operation.old_text)
    if start < 0 or text.find(operation.old_text, start + 1) != -1:
        raise DocumentError("目标中没有唯一匹配的原文，请核对定位和文字", "ambiguous_target")
    end = start + len(operation.old_text)
    position = 0
    inserted = False
    for run in runs:
        original = run.text
        run_end = position + len(original)
        if original and position < end and run_end > start:
            if any(node.tag not in {qn("w:rPr"), qn("w:t")} for node in run._r):
                raise DocumentError("目标包含非普通文字，无法安全编辑", "unsupported_content")
            left, right = max(start - position, 0), min(end - position, len(original))
            run.text = original[:left] + ("" if inserted else operation.new_text) + original[right:]
            inserted = True
        position = run_end


def edit_word(data: bytes, operations: list[ReplaceText]) -> tuple[bytes, list[dict]]:
    document = open_word(data)
    objects = dict(_objects(document))
    changed = []
    for operation in operations:
        key, *coordinates = operation.target_id.split(".")
        try:
            target = objects[key]
            if coordinates:
                r, c, p = (int(value[1:]) - 1 for value in coordinates)
                if min(r, c, p) < 0:
                    raise IndexError
                target = target.rows[r].cells[c].paragraphs[p]
            if not isinstance(target, Paragraph):
                raise IndexError
        except (KeyError, IndexError, AttributeError) as error:
            raise DocumentError("未找到目标段落或单元格", "ambiguous_target") from error
        _replace(target, operation)
        changed.append({"target_id": operation.target_id, "final_text": target.text})
    return _serialize(document), changed


def word_structure(data: bytes) -> dict:
    document = open_word(data)
    paragraphs = [
        block.text.strip() for _, block in _objects(document) if isinstance(block, Paragraph)
    ]
    headings = [
        block.text
        for _, block in _objects(document)
        if isinstance(block, Paragraph)
        and block.style
        and (HEADING_STYLE.fullmatch(block.style.name) or block.style.name == "Title")
    ]
    return {
        "heading_count": len(headings),
        "headings": headings[:100],
        "table_count": len(document.tables),
        "image_count": len(document.inline_shapes),
        "paragraph_count": len(paragraphs),
        "has_content": bool(any(paragraphs) or document.tables or document.inline_shapes),
    }
