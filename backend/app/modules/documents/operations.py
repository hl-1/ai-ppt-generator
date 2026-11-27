"""Deterministic operations exposed to HTTP and MCP clients."""

from functools import lru_cache

from langchain_core.tools import create_schema_from_function
from pydantic import ValidationError

from app.engine.documents.common import DocumentError
from app.engine.documents.sheets import BookContent
from app.engine.documents.slides import SlidesContent
from app.modules.documents.tools import Workspace

OPERATION_MODES = {
    "read_document": "read",
    "create_document": "create",
    "edit_document": "edit",
    "convert_document": "convert",
    "process_pdf": "pdf",
    "check_document": "read",
    "render_document": "render",
}


@lru_cache
def operation_schema(name):
    return create_schema_from_function(name, getattr(Workspace, name))


def operation_arguments(name, arguments):
    schema = operation_schema(name)
    if arguments.keys() - schema.model_fields.keys():
        raise DocumentError("操作参数包含未定义的字段", "invalid_arguments")
    try:
        return schema.model_validate(arguments)
    except ValidationError as error:
        fields = ["/".join(map(str, item["loc"])) for item in error.errors()[:5]]
        raise DocumentError(
            f"操作参数不符合约定：{', '.join(fields)}", "invalid_arguments"
        ) from error


async def invoke_operation(work, request):
    name = request["operation"]
    arguments = operation_arguments(name, request["arguments"])
    if name == "edit_document":
        # The caller supplies an exact file version and expected text/values.
        work.lookup(arguments.file_id)
        work.read_ids.add(arguments.file_id)
    if name == "create_document":
        if isinstance(arguments.content, BookContent):
            work.default_format = "xlsx"
        elif isinstance(arguments.content, SlidesContent):
            work.default_format = "pptx"
    return await getattr(work, name)(**dict(arguments))
