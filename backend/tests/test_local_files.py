import asyncio
import uuid
from types import SimpleNamespace

import pytest

from app.engine.documents.common import DocumentError
from app.modules.documents.local_agent import LocalPlan, is_local_request, prepare_action
from app.modules.documents.local_files import LocalFiles


@pytest.fixture(autouse=True)
def independent_backup_root(tmp_path_factory, monkeypatch):
    from app.core.config import get_settings

    root = tmp_path_factory.mktemp("local-file-backups")
    root.chmod(0o700)
    monkeypatch.setattr(get_settings(), "local_files_backup_root", str(root))
    monkeypatch.setenv("LOCAL_FILES_BACKUP_ROOT", str(root))


def apply_with_backup(service, receipt, data=None):
    receipt["backup_digest"] = service.backup(receipt, data)
    service.apply(receipt, data)


def action(service, operation, path, *, data=None, permission="ask", instruction=None):
    file_id = uuid.uuid4()
    inputs = {file_id: SimpleNamespace(filename="new.txt", format="txt")} if data else {}
    plan = LocalPlan(operation=operation, path=str(path), file_id=file_id if data else None)
    return prepare_action(service, plan, inputs, permission, instruction or str(path))


def test_reversible_save_and_conflict(tmp_path):
    service = LocalFiles(tmp_path)
    target = tmp_path / "new.txt"
    receipt = action(service, "save", target, data=b"initial")
    apply_with_backup(service, receipt, b"initial")
    assert target.read_bytes() == b"initial"
    with pytest.raises(DocumentError):
        apply_with_backup(service, receipt, b"other")
    target.write_bytes(b"changed externally")
    with pytest.raises(DocumentError, match="已被修改"):
        service.rollback(receipt, b"initial")
    assert target.read_bytes() == b"changed externally"
    target.write_bytes(b"initial")
    service.rollback(receipt, b"initial")
    assert not target.exists()
    service.rollback(receipt, b"initial")


def test_delete_is_recoverable_and_never_overwrites(tmp_path):
    service = LocalFiles(tmp_path)
    target = tmp_path / "original.txt"
    target.write_text("original")
    receipt = action(service, "delete", target)
    apply_with_backup(service, receipt)
    assert not target.exists()
    target.write_text("replacement")
    with pytest.raises(DocumentError, match="已占用"):
        service.rollback(receipt)
    assert target.read_text() == "replacement"
    target.unlink()
    service.rollback(receipt)
    assert target.read_text() == "original"
    service.rollback(receipt)


def test_mkdir_rollback_preserves_new_content(tmp_path):
    service = LocalFiles(tmp_path)
    target = tmp_path / "new"
    receipt = action(service, "mkdir", target)
    apply_with_backup(service, receipt)
    (target / "user.txt").write_text("important")
    with pytest.raises(DocumentError, match="已有文件"):
        service.rollback(receipt)
    assert (target / "user.txt").read_text() == "important"
    (target / "user.txt").unlink()
    service.rollback(receipt)
    assert not target.exists()


def test_refuse_changed_target_and_parent(tmp_path):
    service = LocalFiles(tmp_path)
    parent = tmp_path / "folder"
    parent.mkdir()
    target = parent / "original.txt"
    target.write_text("original")
    receipt = action(service, "delete", target)
    target.write_text("changed")
    with pytest.raises(DocumentError, match="目标已变化"):
        apply_with_backup(service, receipt)
    assert target.read_text() == "changed"
    receipt = action(service, "delete", target)
    parent.rename(tmp_path / "moved")
    parent.mkdir()
    target.write_text("replacement")
    with pytest.raises(DocumentError, match="父目录已变化"):
        apply_with_backup(service, receipt)
    assert target.read_text() == "replacement"
    assert (tmp_path / "moved" / target.name).read_text() == "changed"


