"""Private filesystem implementation. Only the sandboxed helper calls this module."""

import ctypes
import hashlib
import json
import os
import stat
import sys
import uuid
from contextlib import contextmanager
from pathlib import Path

MAX_FILE = 20 * 1024**2
HISTORY = ".aippt-file-history"


class LocalFileError(ValueError):
    def __init__(self, message, code="invalid_document"):
        super().__init__(message)
        self.code = code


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


class LocalFileCore:
    def __init__(self, root: Path, backup_root: Path):
        # Both canonical paths are supplied by the trusted host, before sandboxing.
        self.root = root
        self.backup_root = backup_root

    def relative(self, raw: str) -> str:
        if not raw or len(raw) > 4000 or any(ord(char) < 32 for char in raw):
            raise LocalFileError("请指定有效的本地路径", "invalid_path")
        path = Path(raw).expanduser()
        if path.is_absolute():
            try:
                path = path.relative_to(self.root)
            except ValueError as error:
                raise LocalFileError("路径超出已授权目录", "local_access_denied") from error
        if any(part == ".." or part.startswith(".") for part in path.parts):
            raise LocalFileError("不能访问上级目录或隐藏文件", "local_access_denied")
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
            raise LocalFileError("不能修改授权目录自身", "invalid_path")
        with self.directory(parts[:-1]) as fd:
            yield fd, parts[-1]

    @staticmethod
    def info(fd, name):
        try:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            raise LocalFileError("仅支持普通文件和目录", "local_access_denied")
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
            raise LocalFileError("授权目录或父目录已变化，请重新确认", "local_conflict")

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
                raise LocalFileError("目录已变化，请重新确认", "local_conflict")
            entries = []
            for name in sorted(os.listdir(fd)):
                if name.startswith("."):
                    continue
                try:
                    info = self.info(fd, name)
                except LocalFileError:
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
                    raise LocalFileError("文件已变化，请重新确认", "local_conflict")
                if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                    raise LocalFileError("仅支持读取不超过 20 MB 的普通文件", "invalid_file")
                data = stream.read(limit + 1)
                if expected and fingerprint(os.fstat(stream.fileno())) != expected:
                    raise LocalFileError("文件读取过程中发生变化，请重试", "local_conflict")
                if len(data) > limit:
                    raise LocalFileError("文件超过读取上限", "invalid_file")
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
                raise LocalFileError("恢复记录无效", "local_conflict")
            return stream.read(MAX_FILE + 1)

    @contextmanager
    def backup_directory(self, token, create=False):
        token = str(uuid.UUID(token))
        root_fd = os.open(self.backup_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(root_fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise LocalFileError("独立备份目录权限不安全", "local_backup_unavailable")
            if create:
                try:
                    os.mkdir(token, 0o700, dir_fd=root_fd)
                    os.fsync(root_fd)
                except FileExistsError:
                    pass
            fd = os.open(token, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
            try:
                yield fd
            finally:
                os.close(fd)
        finally:
            os.close(root_fd)

    @staticmethod
    def _copy_metadata(src, dst, flags):
        # fcopyfile preserves macOS metadata, including extended attributes and ACLs.
        copy = ctypes.CDLL(None, use_errno=True).fcopyfile
        copy.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        copy.restype = ctypes.c_int
        if copy(src, dst, None, flags):
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))

    @staticmethod
    def _hash_file(fd):
        result = hashlib.sha256()
        os.lseek(fd, 0, os.SEEK_SET)
        while chunk := os.read(fd, 1024 * 1024):
            result.update(chunk)
        return result.hexdigest()

    def _tree(self, source, name, destination=None, target=None, *, depth=0, budget=None):
        """Hash an ordinary tree and optionally make an independent, no-clobber copy."""
        budget = budget if budget is not None else [0, 0]
        if depth > 64 or budget[0] >= 10000:
            raise LocalFileError("目录超过安全备份范围，请分批操作", "local_backup_limit")
        budget[0] += 1
        info = self.info(source, name)
        if info is None:
            raise LocalFileError("备份目标已不存在", "local_conflict")
        directory = stat.S_ISDIR(info.st_mode)
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        if directory:
            flags |= os.O_DIRECTORY
        fd = os.open(name, flags, dir_fd=source)
        out = None
        try:
            before = os.fstat(fd)
            if fingerprint(before) != fingerprint(info):
                raise LocalFileError("目标已变化，请重新确认", "local_conflict")
            digest = hashlib.sha256()
            digest.update(json.dumps([directory, stat.S_IMODE(before.st_mode)]).encode())
            if directory:
                if destination is not None:
                    os.mkdir(target, 0o700, dir_fd=destination)
                    out = os.open(
                        target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=destination
                    )
                for child in sorted(os.listdir(fd)):
                    child_digest = self._tree(fd, child, out, child, depth=depth + 1, budget=budget)
                    digest.update(json.dumps([child, child_digest], ensure_ascii=True).encode())
                if out is not None:
                    self._copy_metadata(fd, out, 7)  # COPYFILE_METADATA
                    os.fsync(out)
            else:
                budget[1] += before.st_size
                if budget[1] > 2 * 1024**3:
                    raise LocalFileError("备份超过 2 GB，请分批操作", "local_backup_limit")
                digest.update(self._hash_file(fd).encode())
                if destination is not None:
                    out = os.open(
                        target,
                        os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                        0o600,
                        dir_fd=destination,
                    )
                    os.lseek(fd, 0, os.SEEK_SET)
                    self._copy_metadata(fd, out, 15)  # COPYFILE_ALL, no hard link or clone
                    os.fsync(out)
            if fingerprint(os.fstat(fd)) != fingerprint(before):
                raise LocalFileError("备份过程中目标已变化，未执行文件操作", "local_conflict")
            return digest.hexdigest()
        finally:
            if out is not None:
                os.close(out)
            os.close(fd)

    def deletion_snapshot(self, relative, expected, scope):
        with self.parent(relative) as (parent, name):
            self.check_scope({"scope_identity": scope}, parent)
            current = self.info(parent, name)
            if current is None or fingerprint(current) != expected:
                raise LocalFileError("目标已变化，请重新确认", "local_conflict")
            digest = self._tree(parent, name)
            current = self.info(parent, name)
            if current is None or fingerprint(current) != expected:
                raise LocalFileError("目标已变化，请重新确认", "local_conflict")
            return digest

    def backup(self, action, data=None):
        """Publish a durable second copy before the separate mutation helper starts."""
        if action["operation"] not in {"save", "mkdir", "delete"}:
            raise LocalFileError("不支持的备份操作", "invalid_operation")
        with self.parent(action["relative"]) as (parent, name):
            self.check_scope(action, parent)
            current = self.info(parent, name)
            if action["operation"] == "delete":
                if current is None or fingerprint(current) != action["fingerprint"]:
                    raise LocalFileError("目标已变化，请重新确认", "local_conflict")
                planned = action.get("deletion_digest")
                if not planned or self._tree(parent, name) != planned:
                    raise LocalFileError("审批后文件内容已变化，请重新提交", "local_conflict")
            elif current is not None:
                raise LocalFileError("目标已存在，已保留原文件", "local_conflict")
            with self.backup_directory(action["token"], create=True) as backup:
                # A partially written snapshot is never accepted as a committed backup.
                if self.info(backup, "receipt.json") is not None:
                    receipt = json.loads(self.read_entry(backup, "receipt.json"))
                    self.verify_backup(action, backup, receipt["digest"])
                    return receipt["digest"]
                if self.info(backup, "payload") is not None:
                    raise LocalFileError(
                        "备份尚未完整提交，请重新提交操作", "local_backup_unavailable"
                    )
                if action["operation"] == "delete":
                    digest = self._tree(parent, name, backup, "payload")
                    if (
                        digest != planned
                        or self._tree(backup, "payload") != digest
                        or self._tree(parent, name) != digest
                    ):
                        raise LocalFileError(
                            "独立备份校验失败，原文件已保留", "local_backup_unavailable"
                        )
                elif action["operation"] == "save":
                    if data is None:
                        raise LocalFileError("缺少需要保存的文件")
                    self.write_entry(backup, "payload", data)
                    digest = self._tree(backup, "payload")
                else:
                    os.mkdir("payload", 0o700, dir_fd=backup)
                    digest = self._tree(backup, "payload")
                receipt = {
                    "token": action["token"],
                    "operation": action["operation"],
                    "root": action["root"],
                    "path": action["path"],
                    "digest": digest,
                }
                self.write_entry(
                    backup, "receipt.json", json.dumps(receipt, ensure_ascii=False).encode()
                )
                os.fsync(backup)
                return digest

    def verify_backup(self, action, backup, digest):
        try:
            receipt = json.loads(self.read_entry(backup, "receipt.json"))
            expected = {
                "token": action["token"],
                "operation": action["operation"],
                "root": action["root"],
                "path": action["path"],
                "digest": digest,
            }
            if receipt != expected or self._tree(backup, "payload") != digest:
                raise LocalFileError("独立备份校验失败，已保留现有文件", "local_backup_unavailable")
        except (OSError, ValueError) as error:
            raise LocalFileError(
                "独立备份不完整或已变化，已停止操作", "local_backup_unavailable"
            ) from error

    def _verify_commit_backup(self, action, parent, name, data):
        digest = action.get("backup_digest")
        if not digest:
            raise LocalFileError("未完成独立备份，已停止文件操作", "local_backup_unavailable")
        with self.backup_directory(action["token"]) as backup:
            self.verify_backup(action, backup, digest)
            if action["operation"] == "delete" and (
                digest != action.get("deletion_digest") or self._tree(parent, name) != digest
            ):
                raise LocalFileError("备份后文件已变化，请重新确认", "local_conflict")
            if action["operation"] == "save":
                if data is None or self.read_entry(backup, "payload") != data:
                    raise LocalFileError("保存内容与已验证备份不一致", "local_backup_unavailable")

    def apply(self, action, data=None):
        """The durable action exists before any filesystem mutation."""
        relative, operation = action["relative"], action["operation"]
        with self.parent(relative) as (parent, name), self.journal(action["token"]) as history:
            self.check_scope(action, parent)
            current = self.info(parent, name)
            if operation == "delete":
                if current is None or fingerprint(current) != action["fingerprint"]:
                    raise LocalFileError("目标已变化，需重新确认", "local_conflict")
                self._verify_commit_backup(action, parent, name, data)
                no_replace_rename(name, "removed", parent, history)
                # A concurrent replacement between stat and rename must be restored.
                try:
                    removed = os.stat("removed", dir_fd=history, follow_symlinks=False)
                    if (
                        fingerprint(removed) != action["fingerprint"]
                        or self._tree(history, "removed") != action["backup_digest"]
                    ):
                        raise LocalFileError("目标在操作时发生变化，已恢复", "local_conflict")
                except (OSError, LocalFileError):
                    # If something else occupies the original name, no-clobber rename
                    # preserves both the recovery journal and the newly added file.
                    no_replace_rename("removed", name, history, parent)
                    raise
                os.fsync(history)
                os.fsync(parent)
                return
            if current is not None:
                raise LocalFileError("目标已存在，已保留原文件", "local_conflict")
            self._verify_commit_backup(action, parent, name, data)
            if operation == "save":
                if data is None:
                    raise LocalFileError("缺少需要保存的文件")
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
                    digest = action.get("backup_digest")
                    if current and digest and self.info(history, "restore-identity"):
                        identity = json.loads(self.read_entry(history, "restore-identity"))
                        if (
                            fingerprint(current)[:2] == identity
                            and self._tree(parent, name) == digest
                        ):
                            return
                    if current is not None or not digest:
                        raise LocalFileError("无法核对待恢复文件，已保留现有文件", "local_conflict")
                    with self.backup_directory(action["token"]) as backup:
                        self.verify_backup(action, backup, digest)
                        stage = "restoring"
                        identity_file = self.info(history, "restore-identity")
                        if identity_file is None:
                            if self.info(history, stage) is not None:
                                raise LocalFileError(
                                    "存在未完成恢复副本，请检查恢复目录", "local_conflict"
                                )
                            self._tree(backup, "payload", history, stage)
                            if self._tree(history, stage) != digest:
                                raise LocalFileError("独立恢复副本校验失败", "local_conflict")
                            identity = fingerprint(self.info(history, stage))[:2]
                            self.write_entry(
                                history, "restore-identity", json.dumps(identity).encode()
                            )
                            os.fsync(history)
                        else:
                            identity = json.loads(self.read_entry(history, "restore-identity"))
                            staged = self.info(history, stage)
                            if (
                                staged is None
                                or fingerprint(staged)[:2] != identity
                                or self._tree(history, stage) != digest
                            ):
                                raise LocalFileError(
                                    "未完成恢复副本已变化，已保留备份", "local_conflict"
                                )
                        no_replace_rename(stage, name, history, parent)
                        os.fsync(parent)
                    return
                if (
                    current is not None
                    or fingerprint(removed) != action["fingerprint"]
                    or (
                        action.get("backup_digest")
                        and self._tree(history, "removed") != action["backup_digest"]
                    )
                ):
                    raise LocalFileError(
                        "原位置已占用或文件已变化，已保留恢复副本", "local_conflict"
                    )
                no_replace_rename("removed", name, history, parent)
                return
            if current is None:
                return  # Stopped before committing, or previously rolled back.
            if operation == "save":
                if digest := action.get("backup_digest"):
                    with self.backup_directory(action["token"]) as backup:
                        self.verify_backup(action, backup, digest)
                        data = self.read_entry(backup, "payload")
                staged = self.info(history, "staged")
                if not staged or fingerprint(current)[:2] != fingerprint(staged)[:2]:
                    raise LocalFileError("目标已被替换，保留当前文件", "local_conflict")
                file_bytes = self.read(relative)
                if (
                    data is None
                    or hashlib.sha256(file_bytes).digest() != hashlib.sha256(data).digest()
                ):
                    raise LocalFileError("文件已被修改，保留当前版本", "local_conflict")
            elif operation == "mkdir":
                try:
                    expected = json.loads(self.read_entry(history, "identity"))
                except (FileNotFoundError, ValueError) as error:
                    raise LocalFileError(
                        "无法核对新建目录，保留当前目录", "local_conflict"
                    ) from error
                if fingerprint(current)[:2] != expected:
                    raise LocalFileError("目录已被替换，保留当前目录", "local_conflict")
                with self.directory(Path(relative).parts) as fd:
                    if os.listdir(fd):
                        raise LocalFileError("目录内已有文件，保留当前目录", "local_conflict")
            no_replace_rename(name, "rolled-back", parent, history)
            moved = os.stat("rolled-back", dir_fd=history, follow_symlinks=False)
            if fingerprint(moved) != fingerprint(current):
                no_replace_rename("rolled-back", name, history, parent)
                raise LocalFileError("目标在回滚时发生变化，已恢复", "local_conflict")
