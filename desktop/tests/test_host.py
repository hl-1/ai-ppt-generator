"""Real macOS sandbox and durable filesystem failure tests; no backend or middleware."""

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "desktop/local-host"), str(ROOT / "backend/app/modules/documents")]
from host import Host  # noqa: E402
from local_file_core import LocalFileError  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS Seatbelt integration")


@pytest.fixture
def workspace(tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    (folder / "original.txt").write_text("user content")
    host = Host(tmp_path / "data")
    grant = host.add_grant(str(folder), ["read", "create", "delete"])[0]
    yield host, grant, folder
    host.stop_all()
    host.store.db.close()


def test_delete_restore_is_idempotent_and_preserves_metadata(workspace):
    host, grant, folder = workspace
    target = folder / "original.txt"
    target.chmod(0o640)
    subprocess.run(["/usr/bin/xattr", "-w", "com.aippt.test", "metadata", str(target)], check=True)
    operation = host.prepare_delete(grant["id"], target.name)
    result = host.execute(operation["id"])
    assert result["state"] == "committed"
    assert not target.exists()
    assert host.execute(operation["id"])["state"] == "committed"
    restored = host.restore(operation["id"], grant["id"])
    assert restored["state"] == "committed"
    assert target.read_text() == "user content"
    assert target.stat().st_mode & 0o777 == 0o640
    assert (
        subprocess.check_output(["/usr/bin/xattr", "-p", "com.aippt.test", str(target)]).strip()
        == b"metadata"
    )
    assert host.restore(operation["id"], grant["id"])["id"] == restored["id"]


def test_changed_target_is_preserved(workspace):
    host, grant, folder = workspace
    operation = host.prepare_delete(grant["id"], "original.txt")
    (folder / "original.txt").write_text("external edit")
    assert host.execute(operation["id"])["state"] == "failed"
    assert (folder / "original.txt").read_text() == "external edit"


def test_backup_corruption_blocks_commit(workspace):
    host, grant, folder = workspace
    operation = host.prepare_delete(grant["id"], "original.txt")
    action = operation["action"]
    action["backup_digest"] = host.call_helper(grant["path"], "backup", action=action)
    (host.backup / operation["id"] / "payload").write_text("corrupt")
    result = host.execute(operation["id"])
    assert result["state"] == "failed"
    assert (folder / "original.txt").read_text() == "user content"


def test_restore_does_not_overwrite_new_file(workspace):
    host, grant, folder = workspace
    operation = host.prepare_delete(grant["id"], "original.txt")
    assert host.execute(operation["id"])["state"] == "committed"
    (folder / "original.txt").write_text("new user file")
    assert host.restore(operation["id"], grant["id"])["state"] in {"failed", "needs_review"}
    assert (folder / "original.txt").read_text() == "new user file"
    assert (host.backup / operation["id"] / "payload").read_text() == "user content"


def test_revoke_and_cancel_prevent_execution(workspace):
    host, grant, folder = workspace
    operation = host.prepare_delete(grant["id"], "original.txt")
    host.revoke(grant["id"])
    assert host.execute(operation["id"])["state"] == "cancelled"
    assert (folder / "original.txt").exists()


def test_reconcile_commit_without_sqlite_result(workspace):
    host, grant, folder = workspace
    operation = host.prepare_delete(grant["id"], "original.txt")
    action = operation["action"]
    action["backup_digest"] = host.call_helper(grant["path"], "backup", action=action)
    host.store.state(operation["id"], "committing", action=action)
    host.call_helper(grant["path"], "apply", action=action)
    host.reconcile()
    assert host.operation(operation["id"])["state"] == "committed"
    assert not (folder / "original.txt").exists()


def test_reconcile_before_commit_never_replays(workspace):
    host, grant, folder = workspace
    operation = host.prepare_delete(grant["id"], "original.txt")
    host.store.state(operation["id"], "staging")
    host.reconcile()
    assert host.operation(operation["id"])["state"] == "failed"
    assert (folder / "original.txt").exists()


def test_concurrent_execution_consumes_operation_once(workspace):
    host, grant, folder = workspace
    operation = host.prepare_delete(grant["id"], "original.txt")
    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(host.execute, [operation["id"]] * 2))
    assert host.operation(operation["id"])["state"] == "committed"
    assert (
        len(
            host.store.all(
                "SELECT * FROM events WHERE operation_id=? AND type='committed'", (operation["id"],)
            )
        )
        == 1
    )


