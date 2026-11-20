"""ARQ 0.28 compatibility boundary; its public queue setting omits internal keys.

Keep this adapter centralized and version-tested. Never patch installed source.
"""

import importlib.metadata

from app.core.config import get_settings


def redis_key(value: str) -> str:
    prefix = get_settings().redis_prefix
    return value if not prefix or value.startswith(prefix) else prefix + value


def configure_arq_namespace() -> None:
    import arq.connections
    import arq.constants
    import arq.jobs
    import arq.worker

    if importlib.metadata.version("arq") != "0.28.0":
        raise RuntimeError("ARQ namespace adapter requires arq==0.28.0")
    for module in (arq.constants, arq.connections, arq.jobs, arq.worker):
        for name, value in vars(module).copy().items():
            if isinstance(value, str) and value.startswith("arq:"):
                setattr(module, name, redis_key(value))
    for fn in (
        arq.connections.ArqRedis.__init__,
        arq.connections.create_pool,
        arq.jobs.Job.__init__,
        arq.worker.Worker.__init__,
    ):
        if fn.__defaults__:
            fn.__defaults__ = tuple(
                redis_key(v) if isinstance(v, str) and v.startswith("arq:") else v
                for v in fn.__defaults__
            )
        if fn.__kwdefaults__:
            fn.__kwdefaults__ = {
                k: redis_key(v) if isinstance(v, str) and v.startswith("arq:") else v
                for k, v in fn.__kwdefaults__.items()
            }
