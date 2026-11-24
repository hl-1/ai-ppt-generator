"""Local repair must preserve neighboring content and refuse uncertain edits."""

from io import BytesIO

import pytest
from PIL import Image, ImageChops, ImageDraw, ImageFont

from app.infrastructure.ocr import _tesseract_lines
from app.modules.image_decks.local_repair import citation_regions, repair_image

SIZE = (1280, 720)
BOX = (60, 650, 150, 680)


def citation_png(*, complex_background=False):
    image = Image.new("RGB", SIZE, "white")
    draw = ImageDraw.Draw(image)
    draw.text(
        (80, 80), "Keep the title and layout", fill="navy", font=ImageFont.load_default(size=40)
    )
    draw.rectangle((650, 240, 1100, 550), fill="orange")
    draw.text((62, 650), "[S1:3]", fill="black", font=ImageFont.load_default(size=26))
    if complex_background:
        draw.line((50, 648, 165, 648), fill="blue", width=3)
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def recognize_fixture(data):
    with Image.open(BytesIO(data)) as image:
        dark = image.crop(BOX).convert("L").getextrema()[0] < 50
    return [citation_line()] if dark else []


def citation_line(**changes):
    x0, y0, x1, y1 = BOX
    return {
        "text": "[S1:3]",
        "confidence": 0.99,
        "box": [x0 / SIZE[0], y0 / SIZE[1], x1 / SIZE[0], y1 / SIZE[1]],
        **changes,
    }


def test_local_repair_removes_only_the_number_pixels():
    original = citation_png()
    result = repair_image(original, recognizer=recognize_fixture)
    assert result["regions"] == [(58, 648, 152, 682)]
    assert recognize_fixture(result["data"]) == []
    a, b = (Image.open(BytesIO(data)).convert("RGB") for data in (original, result["data"]))
    difference = ImageChops.difference(a, b)
    assert difference.getbbox() is not None
    for region in result["regions"]:
        difference.paste((0, 0, 0), region)
    assert difference.getbbox() is None
    assert a.crop((0, 0, 1280, 640)).tobytes() == b.crop((0, 0, 1280, 640)).tobytes()


@pytest.mark.parametrize("case", ["low-confidence", "complex-background", "missing", "residual"])
def test_uncertain_repairs_never_return_modified_pixels(case):
    data = citation_png(complex_background=case == "complex-background")
    def recognizer(data):
        if case == "low-confidence":
            return [citation_line(confidence=0.4)]
        if case == "missing":
            return []
        if case == "residual":
            return [citation_line()]
        return recognize_fixture(data)
    with pytest.raises(ValueError):
        repair_image(data, recognizer=recognizer)


def test_inline_locator_requires_distinct_boxes_from_body_text():
    line = citation_line(
        text="Keep title [S1:3]",
        characters=[
            {"text": "Keep title ", "box": [0.05, 0.90, 0.15, 0.95]},
            {"text": "[S1:3]", "box": [0.18, 0.90, 0.23, 0.95]},
        ],
    )
    regions = citation_regions([line], SIZE)
    assert len(regions) == 1
    assert regions[0][0] > 0.15 * SIZE[0]
    line["characters"][0]["box"] = line["characters"][1]["box"]
    with pytest.raises(ValueError, match="重叠"):
        citation_regions([line], SIZE)
    line.pop("characters")
    with pytest.raises(ValueError, match="无法准确分离"):
        citation_regions([line], SIZE)


def test_tesseract_split_locator_is_joined_without_erasing_neighboring_words():
    tsv = "level\tpage_num\tblock_num\tpar_num\tline_num\tleft\ttop\twidth\theight\tconf\ttext\n"
    for x, width, word in [(60, 80, "Title"), (180, 40, "[S1:"), (220, 20, "3]")]:
        tsv += f"5\t1\t1\t1\t1\t{x}\t650\t{width}\t28\t98\t{word}\n"
    lines = _tesseract_lines(tsv, SIZE)
    assert lines[0]["text"] == "Title [S1: 3]"
    assert citation_regions(lines, SIZE) == [(178, 648, 242, 680)]
    lines[0]["text"] = "Title[S1:3]"
    lines[0]["characters"] = [{"text": "Title[S1:3]", "box": [0.1, 0.9, 0.2, 0.95]}]
    with pytest.raises(ValueError, match="无法准确分离"):
        citation_regions(lines, SIZE)
