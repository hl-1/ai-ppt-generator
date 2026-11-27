"""Shared bounds and input validation for the document engine."""

from io import BytesIO
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile

from lxml import etree
from PIL import Image

MAX_FILE = 20 * 1024**2
MAX_PAGES = 160
MAX_PREVIEW = 12
OFFICE_PARTS = {
    "docx": "word/document.xml",
    "xlsx": "xl/workbook.xml",
    "pptx": "ppt/presentation.xml",
}
OFFICE_FORMATS = set(OFFICE_PARTS)
TEXT_FORMATS = {"md", "txt", "html", "tex"}
FORMATS = OFFICE_FORMATS | TEXT_FORMATS | {"pdf", "png", "jpg"}
MIME_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
    "md": "text/markdown; charset=utf-8",
    "txt": "text/plain; charset=utf-8",
    "html": "text/html; charset=utf-8",
    "tex": "application/x-tex; charset=utf-8",
    "png": "image/png",
    "jpg": "image/jpeg",
}


class DocumentError(ValueError):
    def __init__(self, message: str, code: str = "invalid_document", *, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


def file_format(filename: str) -> str:
    extension = PurePosixPath(filename.replace("\\", "/")).suffix.lower().lstrip(".")
    extension = {"markdown": "md", "jpeg": "jpg", "htm": "html", "latex": "tex"}.get(
        extension, extension
    )
    if extension not in FORMATS:
        raise DocumentError(
            "支持 DOCX、PPTX、XLSX、PDF、Markdown、TXT、HTML、LaTeX、PNG 和 JPEG",
            "unsupported_format",
        )
    return extension


def validate_file(kind: str, data: bytes) -> None:
    if not 0 < len(data) <= MAX_FILE:
        raise DocumentError("文件为空或超过 20 MB")
    if kind in OFFICE_FORMATS:
        _validate_package(kind, data)
    elif kind == "pdf" and not data.startswith(b"%PDF-"):
        raise DocumentError("文件不是有效的 PDF")
    elif kind in TEXT_FORMATS:
        try:
            if "\x00" in data.decode("utf-8-sig"):
                raise UnicodeError
        except UnicodeError as error:
            raise DocumentError("文本文件必须使用 UTF-8 编码") from error
    elif kind in {"png", "jpg"}:
        try:
            with Image.open(BytesIO(data), formats=["PNG" if kind == "png" else "JPEG"]) as image:
                if image.width * image.height > 20_000_000:
                    raise DocumentError("插图像素数超过限制")
                image.verify()
        except (OSError, SyntaxError, Image.DecompressionBombError) as error:
            raise DocumentError("无法读取插图") from error


def _validate_package(kind: str, data: bytes) -> None:
    label = kind.upper()
    try:
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            names = set(archive.namelist())
            if (
                len(entries) != len(names)
                or len(entries) > 1500
                or sum(entry.file_size for entry in entries) > 96 * 1024**2
            ):
                raise DocumentError(f"{label} 解压大小或文件数量超过限制")
            if not {OFFICE_PARTS[kind], "[Content_Types].xml"} <= names:
                raise DocumentError(f"文件不是有效的 {label}")
            for name in names:
                lower = name.lower()
                # PPT charts commonly embed an XLSX workbook; preserve those.
                if (
                    "vbaproject" in lower
                    or "/activex/" in lower
                    or lower.startswith("xl/externallinks/")
                    or (
                        "/embeddings/" in lower and not (kind == "pptx" and lower.endswith(".xlsx"))
                    )
                ):
                    raise DocumentError(
                        f"{label} 含有宏、ActiveX 或不受支持的嵌入对象", "unsupported_content"
                    )
                if name.endswith(".rels"):
                    xml = etree.fromstring(
                        archive.read(name),
                        etree.XMLParser(resolve_entities=False, no_network=True),
                    )
                    for rel in xml:
                        if rel.get("TargetMode") == "External" and not (
                            rel.get("Type") or ""
                        ).endswith("/hyperlink"):
                            raise DocumentError(f"{label} 含有外部链接资源", "unsupported_content")
    except (BadZipFile, etree.XMLSyntaxError, RuntimeError) as error:
        raise DocumentError(f"无法读取 {label} 文件") from error


def page_numbers(pages: list[int] | None, count: int, *, limit: int = MAX_PAGES) -> list[int]:
    selected = list(range(1, min(count, limit) + 1)) if pages is None else pages
    if not selected or len(selected) > limit or any(not 1 <= page <= count for page in selected):
        raise DocumentError(f"请选择 1–{count} 页范围内的页面，每次最多 {limit} 页")
    return selected
