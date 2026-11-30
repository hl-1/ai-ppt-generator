"""Bind the file engine to the current task's explicit file scope."""

import asyncio
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from app.engine.documents.common import (
    MAX_PREVIEW,
    OFFICE_FORMATS,
    TEXT_FORMATS,
    DocumentError,
    validate_file,
)
from app.engine.documents.pdf import PdfOperation, PdfOptions, open_pdf, pdf_info, process_pdf
from app.engine.documents.reading import cursor_scope, read_window, validate_cursor
from app.engine.documents.render import PANDOC_READERS, DocumentRenderer
from app.engine.documents.scan import fill_scanned_pages
from app.engine.documents.sheets import (
    BookContent,
    CellEdit,
    create_sheet,
    edit_sheet,
    sheet_info,
    sheet_structure,
)
from app.engine.documents.slides import (
    SlideChartEdit,
    SlideEdit,
    SlideImageEdit,
    SlideOperation,
    SlidesContent,
    create_slides,
    edit_slides,
    slides_info,
)
from app.engine.documents.word import (
    ReplaceText,
    WordContent,
    create_word,
    edit_word,
    word_info,
    word_structure,
)
from app.infrastructure.llm.client import StructuredChatClient
from app.infrastructure.storage import get_storage
from app.modules.agents.runtime import ToolResult, execution_context, normalize_tool_result
from app.modules.documents.inputs import (
    DocumentInputRequired,
    InputField,
    InputOption,
    PendingInput,
)
from app.modules.documents.models import DocumentFile
from app.modules.documents.schemas import CheckOptions
from app.modules.documents.storage import file_key, safe_filename


@dataclass
class Candidate:
    file: DocumentFile
    data: bytes
    summary: dict
    published: bool = False


class VisualIssue(BaseModel):
    page: int
    message: str = Field(max_length=500)


class VisualReview(BaseModel):
    issues: list[VisualIssue] = Field(default_factory=list, max_length=20)