def test_save_conflict_and_content_hash(workspace, tmp_path):
    host, grant, folder = workspace
    source = tmp_path / "download"
    source.write_bytes(b"new content")
    operation = host.prepare_save(grant["id"], "saved.txt", source)
    assert host.execute(operation["id"])["state"] == "committed"
    assert (folder / "saved.txt").read_bytes() == b"new content"
    with pytest.raises(LocalFileError, match="已存在"):
        host.prepare_save(grant["id"], "saved.txt", source)
    changed = host.prepare_save(grant["id"], "changed.txt", source)
    source.write_bytes(b"tampered")
    assert host.execute(changed["id"])["state"] == "failed"
    assert not (folder / "changed.txt").exists()


def test_path_escape_symlink_and_hardlink_are_rejected(workspace, tmp_path):
    host, grant, folder = workspace
    (folder / "link").symlink_to(tmp_path)
    (tmp_path / "outside.txt").write_text("outside")
    os.link(folder / "original.txt", folder / "hardlink.txt")
    for relative in [
        "../outside.txt",
        "link/outside.txt",
        "hardlink.txt",
        ".aippt-file-history/test",
    ]:
        with pytest.raises(LocalFileError):
            host.prepare_delete(grant["id"], relative)
    assert (tmp_path / "outside.txt").read_text() == "outside"


def test_profiles_isolate_grants_and_revoke_pending_approval(workspace):
    host, grant, folder = workspace
    operation = host.prepare_delete(grant["id"], "original.txt")
    host.dispatch("profile", {"profile": "another-account"})
    assert host.list_grants() == []
    with pytest.raises(LocalFileError):
        host.grant(grant["id"])
    assert host.operation(operation["id"], recovery=True)["state"] == "cancelled"
    assert (folder / "original.txt").exists()


def test_independent_backup_recovers_without_recovery_file(workspace):
    host, grant, folder = workspace
    operation = host.prepare_delete(grant["id"], "original.txt")
    assert host.execute(operation["id"])["state"] == "committed"
    (folder / ".aippt-file-history" / operation["id"] / "removed").unlink()
    assert host.restore(operation["id"], grant["id"])["state"] == "committed"
    assert (folder / "original.txt").read_text() == "user content"


def test_replaced_root_cannot_be_read_by_helper(workspace, tmp_path):
    host, grant, folder = workspace
    identity = host.grant(grant["id"])["identity"]
    import json

    folder.rename(tmp_path / "moved")
    folder.mkdir()
    (folder / "original.txt").write_text("replacement")
    with pytest.raises(LocalFileError, match="授权目录已变化"):
        host.call_helper(
            str(folder), "read", relative="original.txt", root_identity=json.loads(identity)
        )


def test_concurrent_restore_uses_one_operation(workspace):
    host, grant, folder = workspace
    deletion = host.prepare_delete(grant["id"], "original.txt")
    host.execute(deletion["id"])
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: host.restore(deletion["id"], grant["id"]), range(2)))
    assert len({row["id"] for row in results}) == 1
    assert (folder / "original.txt").read_text() == "user content"


def test_reconciliation_skips_running_file_operation(workspace):
    host, grant, _folder = workspace
    deletion = host.prepare_delete(grant["id"], "original.txt")
    host.store.state(deletion["id"], "staging")
    host.running.add(deletion["id"])
    host.reconcile()
    assert host.operation(deletion["id"])["state"] == "staging"
    host.running.clear()


def test_outbox_remains_with_original_profile_after_switch(workspace):
    host, _grant, _folder = workspace
    host.dispatch("profile", {"profile": "new-account"})
    host.dispatch(
        "outbox_put",
        {
            "proposal_id": "proposal",
            "operation_id": "receipt",
            "payload": {"profile": "device", "state": "committed"},
        },
    )
    assert host.dispatch("outbox", {}) == []
    host.dispatch("profile", {"profile": "device"})
    assert host.dispatch("outbox", {})[0]["state"] == "committed"


def test_unavailable_directory_can_still_be_revoked(workspace, tmp_path):
    host, grant, folder = workspace
    folder.rename(tmp_path / "moved")
    assert host.revoke(grant["id"]) == []


def test_application_profile_siblings_cannot_be_granted(tmp_path):
    profile = tmp_path / "profile"
    staging = profile / "staging"
    staging.mkdir(parents=True)
    host = Host(profile / "files", protected_root=profile)
    try:
        with pytest.raises(LocalFileError, match="应用数据目录"):
            host.add_grant(str(staging), ["read"])
    finally:
        host.store.db.close()