def test_scope_and_permission_modes(tmp_path):
    service = LocalFiles(tmp_path)
    target = tmp_path / "data.txt"
    target.write_text("user file")
    (tmp_path / "symlink").symlink_to(tmp_path.parent, target_is_directory=True)
    with pytest.raises(DocumentError):
        service.relative("../outside")
    with pytest.raises(DocumentError):
        service.relative(".aippt-file-history")
    with pytest.raises(OSError):
        service.read("symlink/outside")
    with pytest.raises(DocumentError):
        service.inspect("symlink")
    for mode in ("ask", "auto"):
        assert (
            action(service, "delete", target, permission=mode, instruction=f"删除 {target}")[
                "state"
            ]
            == "pending"
        )
    assert (
        action(service, "delete", target, permission="full", instruction=f"删除 {target}")["state"]
        == "pending"
    )
    assert (
        action(service, "delete", target, permission="full", instruction=f"不要删除 {target}")[
            "state"
        ]
        == "pending"
    )
    assert (
        action(service, "delete", target, permission="full", instruction=f"删除 {target}.bak")[
            "state"
        ]
        == "pending"
    )
    assert (
        action(service, "read", target, permission="auto", instruction=f"读取 {target}")["state"]
        == "ready"
    )
    assert target.read_text() == "user file"


def test_recovery_before_mutation_and_after_interruption(tmp_path):
    service = LocalFiles(tmp_path)
    target = tmp_path / "new.txt"
    receipt = action(service, "save", target, data=b"content")
    service.rollback(receipt, b"content")
    assert not target.exists()
    # Worker can be killed after recording a receipt but after the atomic move.
    original = tmp_path / "remove.txt"
    original.write_text("original")
    receipt = action(service, "delete", original)
    apply_with_backup(service, receipt)
    service.rollback(receipt)
    assert original.read_text() == "original"


@pytest.mark.parametrize(
    "instruction",
    ["把这个文件的正文删掉", "删除文件中的第一段", "怎么删除这个文件", "翻译成英文：删除这个文件"],
)
def test_file_content_edits_and_questions_keep_their_normal_route(instruction):
    assert not is_local_request({"mode": "auto", "plugin": "auto", "instruction": instruction})


