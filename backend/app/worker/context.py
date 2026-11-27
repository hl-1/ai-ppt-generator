from typing import Any

from app.infrastructure.llm.client import chat_model_config, create_chat_model
from app.infrastructure.llm.factory import (
    create_image_outline_generator,
    create_outline_generator,
    create_slide_generator,
)
from app.infrastructure.llm.skill import create_skill_chat_model, skill_model_config


async def startup(ctx: dict[str, Any]) -> None:
    # 模型在进程内复用：每个任务新建连接池会显著抬高首字节延迟
    model = create_chat_model()
    ctx["chat_model"] = model
    ctx["chat_model_config"] = chat_model_config()
    ctx["outline_generator"] = create_outline_generator(model)
    ctx["slide_generator"] = create_slide_generator(model)
    skill_model = create_skill_chat_model()
    ctx["skill_chat_model"] = skill_model
    ctx["skill_model_config"] = skill_model_config()
    ctx["skill_outline_generator"] = create_image_outline_generator(skill_model)


async def shutdown(ctx: dict[str, Any]) -> None:
    for key in ("chat_model", "skill_chat_model"):
        model = ctx.get(key)
        client = getattr(model, "root_async_client", None) if model is not None else None
        if client is not None:
            await client.close()
