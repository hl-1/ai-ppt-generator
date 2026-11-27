"""Bounded conversions and previews using Pandoc, LibreOffice and Poppler."""

import asyncio
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.sax.saxutils import escape

from app.engine.documents.common import (
    MAX_FILE,
    MAX_PREVIEW,
    OFFICE_FORMATS,
    DocumentError,
    page_numbers,
    validate_file,
)
from app.engine.documents.formulas import apply_calculated_values, prepare_calculation
from app.engine.documents.pdf import open_pdf
from app.engine.documents.word import open_word
from app.engine.pptx.preview import soffice_pdf_args


class DocumentRenderer:
    def __init__(
        self,
        *,
        pandoc: str = "pandoc",
        soffice: str = "soffice",
        pdftoppm: str = "pdftoppm",
        workspace: Path | None = None,
        fonts_dir: Path | None = None,
    ):
        self.pandoc = pandoc
        self.soffice = soffice
        self.pdftoppm = pdftoppm
        self.workspace = workspace
        self.fonts_dir = fonts_dir

    async def markdown_to_word(self, data: bytes, template: bytes | None = None) -> bytes:
        return await self.text_to_word("md", data, template)

    async def text_to_word(
        self,
        kind: str,
        data: bytes,
        template: bytes | None = None,
    ) -> bytes:
        readers = {
            "md": "markdown-raw_html-raw_tex",
            "html": "html-raw_html",
            "tex": "latex-raw_tex",
        }
        if kind not in readers:
            raise DocumentError("支持 Markdown、HTML 和 LaTeX 转换", "unsupported_format")
        validate_file(kind, data)
        with TemporaryDirectory(prefix="pandoc-", dir=self.workspace) as directory:
            root = Path(directory)
            source, target = root / f"source.{kind}", root / "source.docx"
            source.write_bytes(data)
            args = [
                self.pandoc,
                "--sandbox",
                "-f",
                readers[kind],
                "-t",
                "docx",
                str(source),
                "-o",
                str(target),
            ]
            if template:
                open_word(template)
                reference = root / "reference.docx"
                reference.write_bytes(template)
                args += ["--reference-doc", str(reference)]
            await _run(args, root)
            output = _output(target)
            open_word(output)
            return output

    async def word_to_pdf(self, data: bytes) -> bytes:
        return await self.office_to_pdf("docx", data)

    async def recalculate_xlsx(self, data: bytes) -> tuple[bytes, int]:
        calculation, count = await asyncio.to_thread(prepare_calculation, data)
        if not count:
            return data, 0
        with TemporaryDirectory(prefix="calc-", dir=self.workspace) as directory:
            root = Path(directory)
            source = root / "source.xlsx"
            source.write_bytes(calculation)
            out = root / "result"
            out.mkdir()
            _restricted_profile(root)
            args = soffice_pdf_args(self.soffice, source, root)
            args[-4], args[-2] = "xlsx:Calc MS Excel 2007 XML", str(out)
            await _run(args, root)
            return await asyncio.to_thread(
                apply_calculated_values, data, _output(out / "source.xlsx"), count
            ), count

    async def office_to_pdf(self, kind: str, data: bytes) -> bytes:
        if kind not in OFFICE_FORMATS:
            raise DocumentError("无法将此文件转换为 PDF", "unsupported_format")
        validate_file(kind, data)
        with TemporaryDirectory(prefix="libreoffice-", dir=self.workspace) as directory:
            root = Path(directory)
            source = root / f"source.{kind}"
            source.write_bytes(data)
            _restricted_profile(root)
            env = {}
            if self.fonts_dir is not None:
                font_config = root / "fonts.conf"
                directories = [self.fonts_dir]
                mac_fonts = Path("/System/Library/Fonts")
                if mac_fonts.is_dir():
                    directories.extend(
                        (mac_fonts, Path("/System/Library/AssetsV2/com_apple_MobileAsset_Font8"))
                    )
                entries = "".join(f"<dir>{escape(str(path))}</dir>" for path in directories)
                font_config.write_text(
                    '<?xml version="1.0"?>'
                    '<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">'
                    '<fontconfig><include ignore_missing="yes">/etc/fonts/fonts.conf</include>'
                    "<alias><family>Noto Sans CJK SC</family><prefer>"
                    "<family>Noto Sans SC</family><family>PingFang SC</family>"
                    "<family>Heiti SC</family></prefer></alias>"
                    f"{entries}<cachedir>{escape(str(root / 'font-cache'))}</cachedir>"
                    "</fontconfig>"
                )
                env["FONTCONFIG_FILE"] = str(font_config)
            await _run(soffice_pdf_args(self.soffice, source, root), root, extra_env=env)
            output = _output(root / "source.pdf")
            open_pdf(output)
            return output

    async def render(
        self, kind: str, data: bytes, pages: list[int] | None = None, *, scale: int = 1440
    ) -> tuple[int, dict[int, bytes]]:
        if kind != "pdf" and kind not in OFFICE_FORMATS:
            raise DocumentError("页面预览支持 DOCX、XLSX、PPTX 和 PDF", "unsupported_format")
        pdf = data if kind == "pdf" else await self.office_to_pdf(kind, data)
        count = len(open_pdf(pdf).pages)
        requested = list(dict.fromkeys(page_numbers(pages, count, limit=MAX_PREVIEW)))
        with TemporaryDirectory(prefix="poppler-", dir=self.workspace) as directory:
            root = Path(directory)
            source = root / "input.pdf"
            source.write_bytes(pdf)
            result = {}
            for page in requested:
                stem = root / f"page-{page}"
                await _run(
                    [
                        self.pdftoppm,
                        "-f",
                        str(page),
                        "-l",
                        str(page),
                        "-singlefile",
                        "-png",
                        "-scale-to",
                        str(scale),
                        str(source),
                        str(stem),
                    ],
                    root,
                    timeout=15,
                )
                result[page] = _output(stem.with_suffix(".png"))
            return count, result