async def test_delete_workspace_file_reference_requests_local_path_then_approval(
    tmp_path, monkeypatch
):
    from httpx import ASGITransport, AsyncClient

    from app.core.config import get_settings
    from app.infrastructure.database.session import async_session_factory
    from app.infrastructure.redis.queue import close_arq_pool
    from app.main import app
    from app.modules.documents.models import DocumentFile, DocumentRun
    from app.modules.documents.tasks import execute_document_run

    base = "/api/v1/documents"
    target = tmp_path / "一句话.docx"
    target.write_text("local copy")
    email = f"local-{uuid.uuid4().hex}@example.com"
    settings = get_settings()
    monkeypatch.setattr(settings, "app_env", "development")
    monkeypatch.setattr(settings, "local_files_root", str(tmp_path))
    monkeypatch.setattr(settings, "local_files_owner", email)
    edit_id = uuid.uuid4()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            login = await client.post(
                "/api/v1/auth/register", json={"email": email, "password": "test-password-123"}
            )
            assert login.status_code == 201
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
            edit = await client.post(
                f"{base}/runs",
                headers=headers,
                json={
                    "request_key": str(edit_id),
                    "mode": "auto",
                    "instruction": "清空《一句话.docx》的正文",
                },
            )
            assert edit.status_code == 202, edit.text
            edit_id = edit.json()["id"]
            # The preceding document result only establishes a workspace filename.
            async with async_session_factory() as session:
                row = await session.get(DocumentRun, uuid.UUID(edit_id))
                row.status = "partial"
                row.result = {
                    "agent": "document-editor",
                    "message": "已清空《一句话.docx》的正文。",
                }
                await session.commit()

            async def submit(instruction, parent_id, *, file_id=None, execute=True):
                parent = (await client.get(f"{base}/runs/{parent_id}", headers=headers)).json()
                reply = (
                    {"reply_to": parent_id}
                    if parent["status"] == "waiting_user"
                    and parent["result"].get("pending_input", {}).get("kind") == "local_delete_path"
                    else {}
                )
                response = await client.post(
                    f"{base}/runs",
                    headers=headers,
                    json={
                        "request_key": str(uuid.uuid4()),
                        "mode": "auto",
                        "instruction": instruction,
                        "parent_run_id": parent_id,
                        **reply,
                        "local_permission": "full",
                        "file_ids": [str(file_id)] if file_id else [],
                    },
                )
                assert response.status_code == 202, response.text
                if not execute:
                    return response.json()
                run_id = response.json()["id"]
                await execute_document_run({}, run_id)
                return (await client.get(f"{base}/runs/{run_id}", headers=headers)).json()

            clarification = await submit("你再去把这个文件删掉", edit_id)
            assert clarification["status"] == "waiting_user", clarification["result"]
            assert clarification["result"]["agent"] == "local-file-agent"
            assert "本地文件路径" in clarification["result"]["message"]
            assert "local_action" not in clarification["result"]
            assert target.read_text() == "local copy"

            outside = await submit(str(tmp_path.parent / target.name), clarification["id"])
            assert outside["status"] == "waiting_user"
            assert outside["result"]["code"] == "local_access_denied"

            formatted_path = f"· {target}"
            copying_two_paths = await submit(f"{formatted_path}\n· {target}", outside["id"])
            assert copying_two_paths["result"]["pending_input"]["kind"] == "local_delete_path"
            assert "local_action" not in copying_two_paths["result"]

            # Reproduce a stored failure from the worker that sent the pasted path to text chat.
            legacy = await submit(formatted_path, clarification["id"], execute=False)
            async with async_session_factory() as session:
                row = await session.get(DocumentRun, uuid.UUID(legacy["id"]))
                row.status = "failed"
                row.result = {"message": "文档任务执行失败，请稍后重试"}
                row.events = [{"type": "agent_selected", "agent": "text-assistant"}]
                await session.commit()
            missing = await submit(f"本地路径是 {tmp_path / '不存在 (1).docx'}", legacy["id"])
            assert missing["result"]["agent"] == "local-file-agent"
            assert missing["result"]["code"] == "missing_local_file"
            assert missing["result"]["pending_input"]["kind"] == "local_delete_path"

            pending = await submit(formatted_path, missing["id"])
            assert pending["status"] == "waiting_user", pending["result"]
            assert pending["result"]["agent"] == "local-file-agent"
            action = pending["result"]["local_action"]
            assert action["path"] == str(target) and action["operation"] == "delete"
            assert target.read_text() == "local copy"

            # A saved v1 and a subsequently edited v2 share a document root.
            saved = await submit("保存本地副本", edit_id, execute=False)
            original, revision, unrelated = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
            async with async_session_factory() as session:
                row = await session.get(DocumentRun, uuid.UUID(saved["id"]))
                for file_id, root_id, version in [
                    (original, original, 1),
                    (revision, original, 2),
                    (unrelated, unrelated, 1),
                ]:
                    session.add(
                        DocumentFile(
                            id=file_id,
                            root_id=root_id,
                            version=version,
                            user_id=row.user_id,
                            filename=target.name,
                            format="docx",
                            size=42,
                        )
                    )
                row.status = "completed"
                row.result = {
                    "agent": "local-file-agent",
                    "local_action": {
                        "operation": "save",
                        "state": "done",
                        "path": str(target),
                        "root": str(tmp_path),
                        "file_id": str(original),
                    },
                }
                await session.commit()
            revised = await submit("改一下正文", saved["id"], file_id=original, execute=False)
            async with async_session_factory() as session:
                row = await session.get(DocumentRun, uuid.UUID(revised["id"]))
                row.status = "partial"
                row.result = {
                    "agent": "document-editor",
                    "previews": [{"file_id": str(revision), "page_count": 1, "pages": [1]}],
                    "files": [{"file_id": str(unrelated), "filename": target.name}],
                }
                await session.commit()

            unrelated_reference = await submit("把这个文件删掉", revised["id"], file_id=unrelated)
            assert unrelated_reference["result"]["pending_input"]["kind"] == "local_delete_path"
            assert "local_action" not in unrelated_reference["result"]
            remembered = await submit("把这个文件删掉", revised["id"], file_id=revision)
            assert remembered["status"] == "waiting_user", remembered["result"]
            assert remembered["result"]["local_action"]["path"] == str(target)
            assert target.read_text() == "local copy"

            # A reply tied to a question accepts a literal filename that looks like ordinary text.
            literal = tmp_path / "客户回访 归档"
            literal.write_text("another local copy")
            reply = {
                "request_key": str(uuid.uuid4()),
                "mode": "auto",
                "instruction": literal.name,
                "parent_run_id": unrelated_reference["id"],
                "reply_to": unrelated_reference["id"],
                "local_permission": "full",
            }
            mismatched = await client.post(
                f"{base}/runs", headers=headers, json={**reply, "reply_to": clarification["id"]}
            )
            assert mismatched.status_code == 409
            accepted = await client.post(f"{base}/runs", headers=headers, json=reply)
            assert accepted.status_code == 202, accepted.text
            reply_id = accepted.json()["id"]
            await execute_document_run({}, reply_id)
            state = (await client.get(f"{base}/runs/{reply_id}", headers=headers)).json()
            assert state["status"] == "waiting_user", state["result"]
            assert state["result"]["local_action"]["path"] == str(literal)
            assert literal.read_text() == "another local copy"
            duplicate = await client.post(f"{base}/runs", headers=headers, json=reply)
            assert duplicate.status_code == 202 and duplicate.json()["id"] == reply_id
            stale = await client.post(
                f"{base}/runs", headers=headers, json={**reply, "request_key": str(uuid.uuid4())}
            )
            assert stale.status_code == 409

            # Link to the older render turn, as a copied preview URL does.
            async def preview_visibility():
                response = await client.get(
                    f"{base}/runs/{revised['id']}/conversation", headers=headers
                )
                assert response.status_code == 200, response.text
                turns = {turn["id"]: turn for turn in response.json()}
                return {
                    key: turns[key]["removed_artifact_file_ids"]
                    for key in (saved["id"], revised["id"])
                }

            visible = {saved["id"]: [], revised["id"]: []}
            assert await preview_visibility() == visible
            # The attached file and the explicit deletion target need not be related.
            deletion = await submit(f"删除 {target}", revised["id"], file_id=unrelated)
            assert deletion["status"] == "waiting_user", deletion["result"]
            approved = await client.post(
                f"{base}/local-files/runs/{deletion['id']}/decision",
                headers=headers,
                json={"approve": True},
            )
            assert approved.status_code == 200, approved.text
            deletion_id = approved.json()["id"]
            await execute_document_run({}, deletion_id)
            assert not target.exists()
            assert await preview_visibility() == {
                saved["id"]: [str(original)],
                revised["id"]: sorted([str(original), str(revision)]),
            }
            restored = await client.post(
                f"{base}/local-files/runs/{deletion_id}/rollback", headers=headers
            )
            assert restored.status_code == 200, restored.text
            await execute_document_run({}, restored.json()["id"])
            assert target.read_text() == "local copy"
            assert await preview_visibility() == visible
    finally:
        await close_arq_pool()


