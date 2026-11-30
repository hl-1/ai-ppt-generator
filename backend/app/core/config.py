import os
from functools import lru_cache
from pathlib import Path
from threading import RLock
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.paths import BACKEND_DIR, REPO_ROOT, RUNTIME_DIR


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(
            REPO_ROOT / "deploy" / ".env.production"
            if os.getenv("APP_ENV") == "production"
            else (
                BACKEND_DIR / ".env.ai.ppt.generator.local"
                if (BACKEND_DIR / ".env.ai.ppt.generator.local").is_file()
                else BACKEND_DIR / ".env"
            )
        ),
        extra="ignore",
    )

    app_env: str = "development"
    agent_runs_enabled: bool = True
    multi_agent_enabled: bool = True
    agent_react_enabled: bool = True
    agent_react_max_rounds: int = Field(default=12, ge=2, le=40)
    image_content_pipeline_enabled: bool = True
    skill_delivery_text_concurrency: int = Field(default=10, ge=1, le=32)
    skill_delivery_image_concurrency: int = Field(default=10, ge=1, le=32)
    skill_delivery_reasoning_effort: str = "medium"
    # Planning input for the automatic delivery capacity check. Calibrate against live runs.
    skill_delivery_image_estimate_seconds: int = Field(default=70, ge=1, le=600)
    skill_fixed_image_enabled: bool = True
    redis_prefix: str = "aippt:"
    agent_timeout_seconds: int = 900
    # 整稿基础额度覆盖统筹、视觉系统与审核；页面额度只按本次目标页计算。
    agent_budget_base_tokens: int = Field(default=256_000, ge=0)
    agent_budget_tokens_per_page: int = Field(default=128_000, ge=1)
    agent_budget_max_tokens: int = Field(default=6_000_000, ge=1)
    # 端口统一使用 39xxx 段，避开各服务默认端口，防止与本机已装的
    # PostgreSQL / Redis / 其他开发服务抢占端口
    database_url: str = "postgresql+asyncpg://aippt:aippt@localhost:39432/aippt"
    redis_url: str = "redis://localhost:16379/15"
    cors_origins: list[str] = ["http://localhost:39173"]
    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com"
    llm_model: str = "deepseek-v4-flash"
    # 保留旧文本配置供历史任务和本地配置兼容使用。
    llm_thinking_enabled: bool = False
    llm_timeout_seconds: float = 60
    # 所有新文本任务默认用 Sol，切换模型时使用 DeepSeek。
    unified_llm_enabled: bool = True
    unified_llm_api_key: str = ""
    unified_llm_base_url: str = "https://codex.wlbclub.com"
    unified_llm_model: str = "gpt-6.2-sol"
    unified_llm_reasoning_effort: str = "low"
    unified_llm_timeout_seconds: float = 300
    unified_llm_selectable_models: list[str] = Field(default_factory=list)
    unified_llm_selection_owner: str = ""
    deepseek_api_key: str = ""
    embedding_api_key: SecretStr = SecretStr("")
    embedding_base_url: str = ""
    embedding_model: str = ""
    knowledge_es_url: str = ""
    knowledge_es_index_prefix: str = "aippt_knowledge"
    knowledge_es_api_key: SecretStr = SecretStr("")
    knowledge_es_username: str = ""
    knowledge_es_password: SecretStr = SecretStr("")
    knowledge_es_timeout_seconds: float = Field(default=5, ge=1, le=30)
    knowledge_embedding_dimensions: int = Field(default=0, ge=0, le=4096)
    knowledge_embedding_batch_size: int = Field(default=8, ge=1, le=64)
    knowledge_embedding_timeout_seconds: float = Field(default=45, ge=1, le=120)
    knowledge_vector_similarity: float = Field(default=0.35, ge=0, le=1)
    # 单份 PPT 同时生成的页数。调高能缩短总时长，但容易触发供应商限流，
    # 且失败会成片出现；3 是延迟与稳定性之间比较稳妥的取值。
    slide_concurrency: int = 3
    # 仅 Worker 需要安装办公渲染引擎；API 与 Worker 配置相同的启用标记。
    preview_soffice: str = ""
    preview_pdftoppm: str = "pdftoppm"
    document_pandoc: str = "pandoc"
    document_visual_review: bool = True
    document_task_tokens: int = Field(default=240_000, ge=16_000, le=2_000_000)
    document_context_tokens: int = Field(default=64_000, ge=8_000, le=1_000_000)
    document_read_tokens: int = Field(default=8_000, ge=512, le=64_000)
    document_recovery_attempts: int = Field(default=2, ge=0, le=3)
    # Local-only access is enabled explicitly for one authenticated owner and directory.
    local_files_root: str = ""
    local_files_owner: str = ""
    local_files_backup_root: str = ""
    export_require_preview: bool = False
    jwt_secret: str = "dev-only-insecure-secret-change-me"
    jwt_algorithm: str = "HS256"
    # 本项目不做 refresh token，access token 默认 7 天
    jwt_expire_minutes: int = 60 * 24 * 7

    # 旧版原生生图环境变量。
    image_provider: Literal["openai", "bailian"] = "openai"
    image_api_key: str = ""
    image_base_url: str = "https://api.openai.com/v1"
    image_model: str = "gpt-image-1"
    # 原生配图、整页生图与参考图使用同一服务，独立于文本和图库凭据。
    skill_image_api_key: str = ""
    skill_image_base_url: str = "https://codex.wlbclub.com/v1"
    skill_image_model: str = "gpt-image-2.5-flare"
    skill_image_size: str = "2560x1440"
    skill_image_quality: str = "medium"
    skill_image_timeout_seconds: float = 180
    skill_image_concurrency: int = 3
    skill_image_references_enabled: bool = True
    # 保留旧 Skill 地址和凭据供历史任务及 DeepSeek 直连复用。
    skill_llm_api_key: str = ""
    skill_llm_base_url: str = "https://codex.wlbclub.com"
    skill_llm_model: str = "gpt-6.1-sol"
    skill_llm_reasoning_effort: str = "xhigh"
    skill_llm_timeout_seconds: float = 300
    skill_llm_streaming: bool = True
    skill_llm_concurrency: int = 3
    # 内容预算同样包含推理；已观测到单页完整响应需要超过 8K。
    skill_content_max_output_tokens: int = Field(default=16_384, ge=1024, le=393_216)
    skill_content_retry_max_output_tokens: int = Field(default=32_768, ge=1024, le=393_216)
    # 审核响应包含推理和最终 JSON，不能按可见文案长度设置输出上限。
    skill_review_max_output_tokens: int = Field(default=65_536, ge=1024, le=393_216)
    skill_review_retry_max_output_tokens: int = Field(default=131_072, ge=1024, le=393_216)
    skill_deck_timeout_seconds: int = 3600
    # 百炼业务空间 ID：填写后使用专属域名，覆盖 image_base_url
    image_workspace_id: str = ""
    unsplash_access_key: str = ""
    stock_search_timeout_seconds: float = 8
    qweather_api_host: str = ""
    qweather_api_key: str = ""
    amap_api_key: str = ""
    firecrawl_api_key: str = ""
    travel_service_timeout_seconds: float = 15
    travel_web_timeout_seconds: float = 60
    travel_web_concurrency: int = 2
    travel_web_requests_per_minute: int = 10
    travel_total_timeout_seconds: float = 300
    travel_service_retries: int = 1
    travel_video_max_candidates: int = 36
    travel_video_search_rounds: int = 3
    travel_video_max_selected: int = 4
    travel_video_timeout_seconds: float = 240
    travel_video_item_timeout_seconds: float = 40
    travel_video_max_duration_seconds: int = 900
    travel_video_max_download_mb: int = 100
    travel_video_cookie_file: str = ""
    travel_video_asr_enabled: bool = True
    travel_video_asr_model: str = "small"
    travel_video_asr_threads: int = 4
    travel_video_asr_timeout_seconds: float = 120
    image_timeout_seconds: float = 60

    storage_driver: Literal["local", "cos"] = "local"
    storage_local_dir: str = str(RUNTIME_DIR / "storage")
    media_cache_enabled: bool = True
    media_cache_max_mb: int = Field(default=1024, ge=0)
    media_cdn_base_url: str = ""
    cos_bucket: str = ""
    cos_region: str = ""
    cos_secret_id: str = ""
    cos_secret_key: str = ""

    # 上传体积上限。定得过大会让解析长时间占住请求线程
    max_upload_mb: int = 10
    max_image_mb: int = 8

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def max_image_bytes(self) -> int:
        return self.max_image_mb * 1024 * 1024


