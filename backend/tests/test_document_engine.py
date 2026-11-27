import shutil
from io import BytesIO
from zipfile import ZipFile

import pytest
from docx import Document
from PIL import Image
from reportlab.pdfgen.canvas import Canvas

from app.core.paths import FONTS_DIR
from app.engine.documents.common import DocumentError
from app.engine.documents.pdf import PdfOptions, open_pdf, pdf_info, process_pdf
from app.engine.documents.render import DocumentRenderer
from app.engine.documents.word import (
    Block,
    ReplaceText,
    WordContent,
    create_word,
    edit_word,
    word_info,
)


def pdf_fixture(*labels):
    output = BytesIO()
    canvas = Canvas(output)
    for label in labels:
        canvas.drawString(40, 720, label)
        canvas.showPage()
    canvas.save()
    return output.getvalue()


def test_local_word_edit_retains_non_target_content():
    picture = BytesIO()
    Image.new("RGB", (240, 100), "navy").save(picture, format="PNG")
    original = create_word(
        WordContent(
            title="设施巡查报告",
            header="项目资料",
            footer="编辑前后保持一致",
            table_of_contents=True,
            blocks=[
                Block(kind="heading", text="巡查安排"),
                Block(kind="paragraph", text="原段落仍然保留"),
                Block(kind="table", rows=[["项目", "预算"], ["设备", "120"]]),
                Block(kind="image", text="巡查区域示意", file_id="photo"),
            ],
        ),
        images={"photo": picture.getvalue()},
    )
    with pytest.raises(DocumentError, match="原文"):
        edit_word(
            original, [ReplaceText(target_id="t1.r2.c2.p1", old_text="错误位置", new_text="150")]
        )
    result, _ = edit_word(
        original,
        [
            ReplaceText(target_id="p4", old_text="安排", new_text="计划"),
            ReplaceText(target_id="t1.r2.c2.p1", old_text="120", new_text="150"),
        ],
    )
    actual = word_info(result)["blocks"]
    assert next(item for item in actual if item["id"] == "p4")["text"] == "巡查计划"
    assert next(item for item in actual if item["id"] == "t1")["rows"][1][-1]["text"] == "150"
    with ZipFile(BytesIO(original)) as before, ZipFile(BytesIO(result)) as after:
        assert set(before.namelist()) == set(after.namelist())
        assert all(
            before.read(name) == after.read(name)
            for name in before.namelist()
            if name != "word/document.xml"
        )
    assert Document(BytesIO(result)).paragraphs[4].text == "原段落仍然保留"


def test_pdf_order_rotation_and_form_fields():
    source = pdf_fixture("First", "Second", "Third")
    picked, _ = process_pdf([source], "extract", PdfOptions(pages=[3, 1]))[0]
    assert [item["text"] for item in pdf_info(picked)["pages"]] == ["Third", "First"]
    rotated, _ = process_pdf([picked], "rotate", PdfOptions(pages=[2], degrees=90))[0]
    assert [page.rotation for page in open_pdf(rotated).pages] == [0, 90]
    split = process_pdf([source], "split", PdfOptions(pages=[3, 2]))
    merged, _ = process_pdf([item[0] for item in split], "merge", PdfOptions())[0]
    assert [item["text"] for item in pdf_info(merged)["pages"]] == ["Third", "Second"]

    output = BytesIO()
    canvas = Canvas(output)
    canvas.drawString(40, 700, "Name")
    canvas.acroForm.textfield(name="name", x=40, y=650, width=100, height=30)
    canvas.showPage()
    canvas.save()
    filled, _ = process_pdf(
        [output.getvalue()],
        "fill_form",
        PdfOptions(fields={"name": "Liu"}),
    )[0]
    assert pdf_info(filled)["fields"]["name"]["value"] == "Liu"


@pytest.mark.skipif(
    not all(shutil.which(binary) for binary in ("pandoc", "soffice", "pdftoppm")),
    reason="Requires Pandoc, LibreOffice and Poppler",
)
async def test_real_chinese_report_and_markdown(tmp_path):
    renderer = DocumentRenderer(workspace=tmp_path, fonts_dir=FONTS_DIR)
    markdown = await renderer.markdown_to_word("# 巡查计划\n\n保留来源。".encode())
    assert [block["text"] for block in word_info(markdown)["blocks"]] == ["巡查计划", "保留来源。"]

    image = BytesIO()
    Image.new("RGB", (200, 100), "navy").save(image, format="PNG")
    report = create_word(
        WordContent(
            title="站点检查",
            header="项目档案",
            footer="仅供核对",
            table_of_contents=True,
            blocks=[
                Block(kind="heading", text="巡查计划"),
                Block(kind="paragraph", text="启动检查，并根据现场情况调整。" * 65),
                Block(
                    kind="table",
                    rows=[["项目", "预算"], *[[f"站点 {i}", "120"] for i in range(95)]],
                ),
                Block(kind="heading", text="后续安排"),
                Block(kind="image", text="现场示意图", file_id="photo"),
            ],
        ),
        images={"photo": image.getvalue()},
    )
    pdf = await renderer.word_to_pdf(report)
    count, pages = await renderer.render("pdf", pdf, [1, 2, len(open_pdf(pdf).pages)])
    assert count >= 3
    first = pdf_info(pdf, pages=[1])["pages"][0]["text"]
    assert "目录" in first and "巡查" in first and "项目档案" in first
    assert pdf_info(pdf, pages=[2])["pages"][0]["tables"]
    assert all(Image.open(BytesIO(page)).height > 900 for page in pages.values())
    assert not list(tmp_path.iterdir())
