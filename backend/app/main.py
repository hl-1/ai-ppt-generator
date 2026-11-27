from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.core.config import get_settings
from app.core.model_selection import model_selection_scope, selector_enabled
from app.infrastructure.database import models  # noqa: F401  # 注册全部业务模型
from app.infrastructure.redis.client import close_redis, get_redis
from app.infrastructure.redis.queue import close_arq_pool


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # 启动时预热 Redis 连接池；退出时关闭，避免连接泄漏
    get_redis()
    import json

    from app.core.paths import SHARED_DIR
    from app.modules.agents.skills import load_skill

    for name in json.loads((SHARED_DIR / "skills/catalog.json").read_text()):
        load_skill(name)
    yield
    await close_arq_pool()
    await close_redis()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="AI PPT Generator API", lifespan=lifespan)
    if selector_enabled(settings):

        @app.middleware("http")
        async def pin_model_selection(request, call_next):
            with model_selection_scope(settings):
                return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(api_router)
    return app


app = create_app()
