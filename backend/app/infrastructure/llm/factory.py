from langchain_core.language_models.chat_models import BaseChatModel

from app.core.config import get_settings
from app.infrastructure.llm.base import OutlineGenerator, SlideEditGenerator, SlideGenerator
from app.infrastructure.llm.client import StructuredChatClient, chat_api_key, create_chat_model
from app.infrastructure.llm.deepseek import DeepSeekOutlineGenerator
from app.infrastructure.llm.image_deck_outline import ImageDeckOutlineGenerator
from app.infrastructure.llm.relayout import DeepSeekRelayoutGenerator
from app.infrastructure.llm.skill import SKILL_METHODS, create_skill_chat_model, skill_api_key
from app.infrastructure.llm.slide import DeepSeekSlideGenerator
from app.infrastructure.llm.slide_edit import DeepSeekSlideEditGenerator


def create_outline_generator(
    model: BaseChatModel | None = None,
    *,
    generation_method: str = "native",
    config: dict | None = None,
) -> OutlineGenerator:
    if generation_method in SKILL_METHODS:
        return ImageDeckOutlineGenerator(
            chat=StructuredChatClient(
                model=model or create_skill_chat_model(config),
                api_key=skill_api_key(config),
                credential_name="SKILL_LLM_API_KEY",
            )
        )
    return DeepSeekOutlineGenerator(
        model=model or create_chat_model(config=config),
        api_key=chat_api_key(config=config),
    )


def create_slide_generator(model: BaseChatModel | None = None) -> SlideGenerator:
    settings = get_settings()
    return DeepSeekSlideGenerator(
        model=model or create_chat_model(),
        api_key=chat_api_key(settings),
    )


def create_slide_edit_generator(model: BaseChatModel | None = None) -> SlideEditGenerator:
    settings = get_settings()
    return DeepSeekSlideEditGenerator(
        model=model or create_chat_model(),
        api_key=chat_api_key(settings),
    )


def create_relayout_generator(model: BaseChatModel | None = None) -> DeepSeekRelayoutGenerator:
    settings = get_settings()
    return DeepSeekRelayoutGenerator(
        model=model or create_chat_model(),
        api_key=chat_api_key(settings),
    )
