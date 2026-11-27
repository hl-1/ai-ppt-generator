"""PDF text, tables, page transformations and form fields."""

from io import BytesIO
from typing import Literal

import pdfplumber
from pydantic import BaseModel, ConfigDict, Field
from pypdf import PdfReader, PdfWriter, Transformation
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas

from app.engine.documents.common import MAX_PAGES, DocumentError, page_numbers, validate_file


class PdfOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pages: list[int] | None = Field(default=None, max_length=MAX_PAGES)
    degrees: Literal[90, 180, 270] | None = None
    fields: dict[str, str] | None = Field(default=None, max_length=100)
    watermark_text: str | None = Field(default=None, min_length=1, max_length=80)
    watermark_opacity: float = Field(default=0.25, gt=0, le=1)


PdfOperation = Literal["merge", "split", "extract", "rotate", "fill_form", "watermark"]


def open_pdf(data: bytes) -> PdfReader:
    validate_file("pdf", data)
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise DocumentError("请先解除 PDF 的密码保护", "encrypted_pdf")
        if not 1 <= len(reader.pages) <= MAX_PAGES:
            raise DocumentError(f"PDF 必须包含 1–{MAX_PAGES} 页", "page_limit")
        return reader
    except DocumentError:
        raise
    except Exception as error:
        raise DocumentError("无法读取 PDF 文件结构") from error


def pdf_info(
    data: bytes, *, pages: list[int] | None = None, tables: bool = True, offset: int = 0
) -> dict:
    reader = open_pdf(data)
    page_count = len(reader.pages)
    if offset >= page_count:
        return {"page_count": page_count, "pages": [], "next_offset": None}
    selected = (
        page_numbers(pages, page_count, limit=6)
        if pages is not None
        else list(range(offset + 1, min(offset + 6, page_count) + 1))
    )
    result = []
    remaining = 14_000
    try:
        with pdfplumber.open(BytesIO(data)) as pdf:
            for number in selected:
                page = pdf.pages[number - 1]
                full_text = (page.extract_text() or "").replace("\x00", "")
                text = full_text[: min(remaining, 3500)]
                remaining -= len(text)
                extracted = []
                if tables and remaining > 0:
                    for table in page.find_tables()[:6]:
                        rows = []
                        for row in table.extract()[:30]:
                            if remaining <= 0:
                                break
                            values = []
                            for cell in row[:16]:
                                value = (cell or "").replace("\x00", "")[: min(280, remaining)]
                                remaining = max(0, remaining - len(value) - 8)
                                values.append(value)
                            rows.append(values)
                        extracted.append({"bbox": list(table.bbox), "rows": rows})
                        if remaining <= 0:
                            break
                result.append(
                    {
                        "page": number,
                        "locator": f"第 {number} 页",
                        "text": text,
                        "truncated": full_text != text,
                        "tables": extracted,
                    }
                )
    except Exception as error:
        raise DocumentError("无法提取 PDF 文字或表格") from error
    fields = {}
    for name, field in list((reader.get_fields() or {}).items())[:100]:
        fields[str(name)[:300]] = {
            "type": str(field.get("/FT", "")),
            "value": str(field.value)[:500],
        }
    return {
        "page_count": page_count,
        "pages": result,
        "fields": fields,
        "next_offset": selected[-1] if pages is None and selected[-1] < page_count else None,
        "warnings": ["所选页没有可提取文字，扫描件需要 OCR"]
        if not any(item["text"].strip() for item in result)
        else [],
    }


