"""A fully erased source footer must not remain required by the visual review."""

import copy
import hashlib
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw, ImageFont

from app.modules.image_decks.citations import repaired_visible_text
from app.modules.image_decks.local_repair import repair_image
from app.modules.image_decks.recovery import _legacy_review_copy, _repair_lineage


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


def test_cleanup_recovers_confirmed_partial_edit_without_losing_provenance(monkeypatch):
    original = {
        "id": "original",
        "url": "/api/v1/media/media/original.png",
        "prompt": "Body [S1:3]",
        "visible_text": ["Body [S1:3]", "Footer"],
        "width": 1280,
        "height": 720,
    }
    partial = {
        **original,
        "id": "partial",
        "url": "/api/v1/media/media/partial.png",
        "visible_text": ["Body [S1:3]", ""],
        "repair": {
            "method": "local-chat-edit-v2",
            "original_version": "original",
            "confirmed_by_user": True,
            "remaining_internal_refs": True,
            "outside_pixels_unchanged": True,
        },
    }
    cleaned = {
        **partial,
        "id": "cleaned",
        "url": "/api/v1/media/media/cleaned.png",
        "prompt": "Body",
        "visible_text": ["Body"],
        "sha256": "verified",
        "repair": {
            "method": "local-citation-removal-v2",
            "original_version": "partial",
            "removed_texts": [],
            "outside_pixels_unchanged": True,
        },
    }
    edit = SimpleNamespace(
        id="edit",
        input={
            "image_action": "edit",
            "targets": ["page"],
            "slide_id": "page",
            "original": original,
        },
        result={
            "page_id": "page",
            "preview_url": partial["url"],
            "applied_version_id": "partial",
            "operations": [{"original_texts": ["Footer"], "replacement_text": ""}],
        },
    )
    cleanup = SimpleNamespace(
        id="cleanup",
        input={"image_action": "repair", "targets": ["page"], "originals": {"page": partial}},
        result={},
    )
    page = {"id": "page", "local_repair_result": {"version_id": "cleaned", "run_id": "cleanup"}}
    monkeypatch.setattr("app.modules.image_decks.recovery._image_digest", lambda _: "verified")
    for review_only in (False, True):
        lineage = _repair_lineage(page, cleaned, [cleanup, edit], allow_edits=review_only)
        assert lineage["original"] == original
        assert lineage["versions"] == {"original", "partial", "cleaned"}
    # A confirmed partial edit is valid history, but tampered history stays ineligible.
    tampered = copy.deepcopy(cleanup)
    tampered.input["originals"]["page"]["prompt"] = "Changed content"
    assert _repair_lineage(page, cleaned, [tampered, edit], allow_edits=True) is None
    partial["repair"]["confirmed_by_user"] = False
    assert _repair_lineage(page, cleaned, [cleanup, edit], allow_edits=True) is None


@pytest.mark.parametrize("fully_erased", [True, False])
def test_selection_review_removes_only_fully_covered_original_text(monkeypatch, fully_erased):
    data, _ = footer_fixture()
    original = {
        "id": "original",
        "url": "/api/v1/media/media/original.png",
        "width": 1280,
        "height": 720,
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    version = {
        "visible_text": ["Body", "来源：（表格，行45）；《设计理念》"],
        "repair": {"method": "local-chat-edit-v2", "original_version": "original"},
    }
    line = {"text": "（表格，行45）；", "box": [0.1, 0.9, 0.2, 0.95]}
    monkeypatch.setattr("app.modules.image_decks.recovery.load_image", lambda _: data)
    monkeypatch.setattr("app.infrastructure.ocr.recognize_slide", lambda _: [line])
    regions = [[120, 640, 260 if fully_erased else 190, 690]]
    assert _legacy_review_copy({"versions": [original]}, version, regions) == (
        ["Body", "来源：《设计理念》"] if fully_erased else version["visible_text"]
    )
