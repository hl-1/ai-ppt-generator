"""A fully erased source footer must not remain required by the visual review."""

import hashlib
from io import BytesIO

import pytest
from PIL import Image, ImageDraw, ImageFont

from app.modules.image_decks.citations import repaired_visible_text
from app.modules.image_decks.local_repair import repair_image
from app.modules.image_decks.recovery import _legacy_review_copy


def footer_fixture():
    image = Image.new("RGB", (1280, 720), "white")
    ImageDraw.Draw(image).text(
        (62, 650), "Source: [S1:3] Design", fill="black", font=ImageFont.load_default(size=20)
    )
    output = BytesIO()
    image.save(output, format="PNG")
    line = {
        "text": "Source: [S1:3] Design",
        "confidence": 0.99,
        "box": [60 / 1280, 648 / 720, 300 / 1280, 680 / 720],
    }
    return output.getvalue(), line


def test_cleanup_records_fully_removed_footer_and_updates_visible_copy():
    data, line = footer_fixture()

    def recognize(value):
        with Image.open(BytesIO(value)) as image:
            return [line] if image.crop((60, 648, 300, 680)).getextrema()[0][0] < 50 else []

    result = repair_image(data, recognizer=recognize)
    assert result["removed_texts"] == [line["text"]]
    assert repaired_visible_text(
        ["Keep the actual slide content", "Source: [S1:3] Design"], result["removed_texts"]
    ) == ["Keep the actual slide content"]
    # An unrelated source line must survive, even when another footer was erased.
    assert repaired_visible_text(["Source: Other document"], result["removed_texts"]) == [
        "Source: Other document"
    ]


@pytest.mark.parametrize("fully_erased", [True, False])
def test_legacy_copy_requires_original_pixels_and_recorded_coverage(monkeypatch, fully_erased):
    data, line = footer_fixture()
    original = {
        "id": "original",
        "url": "/api/v1/media/media/original.png",
        "width": 1280,
        "height": 720,
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    version = {
        "id": "cleaned",
        "visible_text": ["Keep content", "Source: Design"],
        "repair": {
            "method": "local-citation-removal-v2",
            "original_version": "original",
            "regions": [(58, 646, 302 if fully_erased else 180, 682)],
        },
    }
    page = {"versions": [original, version]}
    monkeypatch.setattr("app.modules.image_decks.recovery.load_image", lambda _: data)
    monkeypatch.setattr("app.infrastructure.ocr.recognize_slide", lambda _: [line])
    assert _legacy_review_copy(page, version) == (
        ["Keep content"] if fully_erased else version["visible_text"]
    )
    original["sha256"] = "bad-checksum"
    with pytest.raises(ValueError, match="校验不一致"):
        _legacy_review_copy(page, version)