def process_pdf(
    inputs: list[bytes],
    operation: PdfOperation,
    options: PdfOptions,
) -> list[tuple[bytes, dict]]:
    readers = [open_pdf(data) for data in inputs]
    if operation == "merge":
        if len(inputs) < 2 or options.model_fields_set:
            raise DocumentError("合并需要至少两个 PDF，按文件列表顺序合并整份文档")
        count = sum(len(reader.pages) for reader in readers)
        if count > MAX_PAGES:
            raise DocumentError(f"合并结果超过 {MAX_PAGES} 页", "page_limit")
        writer = PdfWriter()
        for reader in readers:
            writer.append(reader, import_outline=False)
        return [(_serialize(writer), {"page_count": count, "operation": operation})]
    if len(inputs) != 1:
        raise DocumentError("该操作只接受一个 PDF")
    reader = readers[0]
    count = len(reader.pages)
    allowed = {
        "rotate": {"pages", "degrees"},
        "fill_form": {"fields"},
        "watermark": {"pages", "watermark_text", "watermark_opacity"},
    }.get(operation, {"pages"})
    if options.model_fields_set - allowed:
        raise DocumentError("该 PDF 操作不支持这些选项")
    if operation == "watermark":
        label = (options.watermark_text or "").strip()
        if not label or any(not char.isprintable() or ord(char) > 0xFFFF for char in label):
            raise DocumentError("请输入一行中文或西文水印文字")
        selected = page_numbers(options.pages, count)
        if len(set(selected)) != len(selected):
            raise DocumentError("请选择不重复的水印页码")
        writer = PdfWriter(clone_from=reader)
        for number in selected:
            page = writer.pages[number - 1]
            box = page.cropbox
            width, height = float(box.width), float(box.height)
            rotation = page.rotation % 360
            if rotation not in {0, 90, 180, 270}:
                raise DocumentError("页面旋转角度无效")
            shift_x = width if rotation in {90, 180} else 0
            shift_y = height if rotation in {180, 270} else 0
            if rotation in {90, 270}:
                width, height = height, width
            mark = _watermark(width, height, label, options.watermark_opacity)
            transform = (
                Transformation()
                .rotate(rotation)
                .translate(float(box.left) + shift_x, float(box.bottom) + shift_y)
            )
            page.merge_transformed_page(mark, transform, over=True)
        return [
            (
                _serialize(writer),
                {
                    "page_count": count,
                    "source_pages": selected,
                    "watermark": label,
                },
            )
        ]
    if operation in {"extract", "split", "rotate"}:
        limit = 12 if operation == "split" else MAX_PAGES
        if operation == "split" and options.pages is None and count > limit:
            raise DocumentError("每次拆分最多 12 页，请指定需要拆分的页码")
        selected = page_numbers(options.pages, count, limit=limit)
        if operation == "rotate":
            if options.degrees is None or len(set(selected)) != len(selected):
                raise DocumentError("请指定旋转角度和不重复的页码")
            writer = PdfWriter(clone_from=reader)
            for page in selected:
                writer.pages[page - 1].rotate(options.degrees)
            return [(_serialize(writer), {"page_count": count, "source_pages": selected})]
        results = []
        for group in [[page] for page in selected] if operation == "split" else [selected]:
            writer = PdfWriter()
            writer.append(reader, pages=[number - 1 for number in group], import_outline=False)
            results.append((_serialize(writer), {"page_count": len(group), "source_pages": group}))
        return results
    fields = reader.get_fields() or {}
    updates = options.fields or {}
    if not updates or any(
        name not in fields or len(value) > 5000 for name, value in updates.items()
    ):
        raise DocumentError("请使用 PDF 中存在的字段名和有效字段值")
    if any(str(fields[name].get("/FT")) not in {"/Tx", "/Btn", "/Ch"} for name in updates):
        raise DocumentError("表单只支持文本、选择和按钮字段", "unsupported_content")
    writer = PdfWriter(clone_from=reader)
    try:
        writer.update_page_form_field_values(list(writer.pages), updates, auto_regenerate=False)
        data = _serialize(writer)
        actual = open_pdf(data).get_fields() or {}
        if any(str(actual[name].value) != value for name, value in updates.items()):
            raise ValueError
    except (KeyError, ValueError, TypeError) as error:
        raise DocumentError("表单未通过回读检查，请确认复选框和选择字段的有效值") from error
    return [(data, {"page_count": count, "fields": sorted(updates)})]


def _watermark(width: float, height: float, label: str, opacity: float):
    font = "Helvetica" if label.isascii() else "STSong-Light"
    if font != "Helvetica":
        pdfmetrics.registerFont(UnicodeCIDFont(font))
    label_width = pdfmetrics.stringWidth(label, font, 1)
    if min(width, height) <= 0 or label_width <= 0:
        raise DocumentError("页面尺寸或水印文字无效")
    size = min(64, min(width, height) * 0.78 / label_width)
    buffer = BytesIO()
    canvas = Canvas(buffer, pagesize=(width, height))
    canvas.setFont(font, size)
    canvas.setFillColorRGB(0.3, 0.3, 0.3)
    canvas.setFillAlpha(opacity)
    canvas.translate(width / 2, height / 2)
    canvas.rotate(30)
    canvas.drawCentredString(0, -size / 3, label)
    canvas.save()
    return PdfReader(buffer).pages[0]


def _serialize(writer: PdfWriter) -> bytes:
    output = BytesIO()
    writer.write(output)
    data = output.getvalue()
    if len(open_pdf(data).pages) != len(writer.pages):
        raise DocumentError("输出 PDF 的页数检查未通过")
    return data
