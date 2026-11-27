"""Local OCR only: Apple Vision on macOS, Tesseract on server installations."""

import csv
import hashlib
import io
import json
import math
import platform
import shutil
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

from PIL import Image

from app.core.paths import LOCAL_DIR


def available() -> bool:
    return bool(
        shutil.which("tesseract") or (platform.system() == "Darwin" and shutil.which("clang"))
    )


@lru_cache(maxsize=1)
def _vision_executable() -> Path:
    source = Path(__file__).with_name("recognize.m")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()[:16]
    executable = LOCAL_DIR / "cache" / "ocr" / f"recognize-{digest}"
    if executable.exists():
        return executable
    executable.parent.mkdir(parents=True, exist_ok=True)
    # Some CLT installations select a newer SDK than their linker supports.
    # Try installed SDKs without changing the user's active developer tools.
    selected = subprocess.run(
        ["xcrun", "--show-sdk-path"], capture_output=True, check=True, timeout=10
    )
    sdk = Path(selected.stdout.decode().strip())
    alternatives = sorted(
        (p for p in sdk.parent.glob("MacOSX*.sdk") if not p.is_symlink() and p != sdk),
        reverse=True,
    )
    with tempfile.TemporaryDirectory(dir=executable.parent) as directory:
        output = Path(directory) / "recognize"
        for candidate in [sdk, *alternatives]:
            result = subprocess.run(
                [
                    "clang",
                    "-isysroot",
                    str(candidate),
                    "-fobjc-arc",
                    "-framework",
                    "Foundation",
                    "-framework",
                    "Vision",
                    "-framework",
                    "CoreGraphics",
                    str(source),
                    "-o",
                    str(output),
                ],
                capture_output=True,
                timeout=30,
            )
            if result.returncode == 0:
                output.replace(executable)
                return executable
    raise ValueError("本地文字识别组件无法启动，请检查 Apple 开发工具或安装 Tesseract")


def _tesseract_lines(tsv: str, size: tuple[int, int]) -> list[dict]:
    width, height = size
    lines = {}
    for row in csv.DictReader(io.StringIO(tsv), delimiter="\t"):
        if row["level"] != "5" or not row["text"].strip():
            continue
        x, y, w, h = (int(row[key]) for key in ("left", "top", "width", "height"))
        box = [x / width, y / height, (x + w) / width, (y + h) / height]
        key = tuple(row[key] for key in ("page_num", "block_num", "par_num", "line_num"))
        line = lines.setdefault(key, {"text": "", "confidence": 1, "box": box[:], "characters": []})
        if line["text"]:
            line["text"] += " "
            line["characters"].append({"text": " ", "box": None})
        line["text"] += row["text"]
        # Whole words are the smallest reliable boxes available in TSV.
        line["characters"].append({"text": row["text"], "box": box})
        line["confidence"] = min(line["confidence"], float(row["conf"]) / 100)
        line["box"] = [
            min(line["box"][0], box[0]),
            min(line["box"][1], box[1]),
            max(line["box"][2], box[2]),
            max(line["box"][3], box[3]),
        ]
    return list(lines.values())


@lru_cache(maxsize=1)
def _tesseract_slide_language() -> str:
    result = subprocess.run(
        ["tesseract", "--list-langs"], capture_output=True, check=True, timeout=10
    )
    return "chi_sim+eng" if "chi_sim" in result.stdout.decode().splitlines() else "eng"


def recognize(data: bytes, *, chinese: bool = False, workspace: Path | None = None) -> list[dict]:
    with tempfile.TemporaryDirectory(prefix="aippt-ocr-", dir=workspace) as directory:
        path = Path(directory) / "slide.png"
        path.write_bytes(data)
        try:
            if platform.system() == "Darwin" and shutil.which("clang"):
                try:
                    result = subprocess.run(
                        [str(_vision_executable()), str(path), *(["chinese"] if chinese else [])],
                        capture_output=True,
                        check=True,
                        timeout=90,
                    )
                    return json.loads(result.stdout)
                except (ValueError, subprocess.SubprocessError, OSError):
                    if not shutil.which("tesseract"):
                        raise
            if not shutil.which("tesseract"):
                raise ValueError("本地文字识别不可用，请安装 Tesseract 后再使用批量修复")
            result = subprocess.run(
                [
                    "tesseract",
                    str(path),
                    "stdout",
                    "-l",
                    _tesseract_slide_language() if chinese else "eng",
                    "--psm",
                    "11",
                    "tsv",
                ],
                capture_output=True,
                check=True,
                timeout=60,
            )
        except (subprocess.SubprocessError, OSError, json.JSONDecodeError) as error:
            raise ValueError("本地文字识别失败，原图已保留，可稍后重试") from error
        with Image.open(path) as image:
            width, height = image.size
        return _tesseract_lines(result.stdout.decode(), (width, height))


def recognize_slide(data: bytes) -> list[dict]:
    """Use Chinese character boxes on macOS and verify uncertain Latin locators in crops."""
    import re
    from io import BytesIO

    from app.modules.image_decks.citations import internal_ref_spans

    if platform.system() != "Darwin":
        return recognize(data, chinese=True)
    lines = recognize(data, chinese=True)
    with Image.open(BytesIO(data)) as image:
        for line in lines:
            spans = internal_ref_spans(line["text"])
            if (
                not spans
                and line["box"][1] > 0.75
                and re.fullmatch(r"(?:来源|参考)\s*[:：]", line["text"].strip())
            ):
                box = line["box"]
                crop = image.crop(
                    (
                        int(box[0] * image.width),
                        int(box[1] * image.height),
                        math.ceil(box[2] * image.width),
                        math.ceil(box[3] * image.height),
                    )
                )
                crop = crop.resize((crop.width * 3, crop.height * 3))
                output = BytesIO()
                crop.save(output, format="PNG")
                if any(
                    c["text"].replace(" ", "") == line["text"].replace(" ", "")
                    for c in recognize(output.getvalue(), chinese=True)
                ):
                    line["confidence"] = 0.99
            if not spans or line["confidence"] >= 0.85:
                continue
            confirmed = True
            for start, end in spans:
                chars = line.get("characters", [])[start:end]
                boxes = [c["box"] for c in chars if c.get("box") and c["box"][2] > c["box"][0]]
                if not boxes:
                    confirmed = False
                    break
                bounds = (
                    max(0, int(min(b[0] for b in boxes) * image.width) - 4),
                    max(0, int(min(b[1] for b in boxes) * image.height) - 4),
                    min(image.width, int(max(b[2] for b in boxes) * image.width) + 4),
                    min(image.height, int(max(b[3] for b in boxes) * image.height) + 4),
                )
                crop = image.crop(bounds)
                crop = crop.resize((crop.width * 3, crop.height * 3))
                output = BytesIO()
                crop.save(output, format="PNG")
                candidates = recognize(output.getvalue())

                def normalize(s):
                    return re.sub(r"[\s［］\[\]【】()]", "", s)

                expected = normalize(line["text"][start:end])
                if not any(
                    c["confidence"] >= 0.85 and expected in normalize(c["text"]) for c in candidates
                ):
                    confirmed = False
                    break
            if confirmed:
                line["confidence"] = 0.99
    return lines
