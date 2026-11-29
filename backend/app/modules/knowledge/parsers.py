"""Full traversal adapters; interactive document read windows are never used as ingestion."""

import hashlib
import re
from html.parser import HTMLParser
from io import BytesIO

from app.engine.documents.common import MAX_PAGES, DocumentError, validate_file

FORMATS = {"txt", "md", "docx", "pdf", "xlsx", "pptx", "html", "tex"}
PARSER_VERSION = "knowledge-v1"
MAX_TEXT = 2_000_000
MAX_NODES = 10_000
MAX_CELLS = 100_000


class Extracted:
    def __init__(self):
        self.nodes = []
        self.warnings = []
        self.characters = 0
        self.partial = False
        self.units = {}

    def warn(self, message):
        if message not in self.warnings:
            self.warnings.append(message)

    def add(self, identifier, kind, locator, text, *, heading="", parent=None, data=None):
        text = str(text).replace("\x00", "")
        if not text.strip():
            return
        if len(text) > 16_000:
            for start in range(0, len(text), 16_000):
                self.add(
                    f"{identifier}:part:{start // 16_000 + 1}",
                    kind,
                    locator,
                    text[start : start + 16_000],
                    heading=heading,
                    parent=parent or identifier,
                    data=data if start == 0 else None,
                )
            return
        remaining = MAX_TEXT - self.characters
        if remaining <= 0 or len(self.nodes) >= MAX_NODES:
            self.partial = True
            self.warn("达到单文件解析上限，部分内容未收录")
            return
        if len(text) > remaining:
            text = text[:remaining]
            self.partial = True
            self.warn("达到单文件文字上限，末尾内容未完整收录")
        self.characters += len(text)
        self.nodes.append(
            {
                "id": identifier,
                "type": kind,
                "locator": locator,
                "heading": heading,
                "parent_id": parent,
                "text": text,
                "data": data or {},
                "sha256": hashlib.sha256(text.encode()).hexdigest(),
            }
        )

    def result(self):
        if not self.nodes:
            raise DocumentError(
                "未提取到可检索文字，请检查文件或扫描件识别能力", "empty_extraction"
            )
        return {
            "nodes": self.nodes,
            "warnings": self.warnings,
            "status": "partial" if self.partial else "ready",
            "coverage": {
                **self.units,
                "nodes": len(self.nodes),
                "characters": self.characters,
                "complete": not self.partial,
            },
        }