def _restricted_profile(root: Path) -> None:
    profile = root / "lo-profile/user"
    profile.mkdir(parents=True)
    (profile / "registrymodifications.xcu").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<oor:items xmlns:oor="http://openoffice.org/2001/registry">'
        '<item oor:path="/org.openoffice.Office.Common/Security/Scripting">'
        '<prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>'
        '</item><item oor:path="/org.openoffice.Office.Writer/Content/Update">'
        '<prop oor:name="Link" oor:op="fuse"><value>0</value></prop></item></oor:items>'
    )


def _output(path: Path) -> bytes:
    if not path.is_file() or not 0 < path.stat().st_size <= MAX_FILE:
        raise DocumentError("转换未生成有效文件或输出超过限制", "output_invalid")
    return path.read_bytes()


async def _run(
    args: list[str], root: Path, *, timeout: int = 45, extra_env: dict | None = None
) -> None:
    program = shutil.which(args[0])
    if not program:
        raise DocumentError(
            f"当前 Worker 未安装 {Path(args[0]).name}",
            "renderer_unavailable",
            retryable=True,
        )
    env = {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "LANG", "LC_ALL", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT"}
    }
    env.update(extra_env or {})
    env.update(HOME=str(root), TMPDIR=str(root), TMP=str(root), TEMP=str(root))
    process = await asyncio.create_subprocess_exec(
        program,
        *args[1:],
        cwd=root,
        env=env,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        await asyncio.wait_for(process.wait(), timeout)
    except (TimeoutError, asyncio.CancelledError) as error:
        if process.returncode is None:
            process.kill()
        await process.wait()
        if isinstance(error, asyncio.CancelledError):
            raise
        raise DocumentError("文档程序执行超时", "tool_timeout", retryable=True) from error
    if process.returncode:
        raise DocumentError("文档程序无法处理此文件", "conversion_failed")
