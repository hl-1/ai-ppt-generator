"""Deterministic visual planning using user-supplied topic evidence."""

from __future__ import annotations

import re
from collections.abc import Mapping

from app.engine.content.outline import EvidenceItem, OutlinePageDraft

VisualType = str

_FIELD_RE = re.compile(
    r"指标：(?P<metric>[^；。]+)；"
    r"分类：(?P<category>[^；。]*)；"
    r"数值：(?P<value>[^；。]+)；"
    r"单位：(?P<unit>[^；。]+)；"
    r"时间：(?P<period>[^；。]+)；"
    r"范围：(?P<scope>[^；。]+)"
)


def topic_visual_evidence(
    sources: Mapping[str, str],
    visual_type: VisualType,
    *,
    used_signatures: set[tuple] | None = None,
) -> list[EvidenceItem]:
    """Extract structured numeric records supplied with the topic."""
    if visual_type not in {"line", "column", "bar", "pie", "combo_chart"}:
        return []

    records: list[EvidenceItem] = []
    for source_ref, text in sources.items():
        for match in _FIELD_RE.finditer(text):
            line = match.group(0).strip()
            fields = match.groupdict()
            records.append(
                EvidenceItem(
                    source_ref=source_ref,
                    quote=line,
                    metric=fields["metric"].strip(),
                    category=fields["category"].strip(),
                    value=fields["value"].strip(),
                    unit=fields["unit"].strip(),
                    period=fields["period"].strip(),
                    scope=fields["scope"].strip(),
                )
            )

    groups: dict[tuple[str, str, str, str], list[EvidenceItem]] = {}
    for item in records:
        key = (
            item.metric,
            item.unit,
            item.scope,
            item.period if visual_type == "pie" else "",
        )
        groups.setdefault(key, []).append(item)

    candidates: list[list[EvidenceItem]] = []
    for items in groups.values():
        if visual_type in {"line", "combo_chart"}:
            if len({item.period for item in items}) >= 2:
                candidates.append(items)
        elif len({item.category for item in items}) >= 2:
            candidates.append(items)

    candidates.sort(
        key=lambda items: (
            -_metric_preference(visual_type, items[0].metric),
            -len(items),
            items[0].metric,
            items[0].period,
            items[0].category,
        )
    )
    if visual_type == "combo_chart":
        for index, left in enumerate(candidates):
            for right in candidates[index + 1 :]:
                if (
                    left[0].metric != right[0].metric
                    and left[0].scope == right[0].scope
                    and {item.period for item in left} == {item.period for item in right}
                    and len(left) + len(right) <= 12
                ):
                    return [*left, *right]
        return []
    for items in candidates:
        signature = (
            tuple((item.metric, item.category, item.period, item.value) for item in items),
        )
        if used_signatures is not None and signature in used_signatures:
            continue
        if used_signatures is not None:
            used_signatures.add(signature)
        return items[:12]
    return []


def _metric_preference(visual_type: VisualType, metric: str) -> int:
    preferred = {
        "pie": ("资源", "结构", "投入", "构成"),
        "bar": ("准备度", "对比", "排名"),
        "column": ("采用率", "能力", "准备度"),
        "line": ("成熟度", "增长", "采用率"),
    }.get(visual_type, ())
    return sum(1 for word in preferred if word in metric)


def normalize_topic_pages(
    pages: list[OutlinePageDraft],
    sources: Mapping[str, str],
) -> list[OutlinePageDraft]:
    """Fill explicit chart data from sources without changing presentation intent."""
    result = []
    for page in pages:
        if (
            page.visual_type in {"line", "column", "bar", "pie", "combo_chart"}
            and not page.evidence
        ):
            page_sources = {ref: sources[ref] for ref in page.source_refs if ref in sources}
            extracted = topic_visual_evidence(page_sources, page.visual_type)
            if extracted:
                page = page.model_copy(update={"evidence": extracted})
        result.append(page)
    return result


def normalize_topic_page(
    page: OutlinePageDraft,
    sources: Mapping[str, str],
) -> OutlinePageDraft:
    """Prepare one edited page without changing its visual intent."""
    return normalize_topic_pages([page], sources)[0]
