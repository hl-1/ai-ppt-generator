"""Scoped filesystem service. Every disk operation runs in a restricted helper."""

import base64
import errno
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from app.core.config import get_settings
from app.core.paths import LOCAL_DIR
from app.engine.documents.common import MAX_FILE, DocumentError
from app.modules.documents.local_file_core import HISTORY as HISTORY
from app.modules.documents.local_file_core import fingerprint as fingerprint

MUTATIONS = {"save", "mkdir", "delete"}
TOOLS = {
    "list": "list_local_files",
    "read": "read_local_file",
    "save": "save_local_file",
    "mkdir": "create_local_directory",
    "delete": "delete_local_file",
    "rollback": "rollback_local_file",
}

HELPER = Path(__file__).with_name("local_file_helper.py")


def allowed_root(email: str) -> Path | None:
    settings = get_settings()
    if (
        settings.app_env != "development"
        or not settings.local_files_root
        or not settings.local_files_owner
        or email.lower() != settings.local_files_owner.strip().lower()
        or sys.platform != "darwin"
    ):
        return None
    root = Path(settings.local_files_root).expanduser().resolve()
    if root in {Path(root.anchor), Path.home()} or not root.is_dir():
        return None
    return root


def require_root(email: str) -> Path:
    root = allowed_root(email)
    if root is None:
        raise DocumentError("本地文件功能未启用或当前账号没有目录权限", "local_access_denied")
    return root


class LocalFiles:
    def __init__(self, root: Path, backup_root: Path | None = None):
        self.root = root.resolve()
        configured = get_settings().local_files_backup_root
        backup_path = (backup_root or Path(configured or LOCAL_DIR / "file-backups")).expanduser()
        if backup_path.is_symlink():
            raise DocumentError("独立备份目录不能是符号链接", "local_backup_unavailable")
        self.backup_root = backup_path.resolve()
        if (
            self.root == self.backup_root
            or self.root in self.backup_root.parents
            or self.backup_root in self.root.parents
        ):
            raise DocumentError("备份目录必须与授权目录独立", "local_backup_unavailable")

    def relative(self, raw: str) -> str:
        if not raw or len(raw) > 4000 or any(ord(char) < 32 for char in raw):
            raise DocumentError("请指定有效的本地路径", "invalid_path")
        path = Path(raw).expanduser()
        if path.is_absolute():
            try:
                path = path.relative_to(self.root)
            except ValueError as error:
                raise DocumentError("路径超出已授权目录", "local_access_denied") from error
        if any(part == ".." or part.startswith(".") for part in path.parts):
            raise DocumentError("不能访问上级目录或隐藏文件", "local_access_denied")
        return str(path)

    def backup_path(self, token):
        return str(self.backup_root / token)

    def _call(self, operation, *, data=None, **arguments):
        if sys.platform != "darwin":
            raise DocumentError(
                "当前系统不支持本地文件沙箱，已停止操作", "local_sandbox_unavailable"
            )
        if operation == "backup":
            # This path is local administrator configuration, never model or client input.
            try:
                self.backup_root.mkdir(mode=0o700, exist_ok=True)
                if self.backup_root.is_symlink() or not self.backup_root.is_dir():
                    raise OSError("invalid backup root")
                info = self.backup_root.stat()
                if info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise OSError("backup directory must be private")
            except OSError as error:
                raise DocumentError(
                    "独立备份目录不可用，未修改原文件", "local_backup_unavailable"
                ) from error
        payload = json.dumps(
            {
                "operation": operation,
                "root": str(self.root),
                "backup_root": str(self.backup_root),
                "arguments": arguments,
                "data": base64.b64encode(data).decode("ascii") if data is not None else None,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        # Keep inherited credentials and descriptors out of the helper.
        # Remain in the isolated Worker's process group so force-stop also kills the helper.
        try:
            process = subprocess.run(
                [sys.executable, "-I", "-S", "-B", str(HELPER)],
                input=payload,
                capture_output=True,
                cwd="/",
                env={"PATH": "/usr/bin:/bin", "HOME": "/var/empty", "LANG": "en_US.UTF-8"},
                timeout=120,
                check=False,
            )
            if process.returncode != 0:
                raise DocumentError(
                    "本地文件沙箱执行失败，请检查恢复记录", "local_sandbox_unavailable"
                )
            result = json.loads(process.stdout)
        except (OSError, subprocess.TimeoutExpired, ValueError) as error:
            if isinstance(error, DocumentError):
                raise
            raise DocumentError(
                "本地文件沙箱未完成，请检查恢复记录", "local_sandbox_unavailable"
            ) from error
        if failure := result.get("error"):
            if failure.get("errno") is not None:
                raise OSError(failure["errno"], failure["message"])
            raise DocumentError(failure["message"], failure["code"])
        return result["value"]

    def inspect(self, relative):
        info = self._call("inspect", relative=self.relative(relative))
        return SimpleNamespace(**info) if info is not None else None

    def scope_identity(self, relative):
        return self._call("scope_identity", relative=self.relative(relative))

    def list(self, relative, expected=None):
        return self._call("list", relative=self.relative(relative), expected=expected)

    def read(self, relative, limit=MAX_FILE, expected=None):
        return base64.b64decode(
            self._call("read", relative=self.relative(relative), limit=limit, expected=expected),
            validate=True,
        )

    def deletion_snapshot(self, relative, expected, scope):
        return self._call(
            "deletion_snapshot", relative=self.relative(relative), expected=expected, scope=scope
        )

    def backup(self, action, data=None):
        return self._call("backup", action=action, data=data)

    def apply(self, action, data=None):
        return self._call("apply", action=action, data=data)

    def rollback(self, action, data=None):
        return self._call("rollback", action=action, data=data)


def local_error(error):
    if isinstance(error, DocumentError):
        return error
    if isinstance(error, FileExistsError):
        return DocumentError("目标已存在，已保留原文件", "local_conflict")
    if isinstance(error, FileNotFoundError):
        return DocumentError("目标文件或父目录不存在", "missing_local_file")
    if isinstance(error, OSError) and error.errno in {
        errno.ELOOP,
        errno.ENOTDIR,
        errno.EACCES,
        errno.EPERM,
    }:
        return DocumentError("无法访问该路径，请检查目录权限", "local_access_denied")
    return DocumentError("本地文件操作未完成，可检查执行记录和恢复入口", "local_io_error")
