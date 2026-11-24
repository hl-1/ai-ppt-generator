"""Internal evidence locators stay in metadata, never on a presentation canvas."""

import re

_REF = r"(?:S\d+\s*[:：]\s*\d+|R:[0-9a-fA-F]{6,64})"
_BRACKET_REF = r"(?:S\d+(?:\s*[:：]\s*\d+)?|R:[0-9a-fA-F]{6,64})"
_GROUP = re.compile(
    r"[\[［【（(]\s*"
    + _BRACKET_REF
    + r"(?:[\s,，;；、–—~～-]+"
    + _BRACKET_REF
    + r")*\s*[\]］】）)]"
)
_BARE = re.compile(r"(?<![A-Za-z0-9_])" + _REF + r"(?![A-Za-z0-9_:])")


def has_internal_refs(text: str) -> bool:
    return bool(_GROUP.search(text) or _BARE.search(text))


def internal_ref_spans(text: str) -> list[tuple[int, int]]:
    spans = sorted(match.span() for pattern in (_GROUP, _BARE) for match in pattern.finditer(text))
    merged = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def image_has_internal_refs(image: dict) -> bool:
    """Inspect the immutable rendered copy, never the evidence/source metadata."""
    repair = image.get("repair", {})
    if repair.get("method") == "local-citation-removal-v1":
        return True  # Recheck outputs made by the incomplete English-only recognizer.
    if repair.get("remaining_internal_refs"):
        return True
    return any(
        has_internal_refs(text)
        for text in [image.get("prompt", ""), *image.get("visible_text", [])]
    )


def page_has_internal_refs(page: dict) -> bool:
    if not page.get("url"):
        return False
    version = next(
        (v for v in reversed(page.get("versions", [])) if v.get("url") == page["url"]),
        page,
    )
    return image_has_internal_refs(version)


def invalidate_internal_ref_images(state: dict) -> list[str]:
    """Keep old pixels and history, but require a new image before delivery."""
    affected = []
    for page in state.get("pages", []):
        page["requires_regeneration"] = page_has_internal_refs(page)
        if not page["requires_regeneration"]:
            continue
        affected.append(page["id"])
        if not state.get("active_run_id"):
            page.update(
                status="failed",
                stage="failed",
                error=page.get("error") or "图片含内部来源编号，可批量修复",
            )
    if state.get("sample_id") in affected:
        state["sample_approved"] = False
        state.pop("approved_sample_version", None)
    if affected and not state.get("active_run_id"):
        state["phase"] = "partial"
    return affected


def without_internal_refs(text: str) -> str:
    text = _BARE.sub("", _GROUP.sub("", text))
    text = re.sub(r"(?m)^\s*(?:来源|参考|Sources?|References?)\s*[:：]\s*[;；、,，]*\s*$", "", text)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def visible_copy(texts: list[str]) -> list[str]:
    result = [clean for text in texts if (clean := without_internal_refs(text))]
    if not result:
        raise ValueError("去除内部来源编号后没有有效上屏文案")
    return result


def repaired_visible_text(texts: list[str], removed_texts: list[str]) -> list[str]:
    """Remove only copy that was verified to be erased along with a whole OCR line."""

    def normalized(text):
        return re.sub(r"[\W_]+", "", without_internal_refs(text))

    removed = {normalized(text) for text in removed_texts} - {""}
    result = []
    for text in texts:
        lines = [
            clean
            for line in text.splitlines()
            if (clean := without_internal_refs(line)) and normalized(clean) not in removed
        ]
        if lines:
            result.append("\n".join(lines))
    return result
