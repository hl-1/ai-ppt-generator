import asyncio
import os
import uuid
from types import SimpleNamespace

import pytest

from app.engine.documents.common import DocumentError
from app.modules.documents.local_agent import LocalPlan, prepare_action
from app.modules.documents.local_files import LocalFiles


def action(service, operation, path, *, data=None, permission="ask", instruction=None):
    file_id = uuid.uuid4()
    inputs = {file_id: SimpleNamespace(filename="new.txt", format="txt")} if data else {}
    plan = LocalPlan(operation=operation, path=str(path), file_id=file_id if data else None)
    return prepare_action(service, plan, inputs, permission, instruction or str(path))


def test_reversible_save_and_conflict(tmp_path):
    service = LocalFiles(tmp_path)
    target = tmp_path / "new.txt"
    receipt = action(service, "save", target, data=b"initial")
    service.apply(receipt, b"initial")
    assert target.read_bytes() == b"initial"
    with pytest.raises(DocumentError):
        service.apply(receipt, b"other")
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
    service.apply(receipt)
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
    service.apply(receipt)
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
        service.apply(receipt)
    assert target.read_text() == "changed"
    receipt = action(service, "delete", target)
    parent.rename(tmp_path / "moved")
    parent.mkdir()
    target.write_text("replacement")
    with pytest.raises(DocumentError, match="父目录已变化"):
        service.apply(receipt)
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
        == "ready"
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
    with (
        service.parent(receipt["relative"]) as (parent, name),
        service.journal(receipt["token"]) as history,
    ):
        os.rename(name, "removed", src_dir_fd=parent, dst_dir_fd=history)
    service.rollback(receipt)
    assert original.read_text() == "original"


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
            assert (await client.get(f"{local}/recoveries", headers=other)).json() == []
            assert (await client.get(f"{base}/runs/{recovery}", headers=owner)).json()[
                "status"
            ] == "completed"
            assert (await client.post(f"{local}/runs/{child}/rollback", headers=owner)).json()[
                "id"
            ] == recovery
    finally:
        await close_arq_pool()
