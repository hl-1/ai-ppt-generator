import sys
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.main import app
from app.modules.auth.models import User
from app.modules.documents.models import DocumentRun
from tests.test_document_workflow import signup


@pytest.mark.skipif(sys.platform != "darwin", reason="Uses the macOS opening integration")
async def test_native_open_uses_owned_file_receipt_and_fixed_application(tmp_path, monkeypatch):
    workspace = tmp_path / "authorized"
    workspace.mkdir()
    target = workspace / "保存的文件.md"
    target.write_text("# 本地文件")
    email = f"local-open-{uuid.uuid4().hex}@example.com"
    settings = get_settings()
    monkeypatch.setattr(settings, "app_env", "development")
    monkeypatch.setattr(settings, "local_files_root", str(workspace))
    monkeypatch.setattr(settings, "local_files_owner", email)
    monkeypatch.setattr(settings, "local_files_backup_root", str(tmp_path / "backup"))
    launches = []
    monkeypatch.setattr(
        "app.modules.documents.local_file_router.run",
        lambda arguments, **_: launches.append(arguments),
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        registered = await client.post(
            "/api/v1/auth/register", json={"email": email, "password": "test-password-123"}
        )
        assert registered.status_code == 201
        owner = {"Authorization": f"Bearer {registered.json()['access_token']}"}
        other = await signup(client)
        identifier = uuid.uuid4()
        async with async_session_factory() as session:
            user_id = await session.scalar(select(User.id).where(User.email == email))
            session.add(
                DocumentRun(
                    id=identifier,
                    user_id=user_id,
                    request_key=uuid.uuid4(),
                    status="completed",
                    request={"instruction": "保存"},
                    result={
                        "local_action": {
                            "operation": "save",
                            "state": "done",
                            "root": str(workspace),
                            "path": str(target),
                        }
                    },
                )
            )
            await session.commit()

        url = f"/api/v1/documents/local-files/runs/{identifier}/open"
        assert (await client.post(url, headers=other, json={"target": "finder"})).status_code == 404
        assert (
            await client.post(url, headers=owner, json={"target": "terminal"})
        ).status_code == 422
        assert (await client.post(url, headers=owner, json={"target": "finder"})).status_code == 204
        assert launches == [["/usr/bin/open", "-R", str(target)]]
        target.unlink()
        assert (
            await client.post(url, headers=owner, json={"target": "default"})
        ).status_code == 404
        assert len(launches) == 1
