"""Recover the cells of clearly ruled, rectangular grids on scanned pages."""

import re
from bisect import bisect_right
from io import BytesIO

from PIL import Image


def _lines(image, minimum):
    width, height = image.size
    pixels = image.tobytes()
    pattern = re.compile(rb"\xff{%d,}" % minimum)
    for y in range(height):
        for match in pattern.finditer(pixels, y * width, (y + 1) * width):
            yield y, match.start() - y * width, match.end() - 1 - y * width


def _centers(coordinates, tolerance=6):
    edges = []
    for position in coordinates:
        if edges and position - edges[-1][-1] <= tolerance:
            edges[-1].append(position)
        else:
            edges.append([position])
    return [group[len(group) // 2] for group in edges]


def _grids(image):
    width, height = image.size
    groups = []
    for y, left, right in _lines(image, max(60, width // 10)):
        match = next(
            (ys for x1, x2, ys in groups if abs(x1 - left) <= 8 and abs(x2 - right) <= 8),
            None,
        )
        if match is not None:
            match.append(y)
        else:
            groups.append((left, right, [y]))
            if len(groups) > 128:
                return
    vertical = list(_lines(image.transpose(Image.Transpose.TRANSPOSE), max(35, height // 30)))
    for left, right, positions in groups:
        ys = _centers(positions)
        if not 3 <= len(ys) <= 31:
            continue
        xs = _centers(
            x
            for x, top, bottom in vertical
            if left - 8 <= x <= right + 8 and top <= ys[0] + 8 and bottom >= ys[-1] - 8
        )
        if not 3 <= len(xs) <= 17 or abs(xs[0] - left) > 8 or abs(xs[-1] - right) > 8:
            continue
        if min(b - a for a, b in zip(xs, xs[1:], strict=False)) < 18:
            continue
        if min(b - a for a, b in zip(ys, ys[1:], strict=False)) < 14:
            continue
        yield xs, ys


def scanned_tables(png, observations):
    with Image.open(BytesIO(png)) as source:
        width, height = source.size
        image = source.convert("L").point([255 if value < 110 else 0 for value in range(256)])
    tables = []
    for xs, ys in _grids(image):
        cells = [[[] for _ in xs[1:]] for _ in ys[1:]]
        for line in observations:
            if line["confidence"] < 0.4:
                continue
            tokens = line.get("characters") or [line]
            previous = None
            for token in tokens:
                if not token["text"].strip():
                    if previous is not None:
                        previous[1].append(" ")
                    continue
                if not token.get("box"):
                    continue
                left, top, right, bottom = token["box"]
                x, y = (left + right) * width / 2, (top + bottom) * height / 2
                col, row = bisect_right(xs, x) - 1, bisect_right(ys, y) - 1
                if 0 <= row < len(ys) - 1 and 0 <= col < len(xs) - 1:
                    if left * width >= xs[col] - 4 and right * width <= xs[col + 1] + 4:
                        location = (row, col)
                        if previous is None or previous[0] != location:
                            parts = []
                            cells[row][col].append((top, left, parts))
                            previous = (location, parts)
                        previous[1].append(token["text"].replace("\x00", ""))
        # Require recognized content over at least two rows and two columns.
        inhabited = {
            (row, col) for row, line in enumerate(cells) for col, v in enumerate(line) if v
        }
        if len({row for row, _ in inhabited}) < 2 or len({col for _, col in inhabited}) < 2:
            continue
        rows = []
        for line in cells:
            row = []
            for values in line:
                ordered = sorted(values, key=lambda item: (round(item[0], 2), item[1]))
                row.append(" ".join("".join(parts).strip() for _, _, parts in ordered)[:200])
            rows.append(row)
        tables.append(
            {
                "source": "ocr",
                "bbox_normalized": [xs[0] / width, ys[0] / height, xs[-1] / width, ys[-1] / height],
                "rows": rows,
            }
        )
        if len(tables) == 3:
            break
    return tables