async def test_approval_force_stop_and_recovery_flow(tmp_path, monkeypatch):
    from httpx import ASGITransport, AsyncClient

    from app.core.config import get_settings
    from app.infrastructure.database.session import async_session_factory
    from app.infrastructure.redis.queue import close_arq_pool, get_arq_pool
    from app.main import app
    from app.modules.documents.models import DocumentRun
    from app.modules.documents.tasks import execute_document_run
    from app.worker.isolation import stop_key, supervise

    base = "/api/v1/documents"
    local = f"{base}/local-files"
    target = tmp_path / "important.txt"
    target.write_text("keep this content")
    settings = get_settings()
    monkeypatch.setattr(settings, "app_env", "development")
    monkeypatch.setattr(settings, "local_files_root", str(tmp_path))
    email = f"local-{uuid.uuid4().hex}@example.com"
    monkeypatch.setattr(settings, "local_files_owner", email)

    async def plan(*args, **kwargs):
        return LocalPlan(operation="delete", path=str(target))

    monkeypatch.setattr("app.modules.documents.local_agent.StructuredChatClient.complete", plan)
    monkeypatch.setattr("app.modules.documents.tasks.chat_api_key", lambda **_: "test-key")
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:

            async def signup(address):
                res = await client.post(
                    "/api/v1/auth/register",
                    json={"email": address, "password": "test-password-123"},
                )
                assert res.status_code == 201
                return {"Authorization": f"Bearer {res.json()['access_token']}"}

            owner = await signup(email)
            other = await signup(f"local-other-{uuid.uuid4().hex}@example.com")
            assert (await client.get(f"{local}/capability", headers=owner)).json()["enabled"]
            assert not (await client.get(f"{local}/capability", headers=other)).json()["enabled"]

            async def submit():
                res = await client.post(
                    f"{base}/runs",
                    headers=owner,
                    json={
                        "request_key": str(uuid.uuid4()),
                        "mode": "auto",
                        "plugin": "local-files",
                        "instruction": f"删除 {target}",
                    },
                )
                assert res.status_code == 202, res.text
                identifier = res.json()["id"]
                await execute_document_run(
                    {"chat_model": object(), "chat_model_config": {"model": "test"}}, identifier
                )
                res = await client.get(f"{base}/runs/{identifier}", headers=owner)
                assert res.json()["status"] == "waiting_user", res.text
                return identifier

            first = await submit()
            res = await client.post(
                f"{local}/runs/{first}/decision", headers=other, json={"approve": True}
            )
            assert res.status_code == 404
            res = await client.post(f"{base}/runs/{first}/force-stop", headers=owner)
            assert res.json()["status"] == "cancelled"
            res = await client.post(
                f"{local}/runs/{first}/decision", headers=owner, json={"approve": True}
            )
            assert res.status_code == 409
            assert target.exists()

            second = await submit()
            res = await client.post(
                f"{local}/runs/{second}/decision", headers=owner, json={"approve": True}
            )
            assert res.status_code == 200, res.text
            child = res.json()["id"]
            assert target.exists()
            assert (
                await client.post(
                    f"{local}/runs/{second}/decision", headers=owner, json={"approve": True}
                )
            ).json()["id"] == child
            # Simulate the isolated worker being killed after the filesystem commit
            # but before writing its success result.
            async with async_session_factory() as session:
                run = await session.get(DocumentRun, uuid.UUID(child))
                receipt = {**run.request["local_action"], "state": "executing"}
                receipt["backup_digest"] = LocalFiles(tmp_path).backup(receipt)
                run.status = "running"
                run.result = {"local_action": receipt}
                await session.commit()
            marker = tmp_path / "worker-committed"
            runner = asyncio.create_task(
                supervise(
                    await get_arq_pool(),
                    child,
                    f"document:{child}",
                    "tests.local_files_probe:apply_then_wait",
                    [str(tmp_path), receipt, str(marker)],
                    {},
                    {"job_id": child, "job_try": 1},
                )
            )
            try:
                async with asyncio.timeout(10):
                    while not marker.exists():
                        await asyncio.sleep(0.02)
                assert not target.exists()
                stop = await client.post(f"{base}/runs/{child}/force-stop", headers=owner)
                await asyncio.wait_for(runner, timeout=2)
            finally:
                if not runner.done():
                    runner.cancel()
                    await asyncio.gather(runner, return_exceptions=True)
            assert stop.status_code == 200, stop.text
            assert stop.json()["status"] == "cancelled"
            assert stop.json()["result"]["local_action"]["state"] == "executing"
            assert await (await get_arq_pool()).exists(stop_key(f"document:{child}"))
            res = await client.post(f"{local}/runs/{child}/rollback", headers=owner)
            assert res.status_code == 200, res.text
            recovery = res.json()["id"]
            assert (await client.post(f"{local}/runs/{child}/rollback", headers=owner)).json()[
                "id"
            ] == recovery
            await execute_document_run({}, recovery)
            assert target.read_text() == "keep this content"
            original = (await client.get(f"{base}/runs/{child}", headers=owner)).json()
            assert original["result"]["local_action"]["state"] == "rolled_back"
            records = (await client.get(f"{local}/recoveries", headers=owner)).json()
            assert records[0]["id"] == child
            assert records[0]["action"]["state"] == "rolled_back"
            # Execute via the real document worker, including approval verification, backup
            # receipt persistence and the write-enabled sandbox.
            third = await submit()
            async with async_session_factory() as session:
                waiting = await session.get(DocumentRun, uuid.UUID(third))
                unapproved = DocumentRun(
                    id=uuid.uuid4(),
                    user_id=waiting.user_id,
                    request_key=uuid.uuid4(),
                    request={
                        "mode": "auto",
                        "plugin": "local-files",
                        "file_ids": [],
                        "instruction": "unapproved",
                        "local_action": waiting.result["local_action"],
                    },
                )
                session.add(unapproved)
                await session.commit()
                unapproved_id = str(unapproved.id)
            await execute_document_run({}, unapproved_id)
            denied = (await client.get(f"{base}/runs/{unapproved_id}", headers=owner)).json()
            assert denied["result"]["code"] == "local_approval_required"
            assert target.read_text() == "keep this content"
            approved = await client.post(
                f"{local}/runs/{third}/decision", headers=owner, json={"approve": True}
            )
            actual = approved.json()["id"]
            await execute_document_run({}, actual)
            completed = (await client.get(f"{base}/runs/{actual}", headers=owner)).json()
            assert completed["status"] == "completed", completed["result"]
            assert completed["result"]["local_action"]["backup_digest"]
            assert not target.exists()
            restored = await client.post(f"{local}/runs/{actual}/rollback", headers=owner)
            await execute_document_run({}, restored.json()["id"])
            assert target.read_text() == "keep this content"

            assert (await client.get(f"{local}/recoveries", headers=other)).json() == []
            assert (await client.get(f"{base}/runs/{recovery}", headers=owner)).json()[
                "status"
            ] == "completed"
            assert (await client.post(f"{local}/runs/{child}/rollback", headers=owner)).json()[
                "id"
            ] == recovery
    finally:
        await close_arq_pool()


