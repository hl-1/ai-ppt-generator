"""Deterministic lexical retrieval, also usable on frozen project snapshots."""

import json
import re
import unicodedata

STOP = {
    "我们",
    "一个",
    "什么",
    "哪些",
    "如何",
    "是否",
    "这个",
    "相关",
    "根据",
    "请问",
    "以及",
    "进行",
    "中的",
    "多少",
}


def normalize(text):
    return unicodedata.normalize("NFKC", text).lower()


def terms(text):
    result = set()
    for word in re.findall(
        r"[a-zA-Z_][a-zA-Z0-9_./-]*|\d+(?:\.\d+)?%?|[\u4e00-\u9fff]+", normalize(text)
    ):
        if re.fullmatch(r"[\u4e00-\u9fff]+", word):
            if len(word) == 1:
                result.add(word)
            else:
                result.update(word[i : i + 2] for i in range(len(word) - 1))
        else:
            result.add(word)
    return sorted(result - STOP)


def score(query, heading, text):
    words = terms(query)
    if not words:
        return 0.0
    title, body = normalize(heading), normalize(text)
    title_hits = sum(word in title for word in words)
    hits = sum(word in body for word in words)
    if not title_hits and not hits:
        return 0.0
    phrase = normalize(query).strip()
    exact = len(phrase) > 1 and (phrase in title or phrase in body)
    numbers = re.findall(r"\d+(?:\.\d+)?", phrase)
    numeric = bool(numbers) and all(number in title or number in body for number in numbers)
    return 4 * title_hits / len(words) + 2 * hits / len(words) + 2 * exact + numeric


def slices(text, size=700, overlap=60):
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):
            boundary = max(
                text.rfind("\n", start + size // 2, end), text.rfind("。", start + size // 2, end)
            )
            if boundary > start:
                end = boundary + 1
        yield start, end, text[start:end]
        if end == len(text):
            break
        start = max(start + 1, end - overlap)


def rank_snapshot(sources, query, limit=8):
    ranked = []
    for source in sources:
        text = source.get("text", "")
        for start, end, excerpt in slices(text):
            weight = score(query, source.get("heading") or "", excerpt)
            if weight:
                ranked.append((weight, source, start, end))
    ranked.sort(key=lambda row: (-row[0], row[1].get("ref", ""), row[2]))
    grouped = {}
    for weight, source, start, end in ranked:
        key = source.get("ref")
        if key not in grouped:
            if len(grouped) >= limit:
                continue
            grouped[key] = {"source": source, "windows": [], "score": weight, "used": 0}
        group = grouped[key]
        if len(group["windows"]) >= 3 or group["used"] >= 2000:
            continue
        if any(start < b and end > a for a, b in group["windows"]):
            continue
        end = min(end, start + 2000 - group["used"])
        group["windows"].append((start, end))
        group["used"] += end - start + 1
    matches, used = [], 2
    for group in grouped.values():
        source, windows = group["source"], sorted(group["windows"])
        entry = {
            **source,
            "text": "\n".join(source["text"][a:b] for a, b in windows),
            "ranges": [list(span) for span in windows],
            "score": group["score"],
        }
        if used + len(json.dumps(entry, ensure_ascii=False)) > 16_000:
            for field in ("tables", "diagrams"):
                if entry.get(field):
                    entry[field] = []
                    entry["warnings"] = ["结构数据超出本次工具预算，需单独回读"]
        cost = len(json.dumps(entry, ensure_ascii=False)) + 2
        if used + cost <= 16_000:
            matches.append(entry)
            used += cost
    return matches


def select_snapshot(sources, query, budget=12_000, section_limit=2000):
    """Select full-source excerpts before truncation; merge each ref only once."""
    query = query + " 预算 成本 收益 风险 结论 指标 计划"
    ranked = []
    for index, source in enumerate(sources):
        windows = list(slices(source.get("text", "")))
        windows.sort(key=lambda w: (-score(query, source.get("heading") or "", w[2]), w[0]))
        best = max((score(query, source.get("heading") or "", w[2]) for w in windows), default=0)
        ranked.append((best, index, source, windows))
    ranked.sort(key=lambda row: (-row[0], row[1]))
    selected, used = [], 2
    for _, index, source, windows in ranked:
        entry = {**source, "text": "", "tables": [], "diagrams": []}
        fixed_cost = len(json.dumps(entry, ensure_ascii=False)) + 2
        room = min(section_limit, budget - used - fixed_cost)
        if room <= 0:
            continue
        chosen, spans, chars = [], [], 0
        for start, end, excerpt in windows:
            if any(start < b and end > a for a, b in spans):
                continue
            excerpt = excerpt[: max(0, room - chars)]
            if not excerpt:
                break
            chosen.append((start, excerpt))
            spans.append((start, end))
            chars += len(excerpt) + 1
        entry["text"] = "\n".join(t for _, t in sorted(chosen))
        # Count all serialized structure, including tables and diagrams.
        for kind in ("tables", "diagrams"):
            for value in source.get(kind, []):
                entry[kind].append(value)
                if used + len(json.dumps(entry, ensure_ascii=False)) + 2 > budget:
                    entry[kind].pop()
                    break
        cost = len(json.dumps(entry, ensure_ascii=False)) + 2
        while entry["text"] and used + cost > budget:
            entry["text"] = entry["text"][: -max(1, used + cost - budget)]
            cost = len(json.dumps(entry, ensure_ascii=False)) + 2
        if used + cost <= budget and (entry["text"] or entry.get("heading")):
            selected.append((index, entry))
            used += cost
    return [entry for _, entry in sorted(selected)]
