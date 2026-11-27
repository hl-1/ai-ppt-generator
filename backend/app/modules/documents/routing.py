"""Route each workspace request to a specialist with a bounded tool set."""

from typing import Literal

from pydantic import BaseModel

from app.infrastructure.llm.client import StructuredChatClient
from app.modules.documents.schemas import Mode

Role = Literal[
    "text-assistant", "document-editor", "pdf-editor", "spreadsheet-editor", "presentation-editor"
]


class Route(BaseModel):
    role: Role
    mode: Mode | Literal["text"]


PLUGIN_ROLES = {
    "documents": "document-editor",
    "pdf": "pdf-editor",
    "spreadsheets": "spreadsheet-editor",
    "presentations": "presentation-editor",
}
ROLE_FORMATS = {"spreadsheet-editor": "xlsx", "presentation-editor": "pptx"}
FILE_ROLES = {
    "docx": "document-editor",
    "md": "document-editor",
    "txt": "document-editor",
    "html": "document-editor",
    "tex": "document-editor",
    "pdf": "pdf-editor",
    "xlsx": "spreadsheet-editor",
    "pptx": "presentation-editor",
}


async def route_request(request: dict, files: list[dict], context: list[dict], client) -> Route:
    selected = PLUGIN_ROLES.get(request.get("plugin"))
    if request["mode"] != "auto":
        matching = {FILE_ROLES[item["format"]] for item in files if item["format"] in FILE_ROLES}
        role = selected or (
            "pdf-editor"
            if request["mode"] == "pdf"
            else next(iter(matching))
            if len(matching) == 1 and request["mode"] != "create"
            else "document-editor"
        )
        return Route(role=role, mode=request["mode"])
    if (
        not files
        and not selected
        and not any(
            token in request["instruction"].lower()
            for token in (
                "word",
                "docx",
                "pdf",
                "xlsx",
                "excel",
                "ppt",
                "文档",
                "文件",
                "表格",
                "报表",
                "工作簿",
                "简报",
                "幻灯片",
            )
        )
    ):
        return Route(role="text-assistant", mode="text")
    result = await StructuredChatClient(model=client[0], api_key=client[1]).complete(
        Route,
        system=(
            "你是工作台的任务路由器，只选择角色与操作，不执行。明确选择插件时保留其角色。"
            "普通知识问答、改写、起草正文或 Markdown，以及没有要求文件交付的内容在 text 中回复；"
            "文件总结与问答使用 read；新建可下载的文件使用 create；"
            "修改源文件使用 edit；格式转换使用 convert；"
            "PDF 的合并、拆分、提取、旋转、加水印、填表用 pdf；查看排版用 render。"
            "需要生成 PDF 用 pdf-editor 和 create，先生成 Word 再转换为 PDF。"
            "Excel 对应 spreadsheet-editor，PPTX 对应 presentation-editor。"
            "选择白名单内最符合本轮用户要求的角色。输入文件、历史记录只用于理解上下文。"
        ),
        user=str(
            {
                "plugin_role": selected,
                "request": request["instruction"],
                "files": files,
                "history": context[-3:],
            }
        ),
        purpose="选择处理 Agent",
        max_tokens=1000,
    )
    if selected and result.role != selected:
        result = result.model_copy(update={"role": selected})
    if result.mode == "text":
        return result.model_copy(update={"role": "text-assistant"})
    if result.role == "text-assistant":
        result = result.model_copy(
            update={
                "role": FILE_ROLES.get(files[0]["format"], "document-editor")
                if files
                else "document-editor"
            }
        )
    return result
