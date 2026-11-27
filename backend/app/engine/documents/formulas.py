"""Calculate a values-only copy, then write formula caches into the original XLSX."""

from io import BytesIO
from pathlib import PurePosixPath
from zipfile import ZipFile

from lxml import etree
from openpyxl import Workbook
from openpyxl.formula import Tokenizer
from openpyxl.formula.tokenizer import Token, TokenizerError
from openpyxl.utils.cell import coordinate_to_tuple

from app.engine.documents.common import DocumentError, validate_file
from app.engine.documents.sheets import open_sheet

_SHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_RECALC_LIMIT = 50_000
# These built-ins operate on local cell values and have Calc equivalents.
_FUNCTIONS = set(
    """
    ABS AND AVERAGE AVERAGEIF AVERAGEIFS CEILING CONCAT CONCATENATE COUNT COUNTA COUNTBLANK
    COUNTIF COUNTIFS DATE DAY EXACT FIND FLOOR HLOOKUP IF IFERROR IFNA INDEX INT ISBLANK ISERROR
    ISNA ISNUMBER ISTEXT LEFT LEN LOOKUP LOWER MATCH MAX MEDIAN MID MIN MOD MONTH NOT OR PI POWER
    PRODUCT PROPER REPLACE RIGHT ROUND ROUNDDOWN ROUNDUP SEARCH SIGN SQRT SUBSTITUTE SUM SUMIF
    SUMIFS SUMPRODUCT TEXT TODAY TRIM UPPER VALUE VLOOKUP WEEKDAY YEAR
""".split()
)


def _xml(data):
    return etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True))


def _worksheets(archive):
    targets = {
        rel.get("Id"): rel.get("Target")
        for rel in _xml(archive.read("xl/_rels/workbook.xml.rels"))
        if rel.get("Type", "").endswith("/worksheet")
    }
    return {
        sheet.get("name"): (
            targets[sheet.get(_REL + "id")].lstrip("/")
            if targets[sheet.get(_REL + "id")].startswith("/")
            else str(PurePosixPath("xl") / targets[sheet.get(_REL + "id")])
        )
        for sheet in _xml(archive.read("xl/workbook.xml")).iter(_SHEET + "sheet")
        if sheet.get(_REL + "id") in targets
    }


def _check(formula, locator):
    try:
        tokens = Tokenizer(formula).items
    except TokenizerError as error:
        raise DocumentError(f"{locator} 的公式语法暂不支持重算", "unsupported_formula") from error
    for part in tokens:
        if part.type == Token.FUNC and part.subtype == Token.OPEN:
            if part.value[:-1].upper() in _FUNCTIONS:
                continue
            raise DocumentError(f"{locator} 含有未支持的函数", "unsupported_formula")
        if (
            part.type == Token.OPERAND
            and part.subtype == Token.RANGE
            and any(char in part.value for char in "[]|\\#")
        ):
            raise DocumentError(f"{locator} 含有未支持的引用", "unsupported_formula")


def prepare_calculation(data: bytes):
    original = open_sheet(data, read_only=True)
    copy = Workbook()
    copy.remove(copy.active)
    copy.epoch = original.epoch
    count = 0
    formula_count = 0
    try:
        with ZipFile(BytesIO(data)) as archive:
            paths = _worksheets(archive)
            for sheet in original.worksheets:
                target = copy.create_sheet(sheet.title)
                rows, columns = 1, 1
                for cell in _xml(archive.read(paths[sheet.title])).iter(_SHEET + "c"):
                    row, column = coordinate_to_tuple(cell.get("r"))
                    rows, columns = max(rows, row), max(columns, column)
                count += rows * columns
                if count > _RECALC_LIMIT:
                    raise DocumentError("公式重算最多处理 50,000 个单元格", "cell_limit")
                for row in sheet.iter_rows(max_row=rows, max_col=columns):
                    for cell in row:
                        if cell.value is None:
                            continue
                        if cell.data_type == "f":
                            if not isinstance(cell.value, str):
                                raise DocumentError("暂不支持重算数组公式", "unsupported_formula")
                            _check(cell.value, f"{sheet.title}!{cell.coordinate}")
                            formula_count += 1
                        target[cell.coordinate].value = cell.value
                        target[cell.coordinate].data_type = cell.data_type
        output = BytesIO()
        copy.save(output)
        return output.getvalue(), formula_count
    finally:
        original.close()


def apply_calculated_values(original: bytes, calculated: bytes, expected: int) -> bytes:
    validate_file("xlsx", calculated)
    output = BytesIO()
    saved = 0
    with (
        ZipFile(BytesIO(original)) as source,
        ZipFile(BytesIO(calculated)) as result,
        ZipFile(output, "w") as target,
    ):
        source_paths = _worksheets(source)
        result_paths = _worksheets(result)
        sheets = {path: name for name, path in source_paths.items()}
        strings = []
        if "xl/sharedStrings.xml" in result.namelist():
            strings = [
                "".join(part.text or "" for part in item.iter(_SHEET + "t"))
                for item in _xml(result.read("xl/sharedStrings.xml"))
            ]
        if source_paths.keys() != result_paths.keys():
            raise DocumentError("重算后工作表不匹配", "calculation_failed")
        for entry in source.infolist():
            contents = source.read(entry.filename)
            if name := sheets.get(entry.filename):
                source_xml = _xml(contents)
                result_xml = _xml(result.read(result_paths[name]))
                caches = {
                    cell.get("r"): cell
                    for cell in result_xml.iter(_SHEET + "c")
                    if cell.find(_SHEET + "f") is not None
                }
                changed = False
                for cell in source_xml.iter(_SHEET + "c"):
                    if cell.find(_SHEET + "f") is None:
                        continue
                    calculated_cell = caches.get(cell.get("r"))
                    value = None if calculated_cell is None else calculated_cell.find(_SHEET + "v")
                    if value is None:
                        raise DocumentError(
                            f"未取得 {name}!{cell.get('r')} 的计算结果", "calculation_failed"
                        )
                    kind = calculated_cell.get("t", "n")
                    old_value = cell.find(_SHEET + "v")
                    if old_value is None:
                        old_value = etree.SubElement(cell, _SHEET + "v")
                    if kind == "s":
                        old_value.text = strings[int(value.text)]
                        kind = "str"
                    else:
                        old_value.text = value.text
                    cell.set("t", kind)
                    changed = True
                    saved += 1
                if changed:
                    contents = etree.tostring(source_xml)
            target.writestr(entry, contents)
    if saved != expected:
        raise DocumentError("工作簿公式数与重算结果不匹配", "calculation_failed")
    return output.getvalue()