def test_independent_backup_recovery_and_incomplete_backup(tmp_path):
    import shutil
    from pathlib import Path

    service = LocalFiles(tmp_path)
    target = tmp_path / "folder"
    target.mkdir()
    (target / "important.txt").write_text("original")
    (target / "inner").mkdir()
    (target / "inner" / "notes.txt").write_text("other")
    receipt = action(service, "delete", target)
    with pytest.raises(DocumentError, match="未完成独立备份"):
        service.apply(receipt)
    assert (target / "important.txt").read_text() == "original"
    apply_with_backup(service, receipt)
    assert not target.exists()
    backup = Path(receipt["backup_path"])
    assert (backup / "payload" / "important.txt").read_text() == "original"
    # Simulate loss of the original journal only inside the test temporary directory.
    shutil.rmtree(Path(receipt["recovery_path"]))
    service.rollback(receipt)
    assert (target / "important.txt").read_text() == "original"
    assert (target / "inner" / "notes.txt").read_text() == "other"
    assert (backup / "payload" / "important.txt").read_text() == "original"
    service.rollback(receipt)  # Retry after interruption must remain idempotent.


def test_directory_child_changed_after_approval(tmp_path):
    service = LocalFiles(tmp_path)
    target = tmp_path / "folder"
    target.mkdir()
    child = target / "child.txt"
    child.write_text("original")
    receipt = action(service, "delete", target)
    child.write_text("modified")
    with pytest.raises(DocumentError, match="审批后文件内容已变化"):
        service.backup(receipt)
    assert child.read_text() == "modified"


