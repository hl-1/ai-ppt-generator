"""Private JSON RPC host. Native user confirmation is enforced by Electron."""

import base64
import ctypes
import json
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from local_file_core import LocalFileError
from store import Store

TERMINAL = {"committed", "failed", "cancelled"}


class Host:
    def __init__(self, root, protected_root=None):
        self.store = Store(root)
        self.protected_root = Path(protected_root or self.store.root).resolve()
        self.backup = self.store.root / "backups"
        self.backup.mkdir(mode=0o700, exist_ok=True)
        if self.backup.is_symlink():
            raise ValueError("备份目录无效")
        os.chmod(self.backup, 0o700)
        self.profile = "device"
        self.processes = {}
        self.running = set()
        self.lock = threading.RLock()
        self.reconcile()

    def call_helper(
        self, root, operation, *, identifier=None, data=None, root_identity=None, **arguments
    ):
        if sys.platform != "darwin":
            raise LocalFileError("当前平台尚未通过本地沙箱验收", "unsupported_platform")
        payload = {
            "root": root,
            "backup_root": str(self.backup),
            "operation": operation,
            "arguments": arguments,
            "root_identity": root_identity
            or arguments.get("action", {}).get("scope_identity", [None])[0],
        }
        if data is not None:
            payload["data"] = base64.b64encode(data).decode("ascii")
            payload["empty_data"] = not data
        command = (
            [sys.executable, "--helper"]
            if getattr(sys, "frozen", False)
            else [sys.executable, "-I", "-B", str(Path(__file__).with_name("entry.py")), "--helper"]
        )
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd="/",
            env={"PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"},
            start_new_session=True,
        )
        if identifier:
            with self.lock:
                self.processes[identifier] = process
                row = self.store.one("SELECT cancelled FROM operations WHERE id=?", (identifier,))
                if row and row["cancelled"]:
                    self.kill(process)
        try:
            stdout, _ = process.communicate(json.dumps(payload).encode(), timeout=120)
            if process.returncode:
                raise LocalFileError("执行中断，正在核对文件状态", "interrupted")
            result = json.loads(stdout)
            if "error" in result:
                raise LocalFileError(result["error"]["message"], result["error"]["code"])
            return result["value"]
        except subprocess.TimeoutExpired as error:
            self.kill(process)
            process.communicate()
            raise LocalFileError("本地操作超时，需核对文件状态", "interrupted") from error
        finally:
            with self.lock:
                if identifier:
                    self.processes.pop(identifier, None)

    @staticmethod
    def kill(process):
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def grant(self, identifier, permission="read"):
        row = self.store.one(
            "SELECT * FROM grants WHERE id=? AND profile=? AND active=1", (identifier, self.profile)
        )
        if row is None or permission not in json.loads(row["permissions"]):
            raise LocalFileError("目录授权已失效，请重新选择目录", "access_denied")
        info = os.stat(row["path"], follow_symlinks=False)
        if [info.st_dev, info.st_ino] != json.loads(row["identity"]):
            raise LocalFileError("授权目录已被替换，请重新选择", "conflict")
        return row

    def add_grant(self, path, permissions):
        root = Path(path).resolve(strict=True)
        app = self.protected_root
        if (
            root in {Path("/"), Path.home()}
            or not root.is_dir()
            or root == app
            or root in app.parents
            or app in root.parents
        ):
            raise LocalFileError(
                "请选择独立的工作目录，不能授权系统根目录、整个主目录或应用数据目录"
            )
        if sys.platform == "darwin":
            buffer = ctypes.create_string_buffer(4096)
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.statfs(os.fsencode(root), ctypes.byref(buffer)):
                raise LocalFileError("无法核对工作目录所在卷")
            filesystem = buffer.raw[72:88].split(b"\0", 1)[0].decode("ascii")
            if filesystem != "apfs" and any(p in permissions for p in ("create", "delete")):
                raise LocalFileError("当前卷尚未通过写入验收，请选择本机 APFS 工作目录")
        allowed = ["read"] + [p for p in ("create", "delete") if p in permissions]
        info = root.stat()
        identifier = str(uuid.uuid4())
        self.store.write(
            "INSERT INTO grants(id,profile,path,identity,permissions,revision) VALUES(?,?,?,?,?,1)",
            (
                identifier,
                self.profile,
                str(root),
                json.dumps([info.st_dev, info.st_ino]),
                json.dumps(allowed),
            ),
        )
        return self.list_grants()

    def list_grants(self):
        rows = self.store.all("SELECT * FROM grants WHERE profile=? AND active=1", (self.profile,))
        for row in rows:
            row["permissions"] = json.loads(row["permissions"])
            row.pop("identity")
            row.pop("profile")
        return rows

    def revoke(self, identifier):
        if not self.store.one(
            "SELECT id FROM grants WHERE id=? AND profile=?", (identifier, self.profile)
        ):
            raise LocalFileError("找不到目录授权", "not_found")
        self.store.write("UPDATE grants SET active=0,revision=revision+1 WHERE id=?", (identifier,))
        for row in self.store.all(
            "SELECT id FROM operations WHERE grant_id=? "
            "AND state NOT IN ('committed','failed','cancelled')",
            (identifier,),
        ):
            self.cancel(row["id"])
        return self.list_grants()

    def operation(self, identifier, *, recovery=False):
        row = self.store.one("SELECT * FROM operations WHERE id=?", (str(uuid.UUID(identifier)),))
        if not row or (not recovery and row["profile"] != self.profile):
            raise LocalFileError("找不到本地操作", "not_found")
        row["action"] = json.loads(row["action"])
        return row

    def record(self, grant, action, state="awaiting_approval"):
        identifier = action["token"]
        action.update(
            {
                "grant_revision": grant["revision"],
                "root": grant["path"],
                "path": str(Path(grant["path"]) / action["relative"]),
            }
        )
        with self.store.lock, self.store.db:
            now = time.time()
            self.store.db.execute(
                "INSERT INTO operations(id,profile,grant_id,state,action,created,updated) "
                "VALUES(?,?,?,?,?,?,?)",
                (identifier, self.profile, grant["id"], state, json.dumps(action), now, now),
            )
            self.store.state(identifier, state)
        return self.operation(identifier)

    def prepare_delete(self, grant_id, relative):
        grant = self.grant(grant_id, "delete")
        snapshot = self.call_helper(
            grant["path"],
            "snapshot",
            relative=relative,
            root_identity=json.loads(grant["identity"]),
        )
        return self.record(
            grant,
            {
                "token": str(uuid.uuid4()),
                "operation": "delete",
                "relative": relative,
                **snapshot,
                "expires": time.time() + 300,
            },
        )

    def prepare_save(self, grant_id, relative, source, *, restores=None):
        grant = self.grant(grant_id, "create")
        source = Path(source)
        # Main owns the staging directory and supplies this path, never renderer input.
        if source.is_symlink() or not source.is_file() or source.stat().st_size > 20 * 1024**2:
            raise LocalFileError("暂存文件无效或超过 20 MiB")
        if self.call_helper(
            grant["path"], "inspect", relative=relative, root_identity=json.loads(grant["identity"])
        ):
            raise LocalFileError("目标已存在，请选择其他文件名", "conflict")
        scope = self.call_helper(
            grant["path"],
            "scope_identity",
            relative=relative,
            root_identity=json.loads(grant["identity"]),
        )
        import hashlib

        data = source.read_bytes()
        return self.record(
            grant,
            {
                "token": str(uuid.uuid4()),
                "operation": "save",
                "relative": relative,
                "scope_identity": scope,
                "source": str(source),
                "content_hash": hashlib.sha256(data).hexdigest(),
                "expires": time.time() + 300,
                "restores": restores,
            },
        )

    def execute(self, identifier):
        with self.lock:
            row = self.operation(identifier)
            if row["state"] in TERMINAL or identifier in self.running:
                return row
            if row["state"] != "awaiting_approval" or row["cancelled"]:
                raise LocalFileError("该操作需先核对结果，不能重复执行", "conflict")
            grant = self.grant(
                row["grant_id"], "delete" if row["action"]["operation"] == "delete" else "create"
            )
            action = row["action"]
            if action["grant_revision"] != grant["revision"] or time.time() > action["expires"]:
                raise LocalFileError("审批已过期，请重新确认", "conflict")
            self.running.add(identifier)
            self.store.state(identifier, "staging")
        try:
            data = None
            if action["operation"] == "save":
                import hashlib

                data = Path(action["source"]).read_bytes()
                if hashlib.sha256(data).hexdigest() != action["content_hash"]:
                    raise LocalFileError("待保存内容已变化", "conflict")
            action["backup_digest"] = self.call_helper(
                grant["path"], "backup", identifier=identifier, action=action, data=data
            )
            with self.lock:
                self.grant(
                    row["grant_id"], "delete" if action["operation"] == "delete" else "create"
                )
                if self.operation(identifier)["cancelled"]:
                    raise LocalFileError("操作已取消", "cancelled")
                self.store.state(identifier, "committing", action=action)
            self.call_helper(
                grant["path"], "apply", identifier=identifier, action=action, data=data
            )
            self.store.state(
                identifier,
                "committed",
                "文件已移入恢复区" if action["operation"] == "delete" else "文件已保存",
                action=action,
            )
        except (OSError, ValueError) as error:
            self.resolve(identifier, str(error))
        finally:
            with self.lock:
                self.running.discard(identifier)
        return self.operation(identifier)

    def resolve(self, identifier, message=""):
        row = self.operation(identifier, recovery=True)
        action = row["action"]
        if row["state"] in {"awaiting_approval", "staging"}:
            self.store.state(
                identifier,
                "cancelled" if row["cancelled"] else "failed",
                message or "操作在提交前中断，原文件未修改",
            )
            return
        try:
            result = self.call_helper(action["root"], "reconcile", action=action)
            if action.get("restore_of"):
                committed = (
                    result["current"]
                    and result.get("current_digest") == action["backup_digest"]
                    and not result["removed"]
                )
                unchanged = result["removed"] and result["digest"] == action["backup_digest"]
            elif action["operation"] == "delete":
                committed = (
                    result["removed"]
                    and result["removed"] == action["fingerprint"]
                    and result["digest"] == action["backup_digest"]
                )
                unchanged = result["current"] == action["fingerprint"] and not result["removed"]
            else:
                committed = (
                    result["current"]
                    and result["staged"]
                    and result["current"][:2] == result["staged"][:2]
                    and result.get("current_digest") == action["backup_digest"]
                )
                unchanged = not result["current"]
            if committed:
                self.store.state(identifier, "committed", message or "已核对文件提交结果")
            elif unchanged:
                self.store.state(
                    identifier,
                    "cancelled" if row["cancelled"] else "failed",
                    message or "已确认未提交",
                )
            else:
                self.store.state(
                    identifier, "needs_review", message or "存在冲突，请检查目标与恢复副本"
                )
        except (OSError, ValueError):
            self.store.state(
                identifier, "needs_review", message or "文件或卷暂时不可用，请重新核对"
            )

    def reconcile(self):
        for row in self.store.all(
            "SELECT id FROM operations WHERE state NOT IN ('committed','failed','cancelled')"
        ):
            with self.lock:
                if row["id"] not in self.running:
                    self.resolve(row["id"])

    def cancel(self, identifier):
        row = self.operation(identifier, recovery=True)
        if row["state"] in TERMINAL:
            return row
        self.store.write("UPDATE operations SET cancelled=1 WHERE id=?", (identifier,))
        with self.lock:
            process = self.processes.get(identifier)
            if process:
                self.kill(process)
            running = identifier in self.running
        if not running:
            self.resolve(identifier, "操作已取消")
        return self.operation(identifier, recovery=True)

    def stop_all(self):
        for row in self.store.all(
            "SELECT id FROM operations WHERE state NOT IN ('committed','failed','cancelled')"
        ):
            self.cancel(row["id"])
        return True

    def restore(self, identifier, grant_id):
        original = self.operation(identifier, recovery=True)
        action = original["action"]
        grant = self.grant(grant_id, "create")
        if action["operation"] != "delete" or original["state"] != "committed":
            raise LocalFileError("当前记录不能恢复", "conflict")
        if grant["path"] != action["root"]:
            raise LocalFileError("请选择原授权目录；恢复到其他位置请使用另存恢复副本", "conflict")
        with self.lock:
            previous = self.store.one(
                "SELECT id FROM operations WHERE json_extract(action,'$.restore_of')=? "
                "AND state IN ('committed','committing','needs_review')",
                (identifier,),
            )
            if previous:
                return self.operation(previous["id"], recovery=True)
            restore_id = str(uuid.uuid4())
            restored = dict(action, restore_of=identifier, grant_revision=grant["revision"])
            # Retain original token to address its journal; the restoration has its own RPC ID.
            now = time.time()
            self.store.write(
                "INSERT INTO operations(id,profile,grant_id,state,action,created,updated) "
                "VALUES(?,?,?,?,?,?,?)",
                (restore_id, self.profile, grant_id, "committing", json.dumps(restored), now, now),
            )
            self.running.add(restore_id)
        try:
            self.call_helper(grant["path"], "rollback", identifier=restore_id, action=restored)
            self.resolve(restore_id, "已恢复原文件")
        except (OSError, ValueError) as error:
            self.resolve(restore_id, str(error))
        finally:
            with self.lock:
                self.running.discard(restore_id)
        return self.operation(restore_id)

    def dispatch(self, method, args):
        if method == "hello":
            return {
                "protocol": 1,
                "schema": 1,
                "platform": sys.platform,
                "capabilities": ["read", "create", "recoverableDelete", "restore"]
                if sys.platform == "darwin"
                else [],
            }
        if method == "profile":
            self.stop_all()
            self.profile = args["profile"]
            return True
        if method == "grants":
            return self.list_grants()
        if method == "grant":
            return self.add_grant(args["path"], args["permissions"])
        if method == "revoke":
            return self.revoke(args["grant_id"])
        if method == "list":
            grant = self.grant(args["grant_id"])
            relative = args.get("relative", ".")
            entries, truncated = self.call_helper(
                grant["path"],
                "list",
                relative=relative,
                root_identity=json.loads(grant["identity"]),
            )
            return {"entries": entries, "truncated": truncated}
        if method == "read":
            grant = self.grant(args["grant_id"])
            return self.call_helper(
                grant["path"],
                "read",
                relative=args["relative"],
                root_identity=json.loads(grant["identity"]),
            )
        if method == "prepare_delete":
            return self.prepare_delete(**args)
        if method == "prepare_save":
            return self.prepare_save(**args)
        if method == "execute":
            return self.execute(args["operation_id"])
        if method == "restore":
            return self.restore(**args)
        if method == "backup":
            row = self.operation(args["operation_id"], recovery=True)
            return self.call_helper(row["action"]["root"], "read_backup", action=row["action"])
        if method == "operation":
            return self.operation(args["operation_id"], recovery=True)
        if method == "operations":
            return [
                self.operation(row["id"], recovery=True)
                for row in self.store.all(
                    "SELECT id FROM operations ORDER BY created DESC LIMIT 200"
                )
            ]
        if method == "events":
            self.operation(args["operation_id"], recovery=True)
            return self.store.all(
                "SELECT * FROM events WHERE operation_id=? AND seq>? ORDER BY seq LIMIT 500",
                (args["operation_id"], args.get("after_seq", 0)),
            )
        if method == "cancel":
            return self.cancel(args["operation_id"])
        if method == "reconcile":
            self.reconcile()
            return True
        if method == "outbox_put":
            payload = {"profile": self.profile, **args["payload"]}
            self.store.write(
                "INSERT INTO outbox(proposal_id,operation_id,payload) VALUES(?,?,?) "
                "ON CONFLICT(proposal_id) DO UPDATE SET "
                "operation_id=excluded.operation_id,payload=excluded.payload",
                (args["proposal_id"], args["operation_id"], json.dumps(payload)),
            )
            return True
        if method == "outbox":
            return [
                json.loads(row["payload"])
                for row in self.store.all("SELECT payload FROM outbox")
                if json.loads(row["payload"]).get("profile") == self.profile
            ]
        if method == "outbox_remove":
            self.store.write("DELETE FROM outbox WHERE proposal_id=?", (args["proposal_id"],))
            return True
        if method == "stop":
            return self.stop_all()
        raise LocalFileError("不支持的请求", "invalid_request")


def main():
    host = Host(
        sys.argv[sys.argv.index("--data") + 1],
        sys.argv[sys.argv.index("--protected-root") + 1]
        if "--protected-root" in sys.argv
        else None,
    )
    output_lock = threading.Lock()

    def answer(message):
        try:
            value = host.dispatch(message["method"], message.get("args", {}))
            result = {"id": message["id"], "value": value}
        except (OSError, ValueError, KeyError, TypeError) as error:
            result = {
                "id": message.get("id"),
                "error": {
                    "code": getattr(error, "code", "local_error"),
                    "message": str(error)
                    if isinstance(error, LocalFileError)
                    else "本地操作未完成，请检查权限和恢复记录",
                },
            }
        with output_lock:
            print(json.dumps(result, ensure_ascii=False), flush=True)

    with ThreadPoolExecutor(max_workers=4) as executor:
        try:
            for line in sys.stdin.buffer:
                if len(line) > 65536:
                    break
                executor.submit(answer, json.loads(line))
        finally:
            host.stop_all()
