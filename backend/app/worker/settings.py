from arq import cron
from arq.connections import RedisSettings
from arq.worker import func

from app.core.config import get_settings
from app.infrastructure.database import models  # noqa: F401  # Worker 独立启动时注册全部模型
from app.infrastructure.redis.namespace import redis_key
from app.modules.agents.multi_tasks import execute_multi_agent_run
from app.modules.agents.tasks import execute_agent_run, reconcile_agent_runs
from app.modules.decks.preview_tasks import generate_preview
from app.modules.decks.tasks import generate_deck
from app.modules.documents.tasks import execute_document_run, reconcile_document_runs
from app.modules.image_decks.display_tasks import prepare_display_assets
from app.modules.image_decks.preparation_jobs import (
    prepare_outline_content,
    reconcile_content_preparation,
)
from app.modules.knowledge.indexing import execute_knowledge_index
from app.modules.knowledge.tasks import (
    execute_knowledge_import,
    execute_rag_query,
    reconcile_knowledge_jobs,
)
from app.modules.media.tasks import generate_slide_images
from app.modules.outlines.proposal import generate_outline_proposal
from app.modules.outlines.tasks import generate_outline
from app.modules.projects.naming import generate_project_title
from app.modules.travel.research import generate_travel_research
from app.modules.workbench.naming import generate_conversation_title
from app.worker.context import shutdown, startup
from app.worker.isolation import isolated
from app.worker.retry import MAX_TRIES


class WorkerSettings:
    functions = [
        func(isolated(generate_project_title), timeout=60, max_tries=1),
        func(isolated(generate_conversation_title), timeout=60, max_tries=1),
        func(
            isolated(execute_multi_agent_run),
            timeout=max(
                get_settings().agent_timeout_seconds, get_settings().skill_deck_timeout_seconds
            )
            + 30,
        ),
        func(
            isolated(generate_outline),
            timeout=max(900, get_settings().skill_deck_timeout_seconds) + 30,
        ),
        func(
            isolated(prepare_outline_content),
            timeout=get_settings().skill_deck_timeout_seconds + 30,
        ),
        func(isolated(generate_outline_proposal), timeout=100, max_tries=1),
        isolated(generate_deck),
        isolated(generate_preview),
        func(isolated(execute_document_run), timeout=365, max_tries=30, keep_result=0),
        isolated(generate_slide_images),
        func(prepare_display_assets, timeout=300, max_tries=2, keep_result=30),
        func(isolated(execute_knowledge_import), timeout=330, max_tries=1, keep_result=0),
        func(isolated(execute_knowledge_index), timeout=270, max_tries=1, keep_result=0),
        func(isolated(execute_rag_query), timeout=330, max_tries=1, keep_result=0),
        isolated(generate_travel_research),
        func(
            isolated(execute_agent_run),
            timeout=max(
                get_settings().agent_timeout_seconds, get_settings().skill_deck_timeout_seconds
            )
            + 30,
        ),
    ]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    # Let independent text/image requests overlap, with one slot for dispatch/maintenance.
    # Provider admission in budgets.py continues to cap each type across all roots.
    max_jobs = (
        max(
            1,
            get_settings().slide_concurrency,
            get_settings().skill_llm_concurrency,
            get_settings().skill_delivery_text_concurrency,
        )
        + max(
            1,
            get_settings().skill_image_concurrency,
            get_settings().skill_delivery_image_concurrency,
        )
        + 1
    )
    # 整份生成在任务内部并发，耗时随页数增长，超时需要比大纲宽松得多
    job_timeout = 15 * 60
    max_tries = MAX_TRIES
    allow_abort_jobs = True
    queue_name = redis_key("arq:queue")
    cron_jobs = [
        cron(reconcile_agent_runs, second={0, 30}, run_at_startup=True),
        cron(reconcile_document_runs, second={8, 38}, run_at_startup=True),
        cron(reconcile_content_preparation, second={15, 45}, run_at_startup=True),
        cron(reconcile_knowledge_jobs, second={22, 52}, run_at_startup=True),
    ]
    job_completion_wait = 15
    log_results = False