_model_lock = RLock()
_model_source: tuple | None = None
_model_config_error: str | None = None
_model_fields = tuple(
    name
    for name in Settings.model_fields
    if name.startswith(("unified_llm_", "llm_", "skill_llm_"))
    or name in {"deepseek_api_key", "skill_delivery_reasoning_effort"}
)


def _model_source_signature() -> tuple:
    path = Path(Settings.model_config["env_file"])
    try:
        info = path.stat()
        stamp = (info.st_mtime_ns, info.st_ctime_ns, info.st_size)
    except OSError:
        stamp = None
    return (str(path), stamp, tuple(os.environ.get(name.upper()) for name in _model_fields))


@lru_cache
def get_settings() -> Settings:
    global _model_source, _model_config_error
    settings = Settings()
    with _model_lock:
        _model_source = _model_source_signature()
        _model_config_error = None
    return settings


def refresh_model_settings(settings: Settings) -> None:
    """Reload local text-model settings while keeping infrastructure clients stable."""
    global _model_source, _model_config_error
    if settings.app_env != "development":
        return
    with _model_lock:
        signature = _model_source_signature()
        if signature == _model_source:
            return
        try:
            updated = Settings()
            if not updated.unified_llm_model.strip():
                raise ValueError("empty model")
        except (OSError, ValueError):
            _model_config_error = "模型配置无效，正在使用上一次有效配置。"
        else:
            for field in _model_fields:
                setattr(settings, field, getattr(updated, field))
            _model_config_error = None
        _model_source = signature


def model_config_error() -> str | None:
    return _model_config_error
