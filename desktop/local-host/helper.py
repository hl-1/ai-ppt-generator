"""One request per restricted process; imports only trusted bundled filesystem code."""

import base64
import json
import os
import stat
import sys
from contextlib import contextmanager
from pathlib import Path

from local_file_core import HISTORY, LocalFileCore, LocalFileError, fingerprint
from local_file_helper import install_sandbox


def execute(payload):
    root, backup = Path(payload["root"]), Path(payload["backup_root"])
    operation, args = payload["operation"], payload.get("arguments", {})
    action = args.get("action")
    sandbox_operation = {"snapshot": "inspect", "reconcile": "backup", "read_backup": "backup"}.get(
        operation, operation
    )
    install_sandbox(str(root), str(backup), sandbox_operation, action)

    class BoundCore(LocalFileCore):
        @contextmanager
        def directory(self, parts=()):
            with super().directory() as root_fd:
                fd = root_fd
                info = os.fstat(fd)
                expected = payload.get("root_identity")
                if expected and [info.st_dev, info.st_ino] != expected:
                    raise LocalFileError("授权目录已变化，请重新选择", "local_conflict")
                try:
                    for name in parts:
                        next_fd = os.open(
                            name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
                        )
                        if fd != root_fd:
                            os.close(fd)
                        fd = next_fd
                    yield fd
                finally:
                    if fd != root_fd:
                        os.close(fd)

    core = BoundCore(root, backup)
    if operation == "inspect":
        info = core.inspect(**args)
        if info is None:
            return None
        return {
            "fingerprint": fingerprint(info),
            "directory": stat.S_ISDIR(info.st_mode),
            "links": info.st_nlink,
            "flags": info.st_flags,
        }
    if operation == "snapshot":
        relative = core.relative(args["relative"])
        info = core.inspect(relative)
        if not info or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise LocalFileError("首版仅支持单个普通文件，暂不支持目录或硬链接", "unsupported_file")
        if info.st_size > 20 * 1024**2 or info.st_flags & (0x40000000 | 0x00000002):
            raise LocalFileError("文件过大、不可修改或尚未下载到本机", "unsupported_file")
        scope = core.scope_identity(relative)
        digest = core.deletion_snapshot(relative, fingerprint(info), scope)
        return {
            "fingerprint": fingerprint(info),
            "scope_identity": scope,
            "deletion_digest": digest,
        }
    if operation == "read_backup":
        with core.backup_directory(action["token"]) as fd:
            core.verify_backup(action, fd, action["backup_digest"])
            return base64.b64encode(core.read_entry(fd, "payload")).decode("ascii")
    if operation == "reconcile":
        relative = action["relative"]
        current = core.inspect(relative)
        result = {
            "current": fingerprint(current) if current else None,
            "removed": None,
            "staged": None,
            "digest": None,
        }
        # Reconciliation only reads an existing journal, never creates one.
        try:
            with core.directory((HISTORY, action["token"])) as fd:
                for name in ("removed", "staged"):
                    info = core.info(fd, name)
                    if info:
                        result[name] = fingerprint(info)
                        if name == "removed":
                            result["digest"] = core._tree(fd, name)
        except FileNotFoundError:
            pass
        if current and stat.S_ISREG(current.st_mode):
            with core.parent(relative) as (fd, name):
                result["current_digest"] = core._tree(fd, name)
        return result
    if operation == "read":
        return base64.b64encode(core.read(**args)).decode("ascii")
    if operation in {"backup", "apply", "rollback"}:
        # Data is read by the host before sandbox entry and sent on the private pipe.
        data = (
            base64.b64decode(payload["data"], validate=True)
            if payload.get("data")
            else (b"" if payload.get("empty_data") else None)
        )
        result = getattr(core, operation)(**args, data=data)
        if operation in {"apply", "rollback"}:
            with core.parent(action["relative"]) as (fd, _):
                os.fsync(fd)
            with core.directory((HISTORY, action["token"])) as fd:
                os.fsync(fd)
        return result
    if operation in {"scope_identity", "list"}:
        return getattr(core, operation)(**args)
    raise LocalFileError("不支持的本地操作", "invalid_operation")


def main():
    try:
        payload = json.loads(sys.stdin.buffer.read(32 * 1024**2))
        value = execute(payload)
        output = {"value": value}
    except (OSError, ValueError, KeyError) as error:
        output = {
            "error": {
                "code": getattr(error, "code", "local_io_error"),
                "message": str(error)
                if isinstance(error, LocalFileError)
                else "本地文件操作失败，已保留现有文件与备份",
            }
        }
    print(json.dumps(output, ensure_ascii=False))