class HTMLText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "nav", "noscript"}:
            self.hidden += 1
        if tag in {"p", "div", "br", "li", "tr", "h1", "h2", "h3"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "nav", "noscript"}:
            self.hidden = max(0, self.hidden - 1)
        if tag in {"p", "div", "li", "tr", "h1", "h2", "h3"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def parse_document(kind, raw):
    validate_file(kind, raw)
    result = Extracted()
    if kind in {"txt", "md", "tex", "html"}:
        text = raw.decode("utf-8-sig")
        if kind == "html":
            html = HTMLText()
            html.feed(text)
            text = "".join(html.parts)
            result.warn("HTML 按提取后的正文行定位，未执行脚本或读取外部资源")
        heading, lines = "", text.splitlines()
        for start in range(0, len(lines), 12):
            window = lines[start : start + 12]
            for line in window:
                if re.match(r"^#{1,6}\s", line):
                    heading = line.lstrip("# ").strip()
            result.add(
                f"lines:{start + 1}",
                "text",
                f"第 {start + 1}–{start + len(window)} 行",
                "\n".join(window),
                heading=heading,
            )
        result.units = {"lines": len(lines)}
    elif kind == "docx":
        from docx import Document
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        document = Document(BytesIO(raw))
        heading, paragraphs, tables = "", 0, 0
        for block in document.iter_inner_content():
            if isinstance(block, Paragraph):
                paragraphs += 1
                if block.style and re.match(r"^(Heading|标题)", block.style.name):
                    heading = block.text
                result.add(
                    f"p{paragraphs}",
                    "paragraph",
                    f"第 {paragraphs} 段",
                    block.text,
                    heading=heading,
                )
            elif isinstance(block, Table):
                tables += 1
                rows = [[cell.text for cell in row.cells] for row in block.rows]
                for number, row in enumerate(rows, 1):
                    result.add(
                        f"t{tables}:r{number}",
                        "table",
                        f"表 {tables} 第 {number} 行",
                        " | ".join(rows[0]) + "\n" + " | ".join(row),
                        heading=heading,
                        data={"header": rows[0], "row": row, "row_number": number},
                    )
        result.units = {"paragraphs": paragraphs, "tables": tables}
        result.warn("已读取正文与表格；页眉页脚、批注及嵌入图像未纳入检索")
    elif kind == "pdf":
        import pdfplumber

        from app.engine.documents.pdf import open_pdf

        open_pdf(raw)
        empty = []
        with pdfplumber.open(BytesIO(raw)) as pdf:
            for number, page in enumerate(pdf.pages, 1):
                text = page.extract_text() or ""
                if not text.strip():
                    empty.append(number)
                result.add(f"page:{number}", "page", f"第 {number} 页", text)
                for table_number, table in enumerate(page.extract_tables() or [], 1):
                    rows = [[cell or "" for cell in row] for row in table if row]
                    if not rows:
                        continue
                    for offset in range(1, len(rows), 10):
                        selected = [rows[0], *rows[offset : offset + 10]]
                        result.add(
                            f"page:{number}:table:{table_number}:{offset}",
                            "table",
                            f"第 {number} 页 表 {table_number} "
                            f"第 {offset}–{min(len(rows) - 1, offset + 9)} 行",
                            "\n".join(" | ".join(row) for row in selected),
                            parent=f"page:{number}",
                            data={"rows": selected},
                        )
            result.units = {"pages": len(pdf.pages), "empty_pages": empty}
        if empty:
            result.partial = True
            result.warn("部分页面没有文字层，需 OCR 后补充：" + "、".join(map(str, empty)))
        result.warn("PDF 表格与多栏阅读顺序按提取结果保存，请核对复杂版面")
    elif kind == "xlsx":
        from openpyxl import load_workbook
        from openpyxl.utils import get_column_letter

        book = load_workbook(BytesIO(raw), read_only=True, keep_links=False)
        cached = load_workbook(BytesIO(raw), read_only=True, data_only=True, keep_links=False)
        cells = 0
        try:
            result.units = {"sheets": book.sheetnames, "sheet_ranges": {}}
            for sheet in book.worksheets:
                max_row, max_col = sheet.max_row or 0, sheet.max_column or 0
                result.units["sheet_ranges"][sheet.title] = {"rows": max_row, "columns": max_col}
                if not max_row or not max_col:
                    continue
                row_limit = min(
                    max_row, 20_000, max(0, (MAX_CELLS - cells) // max(1, min(max_col, 256)))
                )
                col_limit = min(max_col, 256)
                if row_limit < max_row or col_limit < max_col:
                    result.partial = True
                    result.warn(f"工作表 {sheet.title} 仅收录前 {row_limit} 行、{col_limit} 列")
                if row_limit == 0:
                    continue
                header = []
                computed = cached[sheet.title].iter_rows(max_row=row_limit, max_col=col_limit)
                for number, (row, values) in enumerate(
                    zip(
                        sheet.iter_rows(max_row=row_limit, max_col=col_limit), computed, strict=True
                    ),
                    1,
                ):
                    data, parts = [], []
                    for cell, value in zip(row, values, strict=True):
                        cells += 1
                        if cell.value is None:
                            continue
                        entry = {"cell": cell.coordinate, "value": str(cell.value)}
                        if cell.data_type == "f":
                            entry.update(
                                cached_value=str(value.value) if value.value is not None else None,
                                calculation="cached_unverified",
                            )
                            result.warn(
                                "公式保留原式与缓存值；缓存未经本次重算，不自动视为已核验结果"
                            )
                        data.append(entry)
                        parts.append(
                            f"{cell.coordinate}: {cell.value}"
                            + (f"（缓存 {value.value}）" if cell.data_type == "f" else "")
                        )
                    if number == 1:
                        header = parts
                    result.add(
                        f"sheet:{sheet.title}:row:{number}",
                        "cells",
                        f"{sheet.title}!A{number}:{get_column_letter(col_limit)}{number}",
                        "表头：" + " | ".join(header) + "\n" + " | ".join(parts) if parts else "",
                        heading=sheet.title,
                        data={"cells": data, "sheet": sheet.title},
                    )
            result.units["cells_visited"] = cells
        finally:
            book.close()
            cached.close()
    elif kind == "pptx":
        from pptx import Presentation

        from app.engine.documents.slides import _all_shapes, _chart_details

        presentation = Presentation(BytesIO(raw))
        if not 1 <= len(presentation.slides) <= MAX_PAGES:
            raise DocumentError(f"演示文稿必须包含 1–{MAX_PAGES} 页")
        for number, slide in enumerate(presentation.slides, 1):
            heading = slide.shapes.title.text if slide.shapes.title else f"第 {number} 页"
            for shape in _all_shapes(slide.shapes):
                locator = f"第 {number} 页 对象 {shape.shape_id}"
                identifier = f"slide:{number}:shape:{shape.shape_id}"
                if shape.has_text_frame:
                    result.add(identifier, "text", locator, shape.text, heading=heading)
                elif shape.has_table:
                    rows = [[cell.text for cell in row.cells] for row in shape.table.rows]
                    result.add(
                        identifier,
                        "table",
                        locator,
                        "\n".join(" | ".join(row) for row in rows),
                        heading=heading,
                        data={"rows": rows},
                    )
                elif shape.has_chart:
                    chart = _chart_details(shape.chart)
                    if chart.get("editable"):
                        result.add(
                            identifier, "chart", locator, str(chart), heading=heading, data=chart
                        )
                    else:
                        result.warn(f"第 {number} 页包含尚不支持的图表，未提取完整数据")
                        result.partial = True
                elif shape.shape_type == 13:
                    result.warn(
                        "图片中的文字与关系尚未自动提取；可搜索范围为可提取文字、数据及讲稿"
                    )
                    result.partial = True
            if slide.has_notes_slide:
                result.add(
                    f"slide:{number}:notes",
                    "notes",
                    f"第 {number} 页 讲稿",
                    slide.notes_slide.notes_text_frame.text,
                    heading=heading,
                )
        result.units = {"slides": len(presentation.slides)}
    return result.result()
