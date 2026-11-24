"""Background inference tolerates nearby text without flattening complex artwork."""

from io import BytesIO

import pytest
from PIL import Image, ImageChops, ImageDraw

from app.modules.image_decks.local_repair import edit_regions


def png(image):
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def assert_outside_unchanged(before, after, regions):
    difference = ImageChops.difference(before, after)
    for region in regions:
        difference.paste(0, region)
    assert not any(high for _, high in difference.getextrema())


@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
@pytest.mark.parametrize("color", [(251, 249, 246), (30, 50, 70)])
def test_three_selections_ignore_sparse_neighboring_text(mode, color):
    background = (*color, 170) if mode == "RGBA" else color
    source = Image.new(mode, (400, 240), background)
    regions = [(40, 40, 120, 70), (230, 40, 310, 70), (230, 150, 310, 180)]
    draw = ImageDraw.Draw(source)
    ink = (0, 0, 0, 255) if mode == "RGBA" else (0, 0, 0)
    for x0, y0, x1, y1 in regions:
        draw.rectangle((x0 + 5, y0 + 5, x1 - 6, y1 - 6), fill=ink)
    # A few pixels from the line above the third selection polluted its old
    # standard-deviation check, even though almost all samples are background.
    draw.rectangle((235, 147, 244, 149), fill=ink)
    # Small color variations represent the generated slide's paper texture.
    for x in range(230, 310):
        shade = tuple(channel + x % 3 - 1 for channel in color)
        source.putpixel((x, 182), (*shade, 170) if mode == "RGBA" else shade)

    after = Image.open(BytesIO(edit_regions(png(source), regions)))

    assert after.mode == mode
    for region in regions:
        assert after.crop(region).getextrema() == tuple((c, c) for c in background)
    assert_outside_unchanged(source, after, regions)


@pytest.mark.parametrize("pattern", ["split", "texture", "line"])
def test_complex_background_still_requires_an_explicit_color(pattern):
    source = Image.new("RGB", (320, 180), "#f8f6f0")
    region = (100, 60, 180, 90)
    draw = ImageDraw.Draw(source)
    if pattern == "split":
        draw.rectangle((140, 0, 319, 179), fill="navy")
    elif pattern == "texture":
        for y in range(source.height):
            for x in range(source.width):
                if (x + y) % 2:
                    source.putpixel((x, y), (30, 80, 120))
    else:
        draw.line((90, 58, 190, 58), fill="blue", width=3)
    original = png(source)

    with pytest.raises(ValueError, match="复杂背景"):
        edit_regions(original, [region])

    after = Image.open(BytesIO(edit_regions(original, [region], background_color="#123456")))
    assert after.crop(region).getextrema() == ((18, 18), (52, 52), (86, 86))
    assert_outside_unchanged(source, after, [region])
