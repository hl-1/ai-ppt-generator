"""Device proposal contracts; uses the existing isolated database test launcher."""

import asyncio
import uuid

import pytest
from app.api.deps import get_queue
from app.infrastructure.database.session import async_session_factory
from app.main import app
from app.modules.documents.models import DocumentRun
from app.modules.documents.tasks import execute_document_run
from httpx import ASGITransport, AsyncClient

BASE = "/api/v1/desktop"


class Queue:
    async def enqueue_job(self, *args, **kwargs):
        return None


@pytest.fixture
async def client():
    app.dependency_overrides[get_queue] = lambda: Queue()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as value:
        yield value
    app.dependency_overrides.pop(get_queue, None)


async def owner(client):
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": f"desktop-{uuid.uuid4().hex}@example.com", "password": "test-password-123"},
    )
    assert response.status_code == 201
    return {
        "Authorization": f"Bearer {response.json()['access_token']}",
        "X-Desktop-Device": str(uuid.uuid4()),
    }


async def start(client, headers):
    body = {
        "request_key": str(uuid.uuid4()),
        "mode": "auto",
        "plugin": "local-files",
        "instruction": "删除 report.txt",
        "file_ids": [],
    }
    response = await client.post(BASE + "/runs", headers=headers, json=body)
    assert response.status_code == 202, response.text
    await execute_document_run({}, response.json()["id"])
    return response.json()["id"], body


async def pending(client, headers):
    response = await client.get(BASE + "/proposals", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def test_local_request_only_plans_and_binds_device(client, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Remote worker must never access a local grant")

    monkeypatch.setattr("app.modules.documents.local_agent.require_root", forbidden)
    headers = await owner(client)
    identifier, body = await start(client, headers)
    rows = await pending(client, headers)
    assert len(rows) == 1 and rows[0]["operation"] == "delete"
    assert rows[0]["device_id"] == headers["X-Desktop-Device"]
    assert rows[0]["suggested_path"] == "report.txt"
    assert (await client.post(BASE + "/runs", headers=headers, json=body)).json()[
        "id"
    ] == identifier
    other_device = {**headers, "X-Desktop-Device": str(uuid.uuid4())}
    assert await pending(client, other_device) == []
    assert (await client.post(BASE + "/runs", headers=other_device, json=body)).status_code == 409


async def test_claim_ownership_revision_and_one_claim(client):
    headers, other = await owner(client), await owner(client)
    identifier, _ = await start(client, headers)
    proposal = (await pending(client, headers))[0]
    route = f"{BASE}/runs/{identifier}/proposals/{proposal['proposal_id']}/claim"
    assert (await client.post(route, headers=other, json={"revision": 1})).status_code == 404
    assert (await client.post(route, headers=headers, json={"revision": 2})).status_code == 409
    responses = await asyncio.gather(
        *[client.post(route, headers=headers, json={"revision": 1}) for _ in range(2)]
    )
    assert sorted(row.status_code for row in responses) == [200, 409]
    result = next(row.json() for row in responses if row.status_code == 200)
    assert "claim_hash" not in result["proposal"]
    assert len(result["claim_token"]) >= 32


async def test_receipt_is_idempotent_and_cannot_resume_cancelled_run(client):
    headers = await owner(client)
    identifier, _ = await start(client, headers)
    proposal = (await pending(client, headers))[0]
    route = f"{BASE}/runs/{identifier}/proposals/{proposal['proposal_id']}"
    claim = await client.post(route + "/claim", headers=headers, json={"revision": 1})
    body = {
        "revision": 1,
        "operation_id": str(uuid.uuid4()),
        "claim_token": claim.json()["claim_token"],
        "state": "committed",
    }
    assert (
        await client.post(
            route + "/receipt", headers=headers, json={**body, "claim_token": "bad-token" * 5}
        )
    ).status_code == 403
    response = await client.post(route + "/receipt", headers=headers, json=body)
    assert response.status_code == 200 and response.json()["run_status"] == "completed"
    assert (await client.post(route + "/receipt", headers=headers, json=body)).status_code == 200
    assert (
        await client.post(
            route + "/receipt", headers=headers, json={**body, "operation_id": str(uuid.uuid4())}
        )
    ).status_code == 409
    another, _ = await start(client, headers)
    proposal2 = (await pending(client, headers))[0]
    route2 = f"{BASE}/runs/{another}/proposals/{proposal2['proposal_id']}"
    claim2 = await client.post(route2 + "/claim", headers=headers, json={"revision": 1})
    async with async_session_factory() as session:
        run = await session.get(DocumentRun, uuid.UUID(another), with_for_update=True)
        run.status = "cancelled"
        await session.commit()
    response = await client.post(
        route2 + "/receipt",
        headers=headers,
        json={**body, "claim_token": claim2.json()["claim_token"]},
    )
    assert response.status_code == 200 and response.json()["run_status"] == "cancelled"


async def test_expired_claim_never_reassigns_and_renews_only_with_secret(client):
    headers = await owner(client)
    identifier, _ = await start(client, headers)
    proposal = (await pending(client, headers))[0]
    route = f"{BASE}/runs/{identifier}/proposals/{proposal['proposal_id']}"
    claim = await client.post(route + "/claim", headers=headers, json={"revision": 1})
    async with async_session_factory() as session:
        run = await session.get(DocumentRun, uuid.UUID(identifier), with_for_update=True)
        run.result = {
            **run.result,
            "desktop_actions": [
                {**run.result["desktop_actions"][0], "lease_until": "2000-01-01T00:00:00+00:00"}
            ],
        }
        await session.commit()
    assert (
        await client.post(route + "/claim", headers=headers, json={"revision": 1})
    ).status_code == 409
    body = {
        "revision": 1,
        "operation_id": str(uuid.uuid4()),
        "claim_token": claim.json()["claim_token"],
        "state": "needs_review",
    }
    assert (await client.post(route + "/renew", headers=headers, json=body)).status_code == 200
    assert (
        await client.post(route + "/renew", headers=headers, json={**body, "claim_token": "x" * 40})
    ).status_code == 409


async def test_save_proposals_pin_file_and_preserve_other_device_visibility(client):
    from app.modules.documents.models import DocumentFile

    headers, other = await owner(client), await owner(client)
    identity = (await client.get("/api/v1/auth/me", headers=headers)).json()["id"]
    async with async_session_factory() as session:
        run = DocumentRun(
            user_id=uuid.UUID(identity),
            request_key=uuid.uuid4(),
            status="completed",
            request={},
            result={},
            events=[],
            pending_keys=[],
        )
        session.add(run)
        await session.flush()
        artifact = DocumentFile(
            user_id=run.user_id,
            run_id=run.id,
            root_id=uuid.uuid4(),
            version=3,
            filename="result.txt",
            format="txt",
            size=4,
        )
        session.add(artifact)
        await session.flush()
        run_id, file_id = run.id, artifact.id
        await session.commit()
    route = f"{BASE}/runs/{run_id}/proposals?file_id={file_id}"
    assert (await client.post(route, headers=other)).status_code == 404
    saved = await client.post(route, headers=headers)
    assert saved.status_code == 201
    assert saved.json()["file_version"] == 3
    assert (await client.post(route, headers=headers)).json()["proposal_id"] == saved.json()[
        "proposal_id"
    ]
    another_device = {**headers, "X-Desktop-Device": str(uuid.uuid4())}
    second = await client.post(route, headers=another_device)
    assert second.status_code == 201
    assert len(await pending(client, headers)) == 1
    assert len(await pending(client, another_device)) == 1
    assert (await pending(client, headers))[0]["proposal_id"] != second.json()["proposal_id"]
