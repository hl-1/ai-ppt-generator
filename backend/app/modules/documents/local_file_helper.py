"""Fixed local-file subprocess. Sandboxing is installed before any file access."""

import base64
import ctypes
import json
import sys
import uuid
from pathlib import Path

# -I removes the script directory from sys.path. Only this trusted module is imported.
sys.path.insert(0, str(Path(__file__).parent))
from local_file_core import HISTORY, LocalFileCore, LocalFileError  # noqa: E402


def install_sandbox(root, backup, operation, action=None):
    if sys.platform != "darwin":
        raise LocalFileError("当前系统不支持本地文件沙箱", "local_sandbox_unavailable")
    # Use the native macOS Seatbelt API after trusted imports have finished.
    # The scope strings are quoted as SBPL string literals, never evaluated as code.
    root_rule = f"(subpath {json.dumps(root, ensure_ascii=False)})"
    backup_rule = f"(subpath {json.dumps(backup, ensure_ascii=False)})"
    profile = [
        "(version 1)",
        "(allow default)",
        "(deny network*)",
        "(deny process-fork)",
        "(deny process-exec)",
        "(deny file-read-data)",
        "(deny file-read-xattr)",
        "(deny file-write*)",
        f"(allow file-read-data file-read-xattr {root_rule})",
    ]
    if operation in {"backup", "apply", "rollback"}:
        token = str(uuid.UUID(action["token"]))
        backup_token = f"(subpath {json.dumps(str(Path(backup) / token), ensure_ascii=False)})"
        profile.append(f"(allow file-read-data file-read-xattr {backup_rule})")
        if operation == "backup":
            profile.append(f"(allow file-write* {backup_token})")
        else:
            # In addition to confinement to the authorized root, grant write permission
            # only to the approved target and that operation's recovery journal.
            relative = Path(action["relative"])
            if (
                relative.is_absolute()
                or not relative.parts
                or any(part == ".." or part.startswith(".") for part in relative.parts)
            ):
                raise LocalFileError("目标路径无效", "invalid_path")
            target = Path(root) / relative
            journal = Path(root) / HISTORY

            def quote(value):
                return json.dumps(str(value), ensure_ascii=False)

            profile.extend(
                [
                    f"(allow file-write* (subpath {quote(target)}))",
                    f"(allow file-write* (literal {quote(journal)}) "
                    f"(subpath {quote(journal / token)}))",
                ]
            )
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        init = libc.sandbox_init
        init.argtypes = [ctypes.c_char_p, ctypes.c_uint64, ctypes.POINTER(ctypes.c_char_p)]
        init.restype = ctypes.c_int
        error = ctypes.c_char_p()
        if init("\n".join(profile).encode(), 0, ctypes.byref(error)):
            if error:
                libc.sandbox_free_error(error)
            raise OSError("sandbox initialization failed")
    except (AttributeError, OSError) as error:
        raise LocalFileError(
            "系统文件沙箱启动失败，已停止操作", "local_sandbox_unavailable"
        ) from error


def execute(payload):
    operation = payload["operation"]
    if operation not in {
        "inspect",
        "scope_identity",
        "deletion_snapshot",
        "list",
        "read",
        "backup",
        "apply",
        "rollback",
    }:
        raise LocalFileError("不支持的文件操作", "invalid_operation")
    arguments = payload["arguments"]
    install_sandbox(payload["root"], payload["backup_root"], operation, arguments.get("action"))
    service = LocalFileCore(Path(payload["root"]), Path(payload["backup_root"]))
    data = payload["data"]
    if operation == "inspect":
        info = service.inspect(**arguments)
        return (
            {
                key: getattr(info, key)
                for key in ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns")
            }
            if info is not None
            else None
        )
    if operation == "read":
        return base64.b64encode(service.read(**arguments)).decode("ascii")
    if operation in {"backup", "apply", "rollback"}:
        arguments["data"] = base64.b64decode(data, validate=True) if data is not None else None
    return getattr(service, operation)(**arguments)


def main():
    try:
        payload = json.loads(sys.stdin.buffer.read())
        result = {"value": execute(payload)}
    except LocalFileError as error:
        result = {"error": {"message": str(error), "code": error.code}}
    except OSError as error:
        result = {"error": {"message": "本地文件操作未完成", "errno": error.errno}}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
