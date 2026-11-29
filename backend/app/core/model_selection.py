from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from tempfile import NamedTemporaryFile

from app.core.config import Settings, refresh_model_settings
from app.core.paths import RUNTIME_DIR

DEFAULT = "default"
LEGACY = "legacy"
SELECTION_PATH = RUNTIME_DIR / "model-selection"
_choice: ContextVar[str | None] = ContextVar("model_selection", default=None)


def selector_enabled(settings: Settings) -> bool:
    return settings.app_env == "development" and bool(
        settings.unified_llm_selection_owner and settings.unified_llm_selectable_models
    )


def choices(settings: Settings) -> list[str]:
    return [settings.unified_llm_model, LEGACY]


def read_selection(settings: Settings) -> str:
    refresh_model_settings(settings)
    if not selector_enabled(settings):
        return DEFAULT
    try:
        saved = SELECTION_PATH.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return DEFAULT
    return saved if saved in choices(settings) else DEFAULT


def save_selection(settings: Settings, model: str) -> None:
    if not selector_enabled(settings) or model not in choices(settings):
        raise ValueError("该模型不在可选列表中")
    SELECTION_PATH.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=SELECTION_PATH.parent, delete=False
    ) as handle:
        pending = Path(handle.name)
        try:
            handle.write(model + "\n")
            handle.close()
            pending.replace(SELECTION_PATH)
        finally:
            pending.unlink(missing_ok=True)


@contextmanager
def model_selection_scope(settings: Settings) -> Iterator[None]:
    selection = read_selection(settings)
    if selection == DEFAULT:
        selection = settings.unified_llm_model if settings.unified_llm_enabled else LEGACY
    token = _choice.set(selection)
    try:
        yield
    finally:
        _choice.reset(token)


def selected_unified_model(settings: Settings) -> str | None:
    model = _choice.get() or read_selection(settings)
    if model == DEFAULT:
        return settings.unified_llm_model if settings.unified_llm_enabled else None
    return None if model == LEGACY else model