@dataclass
class Workspace:
    user_id: uuid.UUID
    run_id: uuid.UUID
    mode: str
    inputs: dict[uuid.UUID, DocumentFile]
    renderer: DocumentRenderer
    reviewer: StructuredChatClient | None = None
    candidates: dict[uuid.UUID, Candidate] = field(default_factory=dict)
    read_ids: set[uuid.UUID] = field(default_factory=set)
    checks: dict[uuid.UUID, dict] = field(default_factory=dict)
    previews: dict[uuid.UUID, dict[int, bytes]] = field(default_factory=dict)
    visuals: dict[uuid.UUID, dict] = field(default_factory=dict)
    superseded: set[uuid.UUID] = field(default_factory=set)
    edits: int = 0
    default_format: str = "docx"
    repair_target: uuid.UUID | None = None
    template_file: DocumentFile | None = None

    def snapshot(self):
        return {
            "candidate_ids": [str(key) for key in self.candidates],
            "read_ids": [str(key) for key in self.read_ids],
        }

    def restore(self, state: dict) -> None:
        keep = {uuid.UUID(key) for key in state["candidate_ids"]}
        for key in self.candidates.keys() - keep:
            self.candidates.pop(key)
            self.checks.pop(key, None)
            self.previews.pop(key, None)
            self.visuals.pop(key, None)
        self.superseded.intersection_update(
            {item.file.parent_id for item in self.candidates.values()}
        )
        self.read_ids = {uuid.UUID(key) for key in state["read_ids"]}

    def lookup(self, file_id: uuid.UUID):
        candidate = self.candidates.get(file_id)
        file = candidate.file if candidate else self.inputs.get(file_id)
        if file is None:
            raise DocumentError("文件不在本次任务的授权范围内", "unknown_file")
        return file

    async def load(self, file_id: uuid.UUID, *kinds: str):
        file = self.lookup(file_id)
        if kinds and file.format not in kinds:
            raise DocumentError("所选文件类型不支持此操作", "unsupported_format")
        if file_id in self.candidates:
            return file, self.candidates[file_id].data
        data = await asyncio.to_thread(get_storage().load, file_key(self.user_id, file.id))
        return file, data

    def add(self, name: str, kind: str, data: bytes, summary: dict, parent=None):
        validate_file(kind, data)
        if len(self.candidates) >= 16 or (
            sum(len(item.data) for item in self.candidates.values()) + len(data) > 96 * 1024**2
        ):
            raise DocumentError("本次任务的输出已达到上限", "output_limit")
        identifier = uuid.uuid4()
        file = DocumentFile(
            id=identifier,
            root_id=parent.root_id if parent else identifier,
            parent_id=parent.id if parent else None,
            version=parent.version + 1 if parent else 1,
            user_id=self.user_id,
            run_id=self.run_id,
            filename=safe_filename(name, kind),
            format=kind,
            size=len(data),
        )
        self.candidates[identifier] = Candidate(file, data, summary)
        if parent is not None:
            self.superseded.add(parent.id)
        return self.describe(file)

    @staticmethod
    def describe(file: DocumentFile):
        return {
            "file_id": str(file.id),
            "filename": file.filename,
            "format": file.format,
            "version": file.version,
            "download": f"/documents/files/{file.id}/download",
        }

    async def _style_template(self, template_id):
        if self.template_file is not None:
            if template_id and template_id not in {self.template_file.id}:
                raise DocumentError("本次指定了固定版本的 Word 样式模板")
            return await asyncio.to_thread(
                get_storage().load, file_key(self.user_id, self.template_file.id)
            )
        return (await self.load(template_id, "docx"))[1] if template_id else None

    async def read_document(
        self,
        file_id: uuid.UUID,
        offset: int = 0,
        pages: list[int] | None = None,
        sheet_name: str | None = None,
        scan: bool = True,
        cursor: dict | None = None,
        notes: str = "",
    ):
        """Read a bounded file window. Continue with next_cursor, including inside long
        paragraphs/cells. In segments, path identifies the original field and start
        its character offset. Pass notes to retain source-based chapter findings.
        For a full summary/comparison, continue until coverage is complete.
        """
        if offset < 0 or (offset and pages is not None):
            raise DocumentError("请提供非负偏移量或指定页码")
        file, data = await self.load(file_id, *OFFICE_FORMATS, "pdf", *TEXT_FORMATS)
        scope = cursor_scope(str(file_id), file.version, pages, sheet_name)
        validate_cursor(cursor, scope)
        context = execution_context.get()
        from app.modules.agents.context_budget import reading_characters

        maximum = reading_characters(context)
        options = {"cursor": cursor, "max_characters": maximum}
        start = cursor["offset"] if cursor else offset
        if sheet_name and file.format != "xlsx":
            raise DocumentError("只有 Excel 文件可以指定工作表")
        if file.format == "xlsx":
            result = await asyncio.to_thread(
                sheet_info, data, sheet_name=sheet_name, offset=offset, **options
            )
        elif file.format == "pptx":
            result = await asyncio.to_thread(slides_info, data, offset=offset, **options)
        elif file.format == "docx":
            if pages is not None:
                raise DocumentError("Word 使用段落偏移量读取")
            result = await asyncio.to_thread(word_info, data, offset=offset, **options)
        elif file.format == "pdf":
            # OCR precedes windowing, so long recognized pages have the same cursor contract.
            result = await asyncio.to_thread(
                pdf_info, data, pages=pages, offset=start, max_characters=10_000_000
            )
            if scan:
                await fill_scanned_pages(result, data, self.renderer)
            window = read_window(
                result["pages"],
                offset=start,
                cursor=cursor,
                max_characters=maximum,
                total=len(pages) if pages is not None else result["page_count"],
            )
            result.update(pages=window.pop("records"), **window)
        else:
            if pages is not None:
                raise DocumentError("文本文件使用行偏移量读取")
            lines = data.decode("utf-8-sig").splitlines()
            selected = [
                {"locator": f"第 {index} 行", "text": line}
                for index, line in enumerate(lines[start : start + 100], start + 1)
            ]
            window = read_window(
                selected, offset=start, cursor=cursor, max_characters=maximum, total=len(lines)
            )
            result = {"lines": window.pop("records"), **window}
        if result.get("next_cursor"):
            result["next_cursor"]["scope"] = scope
            result["message"] = (
                "已读取部分内容，请使用 next_cursor 继续；segments 保留长内容的原字段路径。"
            )
        if context:
            unavailable = [
                warning
                for warning in result.get("warnings", [])
                if any(word in warning for word in ("不可用", "未识别", "无法渲染"))
            ]
            if unavailable:
                context.state.setdefault("collection_limits", []).extend(
                    f"{file.filename}：{warning}" for warning in unavailable
                )
            progress = context.state.setdefault("reading_progress", {})
            actual_sheet = result.get("sheet", sheet_name)
            key = f"{file_id}:{actual_sheet or ''}:{pages}"
            signature = cursor_scope(key, start, cursor)
            repeats = context.state.setdefault("read_observation_counts", {})
            repeats[signature] = repeats.get(signature, 0) + 1
            if repeats[signature] >= 3:
                context.state["finishing"] = True
                context.state.setdefault("collection_limits", []).append(
                    "相同文件位置已重复读取，已停止扩展读取并保留已有内容。"
                )
            previous = progress.get(key)
            contiguous = (start == 0 and not cursor) or bool(
                previous and previous.get("contiguous") and previous.get("next_cursor") == cursor
            )
            progress[key] = {
                "file_id": str(file_id),
                "filename": file.filename,
                "sheet_name": sheet_name,
                "pages": pages,
                "whole_file": pages is None
                or set(pages) == set(range(1, result.get("page_count", 0) + 1)),
                "next_cursor": result.get("next_cursor"),
                "contiguous": contiguous,
                "complete": contiguous and result.get("next_cursor") is None,
            }
            for other_sheet in result.get("sheets", []):
                other_key = f"{file_id}:{other_sheet}:{pages}"
                progress.setdefault(
                    other_key,
                    {
                        "file_id": str(file_id),
                        "filename": file.filename,
                        "sheet_name": other_sheet,
                        "pages": pages,
                        "complete": False,
                        "next_cursor": None,
                    },
                )
            if notes:
                context.state.setdefault("reading_notes", {})[key] = notes[:8000]
            if context.state.get("reading_notes"):
                result["reading_notes"] = context.state["reading_notes"]
            result["coverage"]["complete"] = progress[key]["complete"]
        self.read_ids.add(file_id)
        return {**self.describe(file), **result}

    async def create_document(
        self,
        content: WordContent | BookContent | SlidesContent,
        filename: str,
        template_id: uuid.UUID | None = None,
        recalculate: bool = False,
    ):
        """Create Word from blocks, Excel from sheets, or PPTX from slides."""
        kind = (
            "xlsx"
            if isinstance(content, BookContent)
            else ("pptx" if isinstance(content, SlidesContent) else "docx")
        )
        if kind != self.default_format:
            raise DocumentError("内容格式与本次任务类型不匹配", "unsupported_format")
        if recalculate and kind != "xlsx":
            raise DocumentError("只有 Excel 支持公式重算")
        if any(item.file.format == kind for item in self.candidates.values()):
            raise DocumentError("本次已创建文件，请读取后修正现有候选")
        if kind != "docx":
            if template_id:
                raise DocumentError("此格式暂不支持样式参考文件")
            if isinstance(content, BookContent):
                data = await asyncio.to_thread(create_sheet, content)
                detail = {"sheets": [sheet.name for sheet in content.sheets]}
                if recalculate:
                    data, detail["recalculated_formulas"] = await self.renderer.recalculate_xlsx(
                        data
                    )
            else:
                data = await asyncio.to_thread(create_slides, content)
                detail = {"slide_count": len(content.slides)}
            return self.add(filename, kind, data, {"kind": "created", **detail})
        template = await self._style_template(template_id)
        images = {}
        for block in content.blocks:
            if block.kind == "image" and block.file_id:
                images[block.file_id] = (await self.load(uuid.UUID(block.file_id), "png", "jpg"))[1]
        data = await asyncio.to_thread(create_word, content, template=template, images=images)
        headings = ([content.title] if content.title else []) + [
            block.text for block in content.blocks if block.kind == "heading"
        ]
        return self.add(
            filename,
            "docx",
            data,
            {
                "kind": "created",
                "headings": headings,
                "table_count": sum(block.kind == "table" for block in content.blocks),
            },
        )

    async def edit_document(
        self,
        file_id: uuid.UUID,
        expected_version: int,
        operations: list[ReplaceText | CellEdit | SlideOperation] | None = None,
        recalculate: bool = False,
    ):
        """Edit a read Word section, Excel cell, or PPT text, table, picture or chart."""
        operations = operations or []
        if len(operations) > 24 or (not operations and not recalculate):
            raise DocumentError("每次修改需要 1–24 个明确的定位")
        if self.repair_target is not None and file_id != self.repair_target:
            raise DocumentError("自动修正只允许修改通过复检流程选中的候选文件", "edit_forbidden")
        if self.repair_target is None and self.edits >= (3 if self.mode == "edit" else 2):
            raise DocumentError("已达到本次修改次数上限", "repair_limit")
        if file_id not in self.read_ids:
            raise DocumentError("修改前先读取目标的定位和版本", "read_required")
        if self.mode != "edit" and file_id not in self.candidates:
            raise DocumentError("本次任务只能修正新生成的文件", "edit_forbidden")
        file, data = await self.load(file_id, *OFFICE_FORMATS)
        if recalculate and file.format != "xlsx":
            raise DocumentError("只有 Excel 支持公式重算")
        if file.version != expected_version or file_id in self.superseded:
            raise DocumentError("版本已更新，请读取最新文件", "version_conflict")
        schema, editor = {
            "docx": (ReplaceText, edit_word),
            "xlsx": (CellEdit, edit_sheet),
            "pptx": ((SlideEdit, SlideImageEdit, SlideChartEdit), edit_slides),
        }[file.format]
        if not all(isinstance(operation, schema) for operation in operations):
            raise DocumentError("修改定位类型与源文件格式不匹配")
        if file.format == "pptx":
            images = {
                op.image_file_id: (await self.load(op.image_file_id, "png", "jpg"))[1]
                for op in operations
                if isinstance(op, SlideImageEdit)
            }
            output, changes = await asyncio.to_thread(editor, data, operations, images)
        elif operations:
            output, changes = await asyncio.to_thread(editor, data, operations)
        else:
            output, changes = data, []
        summary = {"kind": "edited", "changes": changes}
        if self.repair_target is not None:
            previous = self.candidates[file_id].summary
            summary = {**previous, **summary}
            recalculate = recalculate or ("recalculated_formulas" in previous)
        if recalculate:
            output, summary["recalculated_formulas"] = await self.renderer.recalculate_xlsx(output)
        result = self.add(file.filename, file.format, output, summary, parent=file)
        if self.repair_target is None:
            self.edits += 1
        return result

    async def convert_document(
        self,
        file_id: uuid.UUID,
        target_format: Literal["docx", "pdf"],
        template_id: uuid.UUID | None = None,
    ):
        """Convert Office to PDF, or Markdown, HTML and LaTeX to Word or PDF."""
        text_formats = PANDOC_READERS
        file, data = await self.load(file_id, *text_formats, *OFFICE_FORMATS)
        if file_id in self.superseded:
            raise DocumentError("请选择同一文档的最新版本", "version_conflict")
        if target_format == "docx" and file.format not in text_formats:
            raise DocumentError("办公文件可导出 PDF", "unsupported_format")
        if template_id and file.format not in text_formats:
            raise DocumentError("样式参考文件仅用于文本转 Word 或 PDF")
        if file.format in text_formats:
            template = await self._style_template(template_id)
            data = await self.renderer.text_to_word(file.format, data, template)
        if target_format == "pdf":
            data = await self.renderer.office_to_pdf(
                "docx" if file.format in text_formats else file.format, data
            )
        return self.add(
            file.filename, target_format, data, {"kind": "converted", "from": str(file_id)}
        )

    async def process_pdf(
        self,
        file_ids: list[uuid.UUID],
        operation: PdfOperation,
        options: PdfOptions,
    ):
        """Merge, split, extract, rotate, watermark, or fill PDFs. Page numbers are one-based."""
        if not 1 <= len(file_ids) <= 12 or len(file_ids) != len(set(file_ids)):
            raise DocumentError("请选择 1–12 个不同的 PDF")
        files = [await self.load(identifier, "pdf") for identifier in file_ids]
        outputs = await asyncio.to_thread(
            process_pdf, [data for _, data in files], operation, options
        )
        basename = files[0][0].filename
        results = []
        for data, detail in outputs:
            filename = (
                basename
                if operation != "split"
                else (f"{Path(basename).stem} 第{detail['source_pages'][0]}页.pdf")
            )
            results.append(
                self.add(
                    filename,
                    "pdf",
                    data,
                    {
                        "kind": "pdf",
                        "operation": operation,
                        **detail,
                    },
                )
            )
        return results

    async def check_document(self, file_id: uuid.UUID, checks: CheckOptions | None = None):
        """Check structure, expected content, minimum table count and/or expected PDF page count."""
        file, data = await self.load(file_id, *OFFICE_FORMATS, "pdf")
        checks = checks or CheckOptions()
        previous = self.checks.get(file_id, {}).get("criteria")
        if previous and not checks.model_fields_set:
            checks = CheckOptions.model_validate(previous)
        candidate = self.candidates.get(file_id)
        summary = candidate.summary if candidate else {}
        issues = []
        if file.format == "xlsx":
            structure = await asyncio.to_thread(sheet_structure, data)
            issues.extend(structure["cached_formula_errors"])
            if structure["range_limited"]:
                issues.append("缓存公式错误仅检查每个工作表前 1000 行、64 列")
            if set(summary.get("sheets", [])) - set(structure["sheets"]):
                issues.append("缺少预期工作表")
            structure["formula_status"] = (
                "recalculated" if "recalculated_formulas" in summary else "cached_only"
            )
        elif file.format == "pptx":
            structure = await asyncio.to_thread(slides_info, data, limit=0)
            if summary.get("slide_count", structure["slide_count"]) != structure["slide_count"]:
                issues.append("幻灯片数与预期不符")
        elif file.format == "docx":
            structure = await asyncio.to_thread(word_structure, data)
            headings = [*summary.get("headings", []), *checks.expected_headings]
            if not structure["has_content"]:
                issues.append("Word 未包含可交付内容")
            for heading in headings:
                if heading not in structure["headings"]:
                    issues.append(f"找不到预期标题：{heading[:200]}")
            if structure["table_count"] < max(
                summary.get("table_count", 0), checks.min_tables or 0
            ):
                issues.append("表格数量低于预期")
            if checks.expected_pages:
                pdf = await self.renderer.word_to_pdf(data)
                if len(open_pdf(pdf).pages) != checks.expected_pages:
                    issues.append(f"页数与预期的 {checks.expected_pages} 页不符")
            if checks.expected_text:
                from docx.oxml.ns import qn

                from app.engine.documents.word import open_word

                content = "\n".join(
                    element.text or "" for element in open_word(data).element.iter(qn("w:p"))
                )
        else:
            reader = open_pdf(data)
            structure = {"page_count": len(reader.pages)}
            for expected in {checks.expected_pages, summary.get("page_count")} - {None}:
                if len(reader.pages) != expected:
                    issues.append(f"页数与预期的 {expected} 页不符")
            if checks.expected_text or checks.expected_headings:
                content = "\n".join(page.extract_text() for page in reader.pages)
            if checks.min_tables:
                issues.append("PDF 不支持可靠的全篇表格数量检查")
        expected_text = (
            []
            if file.format in {"xlsx", "pptx"}
            else [
                *checks.expected_text,
                *(checks.expected_headings if file.format == "pdf" else []),
            ]
        )
        for token in expected_text:
            if "".join(token.split()) not in "".join(content.split()):
                issues.append(f"找不到预期文字：{token[:200]}")
        result = {
            "file_id": str(file_id),
            "version": file.version,
            "passed": not issues,
            "issues": issues,
            "structure": structure,
            "criteria": checks.model_dump(),
        }
        self.checks[file_id] = result
        return result

    async def render_document(self, file_id: uuid.UUID, pages: list[int] | None = None):
        """Render document pages and return the visual review when a vision model is configured."""
        file, data = await self.load(file_id, *OFFICE_FORMATS, "pdf")
        target = self.previews.setdefault(file_id, {})
        if len(target) >= MAX_PREVIEW and pages is None:
            return self.visuals[file_id]
        if pages is not None and len(set(pages) | target.keys()) > MAX_PREVIEW:
            raise DocumentError(f"每个版本最多预览 {MAX_PREVIEW} 页", "page_limit")
        count, rendered = await self.renderer.render(file.format, data, pages)
        if len(set(rendered) | target.keys()) > MAX_PREVIEW:
            raise DocumentError(f"每个版本最多预览 {MAX_PREVIEW} 页", "page_limit")
        if (
            sum(len(image) for group in self.previews.values() for image in group.values())
            + sum(len(image) for image in rendered.values())
            > 96 * 1024**2
        ):
            raise DocumentError("本次预览总大小达到上限", "output_limit")
        target.update(rendered)
        result = {
            "file_id": str(file_id),
            "page_count": count,
            "pages": sorted(target),
            "reviewed_pages": [],
            "visual_status": "unavailable",
            "issues": [],
        }
        if self.reviewer is not None and self.mode != "render":
            old = self.visuals.get(file_id, {})
            reviewed = set(old.get("reviewed_pages", []))
            issues = list(old.get("issues", []))
            remaining = [page for page in target if page not in reviewed]
            for offset in range(0, len(remaining), 4):
                batch = remaining[offset : offset + 4]
                try:
                    async with asyncio.timeout(24):
                        review = await self.reviewer.complete(
                            VisualReview,
                            system="审核按顺序给出的页图。只报告可见的缺字、溢出、重叠和表格截断。",
                            user=f"页码依次为 {batch}。返回页码与问题，无问题返回空列表。",
                            images=[target[number] for number in batch],
                            purpose="检查文档排版",
                            max_tokens=1000,
                        )
                except Exception:
                    break
                if any(issue.page not in batch for issue in review.issues):
                    break
                issues.extend(issue.model_dump() for issue in review.issues)
                reviewed.update(batch)
            result.update(
                reviewed_pages=sorted(reviewed),
                issues=issues,
                visual_status="issues"
                if issues
                else (
                    "passed" if len(reviewed) == count else "partial" if reviewed else "unavailable"
                ),
            )
        self.visuals[file_id] = result
        return result

    async def request_user_input(
        self,
        prompt: str,
        options: list[InputOption] | None = None,
        input: InputField | None = None,
    ):
        """Ask for missing information. Execution pauses until the user submits an answer."""
        raise DocumentInputRequired(
            PendingInput(
                kind="clarification",
                prompt=prompt,
                options=options or [],
                input=input,
            )
        )

    def bind_tools(self, allowed: set[str]):
        def bind(name):
            method = getattr(self, name)

            async def invoke(**kwargs):
                try:
                    value = await method(**kwargs)
                except DocumentError as error:
                    return ToolResult(
                        ok=False,
                        code=error.code,
                        message=str(error),
                        retryable=error.retryable
                        or error.code in {"invalid_cursor", "invalid_arguments"},
                    )
                return normalize_tool_result(value)

            tool = StructuredTool.from_function(coroutine=method, name=name)
            tool.coroutine = invoke
            return tool

        return [bind(name) for name in sorted(allowed)]
