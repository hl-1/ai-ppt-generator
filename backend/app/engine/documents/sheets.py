"""Read and modify scoped XLSX cells with openpyxl."""

from io import BytesIO
from typing import Annotated

from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Font, PatternFill
from openpyxl.utils.cell import coordinate_to_tuple
from pydantic import BaseModel, ConfigDict, Field

from app.engine.documents.common import DocumentError, validate_file

CellValue = int | float | bool | Annotated[str, Field(max_length=8000)] | None
CellAddress = Annotated[str, Field(pattern=r"^[A-Z]{1,3}[1-9][0-9]{0,6}$")]


class BookSheet(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    name: str = Field(min_length=1, max_length=31)
    rows: list[list[CellValue]] = Field(min_length=1, max_length=600)
    header_row: bool = True
    chart_title: str | None = Field(default=None, max_length=100)


class BookContent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sheets: list[BookSheet] = Field(min_length=1, max_length=12)


class CellEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    sheet: str
    cell: CellAddress
    expected_value: CellValue
    value: CellValue
    number_format: str | None = Field(default=None, max_length=100)


def open_sheet(data: bytes, *, read_only=False, data_only=False):
    validate_file("xlsx", data)
    try:
        return load_workbook(
            BytesIO(data),
            read_only=read_only,
            data_only=data_only,
            keep_links=False,
        )
    except Exception as error:
        raise DocumentError("无法读取 Excel 工作簿") from error


def _value(value):
    if (
        isinstance(value, str)
        and value.startswith("=")
        and any(token in value.upper() for token in ("[", "|", "WEBSERVICE(", "RTD(", "HYPERLINK("))
    ):
        raise DocumentError("公式必须引用工作簿内的数据")
    return value


def create_sheet(content: BookContent) -> bytes:
    book = Workbook()
    book.remove(book.active)
    for item in content.sheets:
        if item.name.lower() in (name.lower() for name in book.sheetnames):
            raise DocumentError("工作表名称不能重复")
        if any(char in item.name for char in "\\/?*[]:"):
            raise DocumentError("工作表名称不合法")
        sheet = book.create_sheet(item.name)
        if any(len(row) > 32 for row in item.rows):
            raise DocumentError("工作表每行最多 32 列")
        for row in item.rows:
            sheet.append([_value(value) for value in row])
        if item.header_row:
            sheet.freeze_panes = "A2"
            for cell in sheet[1]:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill(patternType="solid", fgColor="234A66")
            sheet.print_title_rows = "1:1"
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.fitToWidth = 1
        sheet.page_setup.fitToHeight = 0
        if item.chart_title:
            if sheet.max_row < 2 or sheet.max_column < 2 or not item.header_row:
                raise DocumentError("柱状图需要标题行、分类列和至少一列数值")
            chart = BarChart()
            chart.title = item.chart_title
            chart.add_data(
                Reference(
                    sheet, min_col=2, max_col=sheet.max_column, min_row=1, max_row=sheet.max_row
                ),
                titles_from_data=True,
            )
            chart.set_categories(Reference(sheet, min_col=1, min_row=2, max_row=sheet.max_row))
            sheet.add_chart(chart, "A" + str(sheet.max_row + 3))
    return _save(book)


def _save(book) -> bytes:
    output = BytesIO()
    book.save(output)
    return output.getvalue()


def sheet_info(
    data: bytes,
    *,
    sheet_name: str | None = None,
    offset: int = 0,
    cursor: dict | None = None,
    max_characters: int = 14000,
) -> dict:
    from app.engine.documents.reading import read_window

    book = open_sheet(data, read_only=True)
    computed = None
    try:
        if sheet_name is not None and sheet_name not in book.sheetnames:
            raise DocumentError("找不到指定工作表")
        sheet = book[sheet_name or book.sheetnames[0]]
        offset = cursor["offset"] if cursor else offset
        rows = []
        end = min(sheet.max_row or offset + 30, offset + 30)
        max_columns = sheet.max_column or 1
        if end > offset:
            computed = open_sheet(data, read_only=True, data_only=True)
            window = {"min_row": offset + 1, "max_row": end, "max_col": max_columns}
            for row, cached in zip(
                sheet.iter_rows(**window), computed[sheet.title].iter_rows(**window), strict=True
            ):
                rows.append(
                    [
                        {
                            "cell": cell.coordinate,
                            "value": cell.value
                            if isinstance(cell.value, (str, int, float, bool, type(None)))
                            else str(cell.value),
                            **(
                                {
                                    "cached_value": value.value
                                    if isinstance(value.value, (str, int, float, bool, type(None)))
                                    else str(value.value)
                                }
                                if cell.data_type == "f"
                                else {}
                            ),
                        }
                        for cell, value in zip(row, cached, strict=True)
                        if cell.value is not None
                    ]
                )
        window = read_window(
            [{"row": offset + i + 1, "cells": row} for i, row in enumerate(rows)],
            offset=offset,
            cursor=cursor,
            max_characters=max_characters,
            total=sheet.max_row or 0,
        )
        visible = [record.get("cells", record) for record in window.pop("records")]
        return {
            "sheets": book.sheetnames,
            "sheet": sheet.title,
            "rows": visible,
            **window,
            "warnings": ["公式按原式读取。缓存值由电子表格应用计算。"],
        }
    finally:
        book.close()
        if computed is not None:
            computed.close()


def _read_value(value):
    return value if isinstance(value, (int, float, bool)) or value is None else str(value)[:1600]


def sheet_structure(data: bytes) -> dict:
    book = open_sheet(data, read_only=True, data_only=True)
    errors = []
    truncated = False
    try:
        for sheet in book.worksheets:
            truncated |= (sheet.max_row or 0) > 1000 or (sheet.max_column or 0) > 64
            if not sheet.max_row or not sheet.max_column:
                continue
            for row in sheet.iter_rows(
                max_row=min(sheet.max_row, 1000), max_col=min(sheet.max_column, 64)
            ):
                errors.extend(
                    f"{sheet.title}!{cell.coordinate} {cell.value}"
                    for cell in row
                    if cell.data_type == "e" and len(errors) < 30
                )
            if len(errors) >= 30:
                break
        return {
            "sheets": book.sheetnames,
            "cached_formula_errors": errors[:30],
            "range_limited": truncated,
        }
    finally:
        book.close()


def edit_sheet(data: bytes, operations: list[CellEdit]) -> tuple[bytes, list[dict]]:
    book = open_sheet(data)
    changes = []
    for op in operations:
        row, column = coordinate_to_tuple(op.cell)
        if op.sheet not in book.sheetnames or row > 1_048_576 or column > 16_384:
            raise DocumentError("找不到目标工作表或单元格", "ambiguous_target")
        sheet = book[op.sheet]
        cell = sheet[op.cell]
        if cell.value != op.expected_value or cell.__class__.__name__ == "MergedCell":
            raise DocumentError("单元格原值不匹配或属于合并区域", "ambiguous_target")
        cell.value = _value(op.value)
        if op.number_format is not None:
            cell.number_format = op.number_format
        changes.append({"sheet": op.sheet, "cell": op.cell, "value": op.value})
    return _save(book), changes
