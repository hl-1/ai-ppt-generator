"""Use local OCR for selected PDF pages without a text layer."""

import asyncio

from app.engine.documents.common import DocumentError
from app.engine.documents.render import DocumentRenderer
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
        try:
            async with asyncio.timeout(20):
                observations = await asyncio.to_thread(
                    ocr.recognize, images[page["page"]], chinese=True, workspace=renderer.workspace
                )
        except (OSError, ValueError, TimeoutError):
            page["ocr"] = "failed"
            continue
        lines = sorted(observations, key=lambda line: (line["box"][1], line["box"][0]))
        text = "\n".join(line["text"].replace("\x00", "") for line in lines)
        page.update(
            text=text[:3000], truncated=len(text) > 3000, ocr="recognized" if text else "empty"
        )
    result["warnings"] = [
        "扫描页使用本地 OCR，识别结果可能有错字，表格未恢复",
        *(["部分扫描页未识别到文字"] if any(not page["text"] for page in scanned) else []),
    ]
