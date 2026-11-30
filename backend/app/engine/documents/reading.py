"""Bounded, lossless reading windows, including positions inside a long record."""

import hashlib
import json

from app.engine.documents.common import DocumentError


def serialized(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def cursor_scope(*parts):
    return hashlib.sha256(serialized(parts).encode()).hexdigest()[:24]


def validate_cursor(cursor, scope):
    if cursor is None:
        return
    if (
        not isinstance(cursor, dict)
        or cursor.get("scope") != scope
        or any(
            type(cursor.get(k, 0)) is not int or cursor.get(k, 0) < 0
            for k in ("offset", "leaf", "character")
        )
    ):
        raise DocumentError(
            "续读位置与当前文件版本或读取范围不符，请使用上次返回的位置", "invalid_cursor"
        )


def _leaves(value, path=()):
    if isinstance(value, dict) and value:
        for key, child in value.items():
            yield from _leaves(child, (*path, key))
    elif isinstance(value, list) and value:
        for index, child in enumerate(value):
            yield from _leaves(child, (*path, index))
    else:
        yield path, value


def read_window(records, *, offset=0, cursor=None, max_characters=14000, total=None):
    """Records start at offset; cursors never advance past an unread scalar or string.

    Small records retain their original shape. Large records return segments with
    paths into that shape, so table cells, numbers, and paragraph tails remain readable.
    The caller binds the cursor to a file version and selection with a scope hash.
    """
    budget = max(512, max_characters)
    selected, used = [], 2
    continuation = None
    consumed = 0
    for index, record in enumerate(records):
        position = offset + index
        leaf_start = cursor.get("leaf", 0) if cursor and index == 0 else 0
        char_start = cursor.get("character", 0) if cursor and index == 0 else 0
        cost = len(serialized(record)) + 1
        if not leaf_start and not char_start and cost <= budget - used:
            selected.append(record)
            used += cost
            consumed += 1
            continue
        if selected:
            continuation = {"offset": position, "leaf": leaf_start, "character": char_start}
            break
        leaves = list(_leaves(record))
        if leaf_start >= len(leaves):
            raise DocumentError("续读位置超出当前内容，请重新读取该位置", "invalid_cursor")
        fragment = {
            key: record[key] for key in ("id", "locator", "page", "slide_id") if key in record
        }
        fragment.update(segments=[], partial=True)
        used += len(serialized(fragment))
        for leaf_index in range(leaf_start, len(leaves)):
            path, value = leaves[leaf_index]
            start = char_start if leaf_index == leaf_start else 0
            segment = {"path": list(path), "value": value}
            room = (
                budget
                - used
                - len(serialized({"path": list(path), "value": "", "start": start}))
                - 48
            )
            if room < 1:
                continuation = {"offset": position, "leaf": leaf_index, "character": start}
                break
            if isinstance(value, str):
                if start > len(value):
                    raise DocumentError("续读字符位置超出原文", "invalid_cursor")
                # JSON escaping can be larger than the original text.
                length = min(len(value) - start, room)
                segment.update(value=value[start : start + length], start=start)
                while length and len(serialized(segment)) > budget - used - 16:
                    length //= 2
                    segment["value"] = value[start : start + length]
                end = start + length
            elif start:
                raise DocumentError("续读位置不能位于数值内部", "invalid_cursor")
            if len(serialized(segment)) > budget - used - 16:
                continuation = {"offset": position, "leaf": leaf_index, "character": start}
                break
            fragment["segments"].append(segment)
            used += len(serialized(segment)) + 1
            if isinstance(value, str) and end < len(value):
                continuation = {"offset": position, "leaf": leaf_index, "character": end}
                break
        selected.append(fragment)
        if continuation:
            break
        consumed += 1
        # A fragmented record is a complete window even if it was the last record.
        break
    end = offset + consumed
    count = total if total is not None else offset + len(records)
    if continuation is None and end < count:
        continuation = {"offset": end, "leaf": 0, "character": 0}
    return {
        "records": selected,
        "next_offset": continuation["offset"] if continuation else None,
        "next_cursor": continuation,
        "partial": continuation is not None,
        "coverage": {
            "start": offset,
            "next": end,
            "total": count,
            "complete": continuation is None and offset == 0,
        },
    }
