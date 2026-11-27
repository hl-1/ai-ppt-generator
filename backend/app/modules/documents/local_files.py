"""Files authorized by the local owner. Mutations are reversible and never overwrite."""

import ctypes
import errno
import hashlib
import json
import os
import stat
import sys
import uuid
from contextlib import contextmanager
from pathlib import Path

from app.core.config import get_settings
from app.engine.documents.common import MAX_FILE, DocumentError

HISTORY = ".aippt-file-history"
MUTATIONS = {"save", "mkdir", "delete"}
TOOLS = {
    "list": "list_local_files",
    "read": "read_local_file",
    "save": "save_local_file",
    "mkdir": "create_local_directory",
    "delete": "delete_local_file",
    "rollback": "rollback_local_file",
}


def allowed_root(email: str) -> Path | None:
    settings = get_settings()
    if (
        settings.app_env != "development"
        or not settings.local_files_root
        or not settings.local_files_owner
        or email.lower() != settings.local_files_owner.strip().lower()
        or sys.platform not in {"darwin", "linux"}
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


def fingerprint(info):
    return [info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns]


def no_replace_rename(src, dst, src_fd, dst_fd):
    # Both platforms expose a rename which fails if the destination already exists.
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename = libc.renameatx_np
        flags = 0x00000004  # RENAME_EXCL
    else:
        rename = libc.renameat2
        flags = 1  # RENAME_NOREPLACE
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(src_fd, os.fsencode(src), dst_fd, os.fsencode(dst), flags):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


class LocalFiles:
    def __init__(self, root: Path):
        self.root = root.resolve()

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

    @contextmanager
    def directory(self, parts=()):
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for name in parts:
                next_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = next_fd
            yield fd
        finally:
            os.close(fd)

    @contextmanager
    def parent(self, relative):
        parts = Path(self.relative(relative)).parts
        if not parts:
            raise DocumentError("不能修改授权目录自身", "invalid_path")
        with self.directory(parts[:-1]) as fd:
            yield fd, parts[-1]

    @staticmethod
    def info(fd, name):
        try:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            raise DocumentError("仅支持普通文件和目录", "local_access_denied")
        return info

    def scope_identity(self, relative):
        with self.directory() as root_fd:
            root = fingerprint(os.fstat(root_fd))[:2]
        if relative == ".":
            return [root, root]
        with self.parent(relative) as (parent, _):
            return [root, fingerprint(os.fstat(parent))[:2]]

    def check_scope(self, action, parent):
        with self.directory() as root_fd:
            identity = [fingerprint(os.fstat(root_fd))[:2], fingerprint(os.fstat(parent))[:2]]
        if identity != action["scope_identity"]:
            raise DocumentError("授权目录或父目录已变化，请重新确认", "local_conflict")

    def inspect(self, relative):
        if relative == ".":
            with self.directory() as fd:
                return os.fstat(fd)
        with self.parent(relative) as (fd, name):
            return self.info(fd, name)

    @contextmanager
    def journal(self, token):
        token = str(uuid.UUID(token))
        with self.directory() as root_fd:
            try:
                os.mkdir(HISTORY, 0o700, dir_fd=root_fd)
            except FileExistsError:
                pass
            history_fd = os.open(
                HISTORY, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd
            )
            try:
                try:
                    os.mkdir(token, 0o700, dir_fd=history_fd)
                except FileExistsError:
                    pass
                fd = os.open(token, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=history_fd)
                try:
                    yield fd
                finally:
                    os.close(fd)
            finally:
                os.close(history_fd)

    def list(self, relative, expected=None):
        with self.directory(Path(self.relative(relative)).parts) as fd:
            if expected and fingerprint(os.fstat(fd))[:2] != expected[:2]:
                raise DocumentError("目录已变化，请重新确认", "local_conflict")
            entries = []
            for name in sorted(os.listdir(fd)):
                if name.startswith("."):
                    continue
                try:
                    info = self.info(fd, name)
                except DocumentError:
                    continue
                if info is not None:
                    entries.append(
                        {
                            "name": name,
                            "directory": stat.S_ISDIR(info.st_mode),
                            "size": info.st_size,
                        }
                    )
                if len(entries) >= 201:
                    break
            return entries[:200], len(entries) > 200

    def read(self, relative, limit=MAX_FILE, expected=None):
        with self.parent(relative) as (fd, name):
            file_fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
            with os.fdopen(file_fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if expected and fingerprint(info) != expected:
                    raise DocumentError("文件已变化，请重新确认", "local_conflict")
                if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                    raise DocumentError("仅支持读取不超过 20 MB 的普通文件", "invalid_file")
                data = stream.read(limit + 1)
                if expected and fingerprint(os.fstat(stream.fileno())) != expected:
                    raise DocumentError("文件读取过程中发生变化，请重试", "local_conflict")
                if len(data) > limit:
                    raise DocumentError("文件超过读取上限", "invalid_file")
                return data

    @staticmethod
    def write_entry(fd, name, data):
        out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        with os.fdopen(out, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

    @staticmethod
    def read_entry(fd, name):
        file_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(file_fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise DocumentError("恢复记录无效", "local_conflict")
            return stream.read(MAX_FILE + 1)

    def apply(self, action, data=None):
        """The durable action exists before any filesystem mutation."""
        relative, operation = action["relative"], action["operation"]
        with self.parent(relative) as (parent, name), self.journal(action["token"]) as history:
            self.check_scope(action, parent)
            current = self.info(parent, name)
            if operation == "delete":
                if current is None or fingerprint(current) != action["fingerprint"]:
                    raise DocumentError("目标已变化，需重新确认", "local_conflict")
                no_replace_rename(name, "removed", parent, history)
                # A concurrent replacement between stat and rename must be restored.
                removed = os.stat("removed", dir_fd=history, follow_symlinks=False)
                if fingerprint(removed) != action["fingerprint"]:
                    no_replace_rename("removed", name, history, parent)
                    raise DocumentError("目标在操作时发生变化，已恢复", "local_conflict")
                return
            if current is not None:
                raise DocumentError("目标已存在，已保留原文件", "local_conflict")
            if operation == "save":
                if data is None:
                    raise DocumentError("缺少需要保存的文件")
                self.write_entry(history, "staged", data)
                # Retain the staged inode as proof of ownership and recovery source.
                os.link(
                    "staged", name, src_dir_fd=history, dst_dir_fd=parent, follow_symlinks=False
                )
            elif operation == "mkdir":
                os.mkdir("staged", 0o700, dir_fd=history)
                info = os.stat("staged", dir_fd=history, follow_symlinks=False)
                self.write_entry(history, "identity", json.dumps(fingerprint(info)[:2]).encode())
                no_replace_rename("staged", name, history, parent)

    def rollback(self, action, data=None):
        relative, operation = action["relative"], action["operation"]
        with self.parent(relative) as (parent, name), self.journal(action["token"]) as history:
            self.check_scope(action, parent)
            current = self.info(parent, name)
            if operation == "delete":
                removed = self.info(history, "removed")
                if removed is None:
                    if current and fingerprint(current) == action["fingerprint"]:
                        return  # Operation never ran, or already restored.
                    raise DocumentError("无法核对待恢复文件", "local_conflict")
                if current is not None or fingerprint(removed) != action["fingerprint"]:
                    raise DocumentError(
                        "原位置已占用或文件已变化，已保留恢复副本", "local_conflict"
                    )
                no_replace_rename("removed", name, history, parent)
                return
            if current is None:
                return  # Stopped before committing, or previously rolled back.
            if operation == "save":
                staged = self.info(history, "staged")
                if not staged or fingerprint(current)[:2] != fingerprint(staged)[:2]:
                    raise DocumentError("目标已被替换，保留当前文件", "local_conflict")
                file_bytes = self.read(relative)
                if (
                    data is None
                    or hashlib.sha256(file_bytes).digest() != hashlib.sha256(data).digest()
                ):
                    raise DocumentError("文件已被修改，保留当前版本", "local_conflict")
            elif operation == "mkdir":
                try:
                    expected = json.loads(self.read_entry(history, "identity"))
                except (FileNotFoundError, ValueError) as error:
                    raise DocumentError(
                        "无法核对新建目录，保留当前目录", "local_conflict"
                    ) from error
                if fingerprint(current)[:2] != expected:
                    raise DocumentError("目录已被替换，保留当前目录", "local_conflict")
                with self.directory(Path(relative).parts) as fd:
                    if os.listdir(fd):
                        raise DocumentError("目录内已有文件，保留当前目录", "local_conflict")
            no_replace_rename(name, "rolled-back", parent, history)
            moved = os.stat("rolled-back", dir_fd=history, follow_symlinks=False)
            if fingerprint(moved) != fingerprint(current):
                no_replace_rename("rolled-back", name, history, parent)
                raise DocumentError("目标在回滚时发生变化，已恢复", "local_conflict")


def local_error(error):
    if isinstance(error, DocumentError):
        return error
    if isinstance(error, FileExistsError):
        return DocumentError("目标已存在，已保留原文件", "local_conflict")
    if isinstance(error, FileNotFoundError):
        return DocumentError("目标文件或父目录不存在", "missing_local_file")
    if isinstance(error, OSError) and error.errno in {errno.ELOOP, errno.ENOTDIR, errno.EACCES}:
        return DocumentError("无法访问该路径，请检查目录权限", "local_access_denied")
    return DocumentError("本地文件操作未完成，可检查执行记录和恢复入口", "local_io_error")
