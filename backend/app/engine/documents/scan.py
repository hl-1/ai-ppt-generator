"""Use local OCR for selected PDF pages without a text layer."""

import asyncio

from app.engine.documents.common import DocumentError
from app.engine.documents.render import DocumentRenderer
from app.engine.documents.scan_tables import scanned_tables
from app.infrastructure import ocr


async def fill_scanned_pages(result: dict, data: bytes, renderer: DocumentRenderer) -> None:
    scanned = [page for page in result["pages"] if not page["text"].strip()]
    if not scanned:
        return
    if not ocr.available():
        result.setdefault("warnings", []).append("本地 OCR 不可用，扫描页的文字未识别")
        return
    numbers = [page["page"] for page in scanned]
    try:
        _, images = await renderer.render("pdf", data, numbers, scale=2200)
    except DocumentError as error:
        result.setdefault("warnings", []).append(f"扫描页无法渲染：{error}")
        return
    for page in scanned:
        image = images[page["page"]]
        try:
            async with asyncio.timeout(20):
                observations = await asyncio.to_thread(
                    ocr.recognize, image, chinese=True, workspace=renderer.workspace
                )
        except (OSError, ValueError, TimeoutError):
            page["ocr"] = "failed"
            continue
        lines = sorted(observations, key=lambda line: (line["box"][1], line["box"][0]))
        text = "\n".join(line["text"].replace("\x00", "") for line in lines)
        page.update(
            text=text[:3000], truncated=len(text) > 3000, ocr="recognized" if text else "empty"
        )
        tables = await asyncio.to_thread(scanned_tables, image, observations) if text else []
        if tables:
            page["tables"] = tables
        page["ocr_tables"] = "recognized" if tables else "unconfirmed"
    result["warnings"] = [
        "扫描页使用本地 OCR，文字和有明确边框的表格可能有识别误差",
        *(
            ["部分扫描页未确认表格结构，仅返回识别到的文字"]
            if any(page.get("ocr_tables") == "unconfirmed" for page in scanned)
            else []
        ),
        *(["部分扫描页未识别到文字"] if any(not page["text"] for page in scanned) else []),
    ]
