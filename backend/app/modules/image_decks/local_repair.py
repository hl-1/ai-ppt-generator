"""Erase verified citation boxes locally, keeping all other pixels unchanged."""

import math
import re
from io import BytesIO
from statistics import median, pstdev

from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFont

from app.infrastructure.ocr import recognize_slide as recognize
from app.modules.image_decks.citations import (
    has_internal_refs,
    internal_ref_spans,
    without_internal_refs,
)

EMPTY_SOURCE = re.compile(r"(?:来源|参考|Sources?|References?)\s*[:：]\s*[;；、,，]*\s*$", re.I)
SUSPICIOUS_REF = re.compile(r"[\[［【]\s*(?:[S5s]?\s*\d*\s*[:：]\s*\d+)\s*[\]］】]")


def repair_spans(text: str, box: list[float]) -> list[tuple[int, int]]:
    spans = internal_ref_spans(text)
    if box[1] > 0.75 and EMPTY_SOURCE.fullmatch(text.strip()):
        return [(0, len(text))]
    # Merge adjacent locators and separators so OCR word boxes shared by two
    # references or punctuation do not force a false overlap with body text.
    merged = []
    for start, end in spans:
        if merged and not text[merged[-1][1] : start].strip(" \t,，;；、"):
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    if (
        merged
        and box[1] > 0.75
        and re.match(r"^(?:来源|参考|Sources?|References?)\s*[:：]", text, re.I)
    ):
        # A dedicated footer is entirely citation metadata, including titles.
        return [(0, len(text))]
    return merged


def remaining_artifacts(lines: list[dict]) -> list[str]:
    return [
        line["text"]
        for line in lines
        if has_internal_refs(line["text"])
        or SUSPICIOUS_REF.search(line["text"])
        or (line["box"][1] > 0.75 and EMPTY_SOURCE.fullmatch(line["text"].strip()))
    ]


def citation_regions(lines: list[dict], size: tuple[int, int]) -> list[tuple[int, int, int, int]]:
    width, height = size
    regions = []
    for line in lines:
        characters = line.get("characters", [])
        text = "".join(c["text"] for c in characters) if characters else line["text"]
        spans = repair_spans(text, line["box"])
        if not spans:
            continue
        if line["confidence"] < 0.85:
            raise ValueError("编号识别置信度不足，需要人工处理，原图已保留")
        remainder = without_internal_refs(text).strip()
        only_refs = (
            spans == [(0, len(text))]
            or not remainder
            or re.fullmatch(r"(?:来源|参考|Sources?|References?)\s*[:：]?", remainder)
        )
        for start, end in spans:
            if only_refs:
                boxes = [line["box"]]
            elif characters:
                boxes = []
                position = 0
                for char in characters:
                    next_position = position + len(char["text"])
                    if next_position > start and position < end:
                        if position < start or next_position > end:
                            raise ValueError("编号与正文无法准确分离，需要人工处理，原图已保留")
                        if char["box"]:
                            boxes.append(char["box"])
                        elif not char["text"].isspace():
                            raise ValueError("编号边界不完整，需要人工处理，原图已保留")
                    position = next_position
            else:
                raise ValueError("编号与正文混排，无法准确分离，需要人工处理，原图已保留")
            if not boxes:
                raise ValueError("无法确定编号边界，需要人工处理，原图已保留")
            x0 = max(0, math.floor(min(b[0] for b in boxes) * width) - 2)
            y0 = max(0, math.floor(min(b[1] for b in boxes) * height) - 2)
            x1 = min(width, math.ceil(max(b[2] for b in boxes) * width) + 2)
            y1 = min(height, math.ceil(max(b[3] for b in boxes) * height) + 2)
            if (x1 - x0) * (y1 - y0) > width * height * 0.025 or y1 - y0 > height * 0.12:
                raise ValueError("识别区域过大，需要人工核对，原图已保留")
            if not only_refs:
                position = 0
                for char in characters:
                    next_position = position + len(char["text"])
                    box = char["box"]
                    if (
                        box
                        and not char["text"].isspace()
                        and (next_position <= start or position >= end)
                    ):
                        # Padding must stop at neighboring text, even when its
                        # box is only one pixel from the locator.
                        if box[2] * width <= x0 + 3:
                            x0 = max(x0, math.ceil(box[2] * width))
                        elif box[0] * width >= x1 - 3:
                            x1 = min(x1, math.floor(box[0] * width))
                        if (
                            x0 < box[2] * width
                            and x1 > box[0] * width
                            and y0 < box[3] * height
                            and y1 > box[1] * height
                        ):
                            raise ValueError("编号边界与正文重叠，需要人工处理，原图已保留")
                    position = next_position
            if (x0, y0, x1, y1) not in regions:
                regions.append((x0, y0, x1, y1))
    return regions


def covered_line_texts(lines, size, regions):
    """Return OCR lines fully contained in the actual edit rectangles."""
    width, height = size
    removed = []
    for line in lines:
        text = "".join(c["text"] for c in line.get("characters", [])) or line["text"]
        left, top, right, bottom = line["box"]
        if any(
            x0 <= left * width
            and y0 <= top * height
            and x1 >= right * width
            and y1 >= bottom * height
            for x0, y0, x1, y1 in regions
        ):
            removed.append(text)
    return removed


def erased_line_texts(lines, size, regions):
    """Record fully erased citation lines for later reviews."""
    citations = []
    for line in lines:
        text = "".join(c["text"] for c in line.get("characters", [])) or line["text"]
        if repair_spans(text, line["box"]) == [(0, len(text))]:
            citations.append(line)
    return covered_line_texts(citations, size, regions)