def test_backup_corruption_prevents_mutation(tmp_path):
    from pathlib import Path

    service = LocalFiles(tmp_path)
    target = tmp_path / "important.txt"
    target.write_text("original")
    receipt = action(service, "delete", target)
    receipt["backup_digest"] = service.backup(receipt)
    (Path(receipt["backup_path"]) / "payload").write_text("corrupted")
    with pytest.raises(DocumentError, match="独立备份"):
        service.apply(receipt)
    assert target.read_text() == "original"


def test_native_sandbox_restricts_actual_filesystem_modes(tmp_path):
    import json
    import subprocess
    import sys

    from app.modules.documents.local_files import HELPER

    root = tmp_path / "authorized"
    backup = tmp_path / "vault"
    outside = tmp_path / "outside.txt"
    root.mkdir()
    backup.mkdir(mode=0o700)
    outside.write_text("outside")
    target = root / "target.txt"
    other = root / "unrelated.txt"
    target.write_text("target")
    other.write_text("unrelated")
    token = str(uuid.uuid4())
    snapshot = backup / token
    snapshot.mkdir()
    (snapshot / "payload").write_text("backup")
    # Use disposable files, exercising the real OS policy directly without relying
    # on application path validation to deny these operations.
    probe = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from local_file_helper import install_sandbox
root, backup, outside, token, mode = sys.argv[2:]
install_sandbox(root, backup, mode, {"token": token, "relative": "target.txt"})
target = Path(root) / "target.txt"
other = Path(root) / "unrelated.txt"
payload = Path(backup) / token / "payload"
outside = Path(outside)
def permitted(action):
    try:
        action()
        return True
    except PermissionError:
        return False
print(json.dumps([
    permitted(lambda: target.read_bytes()),
    permitted(lambda: target.write_text("changed")),
    permitted(lambda: other.write_text("changed")),
    permitted(lambda: outside.read_bytes()),
    permitted(lambda: outside.write_text("changed")),
    permitted(lambda: payload.read_bytes()),
    permitted(lambda: payload.write_text("changed")),
]))
"""
    for mode, expected in [
        ("inspect", [True, False, False, False, False, False, False]),
        ("backup", [True, False, False, False, False, True, True]),
        ("apply", [True, True, False, False, False, True, False]),
    ]:
        process = subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                "-c",
                probe,
                str(HELPER.parent),
                str(root),
                str(backup),
                str(outside),
                token,
                mode,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(process.stdout) == expected
    assert outside.read_text() == "outside"
    assert other.read_text() == "unrelated"
