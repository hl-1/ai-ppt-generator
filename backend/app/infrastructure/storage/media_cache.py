"""Bounded, disposable disk cache shared by API and worker on the storage volume."""

import hashlib
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from app.core.config import get_settings

_locks = [threading.RLock() for _ in range(64)]
_prune_lock = threading.Lock()


def root():
    return Path(get_settings().storage_local_dir) / ".media-cache"


def path(key):
    return root() / hashlib.sha256(key.encode()).hexdigest()


@contextmanager
def resource_lock(key):
    with _locks[int(hashlib.sha256(key.encode()).hexdigest()[:8], 16) % len(_locks)]:
        yield


def read(key):
    if not get_settings().media_cache_enabled:
        return None
    file = path(key)
    try:
        data = file.read_bytes()
        os.utime(file, None)
        return data
    except OSError:
        return None


def load_object(key):
    from app.infrastructure.storage import get_storage

    with resource_lock(key):
        cached = read(key)
        if cached is not None:
            return cached
        data = get_storage().load(key)
        write(key, data)
        return data


def write(key, data):
    settings = get_settings()
    limit = settings.media_cache_max_mb * 1024 * 1024
    if not settings.media_cache_enabled or not limit or len(data) > limit:
        return
    temporary = None
    try:
        root().mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=root(), prefix=".pending-", delete=False) as stream:
            temporary = stream.name
            stream.write(data)
        os.replace(temporary, path(key))
        temporary = None
        # Scan only cache-owned files; never evict persistent storage objects.
        if _prune_lock.acquire(blocking=False):
            try:
                entries = []
                for file in root().iterdir():
                    if len(file.name) != 64:
                        continue
                    try:
                        stat = file.stat()
                        entries.append((stat.st_mtime, stat.st_size, file))
                    except OSError:
                        continue
                total = sum(size for _, size, _ in entries)
                for _, size, file in sorted(entries):
                    if total <= limit:
                        break
                    file.unlink(missing_ok=True)
                    total -= size
                for file in root().glob(".pending-*"):
                    if time.time() - file.stat().st_mtime > 3600:
                        file.unlink(missing_ok=True)
            finally:
                _prune_lock.release()
    except OSError:
        pass  # A cache failure must not make a persisted image unavailable.
    finally:
        if temporary:
            try:
                Path(temporary).unlink(missing_ok=True)
            except OSError:
                pass