def _infer_background(pixels: list[tuple[int, ...]]) -> tuple[int, ...]:
    error = "选区周围是复杂背景，请缩小选区或指定背景色后预览"
    if not pixels:
        raise ValueError(error)
    center = tuple(median(channel) for channel in zip(*pixels, strict=True))
    # Nearby glyphs and antialiasing can occupy a small part of the sampling
    # ring. Require a dominant, jointly consistent color instead of rejecting
    # an otherwise uniform background because of a few dark pixels.
    background = [
        pixel
        for pixel in pixels
        if all(abs(value - reference) <= 12 for value, reference in zip(pixel, center, strict=True))
    ]
    if len(background) < len(pixels) * 0.9:
        raise ValueError(error)
    channels = list(zip(*background, strict=True))
    if any(pstdev(channel) > 5 for channel in channels):
        raise ValueError(error)
    return tuple(round(median(channel)) for channel in channels)


def erase_regions(
    data: bytes, regions: list[tuple[int, int, int, int]], *, background_color=None
) -> bytes:
    with Image.open(BytesIO(data)) as source:
        original = source.copy()
    if original.mode not in {"RGB", "RGBA"}:
        raise ValueError("图片色彩模式暂不支持本地修复，原图已保留")
    image = original.copy()
    mask = Image.new("L", original.size)
    for x0, y0, x1, y1 in regions:
        if not (0 <= x0 < x1 <= image.width and 0 <= y0 < y1 <= image.height):
            raise ValueError("编号靠近画面边缘，需要人工核对，原图已保留")
        if (x1 - x0) * (y1 - y0) > image.width * image.height * 0.15:
            raise ValueError("选区过大，请分成较小区域修改")
        ring = []
        for y in range(max(0, y0 - 3), min(image.height, y1 + 3)):
            for x in range(max(0, x0 - 3), min(image.width, x1 + 3)):
                if not (x0 <= x < x1 and y0 <= y < y1):
                    ring.append(original.getpixel((x, y)))
        if background_color:
            background = ImageColor.getrgb(background_color)
            if image.mode == "RGBA":
                background = (*background[:3], 255)
        else:
            background = _infer_background(ring)
        image.paste(background, (x0, y0, x1, y1))
        ImageDraw.Draw(mask).rectangle((x0, y0, x1 - 1, y1 - 1), fill=255)
    outside = ImageChops.difference(original, image)
    outside.paste(0, mask=mask)
    if any(high for _, high in outside.getextrema()):
        raise ValueError("修复区域外像素发生变化，已放弃修复")
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def edit_regions(
    data: bytes,
    regions: list[tuple[int, int, int, int]],
    *,
    replacement_text="",
    font_size=0,
    text_color=None,
    background_color=None,
) -> bytes:
    from app.core.paths import FONTS_DIR

    if not regions or len(regions) > 20:
        raise ValueError("请先选择 1 至 20 个修改区域")
    if not 0 <= font_size <= 200 or len(replacement_text) > 1000:
        raise ValueError("字号或文字长度超出支持范围")
    clean = erase_regions(data, regions, background_color=background_color)
    if not replacement_text:
        return clean
    path = FONTS_DIR / "NotoSansSC-Regular.otf"
    if not path.is_file():
        from pathlib import Path

        path = Path("/System/Library/Fonts/Hiragino Sans GB.ttc")
    if not path.is_file():
        raise ValueError("替换文字所需中文字体尚未安装，请运行项目字体安装脚本")
    with Image.open(BytesIO(data)) as source, Image.open(BytesIO(clean)) as image:
        for region in regions:
            x0, y0, x1, y1 = region
            tile = image.crop(region)
            draw = ImageDraw.Draw(tile)
            color = (
                text_color
                or tuple(
                    round(median(c))
                    for c in zip(
                        *[p for p in source.crop(region).convert("RGB").getdata() if min(p) < 150],
                        strict=True,
                    )
                )
                or "#333333"
            )
            sizes = [font_size] if font_size else range(min(120, tile.height), 7, -1)
            for size in sizes:
                font = ImageFont.truetype(str(path), size)
                bounds = draw.multiline_textbbox((0, 0), replacement_text, font=font, spacing=2)
                if bounds[2] - bounds[0] <= tile.width and bounds[3] - bounds[1] <= tile.height:
                    break
            else:
                raise ValueError("新文字放不进选区，请扩大框选范围、缩短文字或减小字号")
            draw.multiline_text(
                (-bounds[0], -bounds[1]), replacement_text, font=font, fill=color, spacing=2
            )
            image.paste(tile, (x0, y0))
        output = BytesIO()
        image.save(output, format="PNG")
    return output.getvalue()


def repair_image(data: bytes, *, recognizer=None, allow_noop=False) -> dict:
    recognizer = recognizer or recognize
    with Image.open(BytesIO(data)) as image:
        size = image.size
    lines = recognizer(data)
    regions = citation_regions(lines, size)
    if not regions and allow_noop and not remaining_artifacts(recognizer(data)):
        return {"data": data, "regions": [], "width": size[0], "height": size[1], "unchanged": True}
    if not regions:
        raise ValueError("未能可靠定位编号，需要人工核对，原图已保留")
    repaired = erase_regions(data, regions)
    if remaining_artifacts(recognizer(repaired)):
        raise ValueError("复查仍发现内部编号或空来源标签，请框选修复，原图已保留")
    return {
        "data": repaired,
        "regions": regions,
        "width": size[0],
        "height": size[1],
        "removed_texts": erased_line_texts(lines, size, regions),
    }
