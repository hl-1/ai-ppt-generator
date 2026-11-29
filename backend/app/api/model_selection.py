from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.api.deps import get_current_user
from app.core.config import Settings, get_settings, model_config_error, refresh_model_settings
from app.core.model_selection import (
    DEFAULT,
    LEGACY,
    choices,
    read_selection,
    save_selection,
    selector_enabled,
)
from app.modules.auth.models import User

router = APIRouter(prefix="/model-selection", tags=["model-selection"])
CurrentUser = Annotated[User, Depends(get_current_user)]


class SelectionUpdate(BaseModel):
    model: str


class SelectionOption(BaseModel):
    id: str
    label: str
    reasoning_effort: str | None = None


class SelectionState(BaseModel):
    enabled: bool
    selection: str
    active: str
    reasoning_effort: str | None = None
    options: list[SelectionOption]
    config_error: str | None = None


def _allowed(user: User, settings: Settings) -> bool:
    return selector_enabled(settings) and user.email.casefold() == (
        settings.unified_llm_selection_owner.casefold()
    )


def _label(model: str) -> str:
    if model == LEGACY:
        return "DeepSeek"
    return model.removeprefix("gpt-").replace("-", " ").title()


def _state(settings: Settings, enabled: bool) -> SelectionState:
    selection = read_selection(settings)
    active = selection
    if selection == DEFAULT:
        active = settings.unified_llm_model if settings.unified_llm_enabled else LEGACY
    return SelectionState(
        enabled=enabled,
        selection=selection,
        active=active,
        reasoning_effort=None if active == LEGACY else settings.unified_llm_reasoning_effort,
        options=[
            SelectionOption(
                id=model,
                label=_label(model),
                reasoning_effort=None if model == LEGACY else settings.unified_llm_reasoning_effort,
            )
            for model in choices(settings)
        ]
        if enabled
        else [],
        config_error=model_config_error(),
    )


@router.get("")
def get_selection(user: CurrentUser) -> SelectionState:
    settings = get_settings()
    refresh_model_settings(settings)
    return _state(settings, _allowed(user, settings))


@router.put("")
def update_selection(body: SelectionUpdate, user: CurrentUser) -> SelectionState:
    settings = get_settings()
    refresh_model_settings(settings)
    if not _allowed(user, settings):
        raise HTTPException(status_code=403, detail="此账号无权切换本地模型")
    try:
        save_selection(settings, body.model)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return _state(settings, True)
