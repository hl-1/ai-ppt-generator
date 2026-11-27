import asyncio
import socket
import sys
import uuid

import pytest
import uvicorn
from httpx import ASGITransport, AsyncClient

from app.infrastructure.redis.queue import close_arq_pool
from app.main import app
from app.modules.documents.tasks import execute_document_run


async def test_mcp_stdio_submits_and_reads_an_authenticated_document():
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    interface = socket.socket()
    with interface:
        interface.bind(("127.0.0.1", 0))
        port = interface.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="error"))
        task = asyncio.create_task(server.serve(sockets=[interface]))
        adapter = ASGITransport(app=app)
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    await asyncio.sleep(0.02)
            async with AsyncClient(transport=adapter, base_url="http://test") as api:
                account = await api.post(
                    "/api/v1/auth/register",
                    json={
                        "email": f"mcp-doc-{uuid.uuid4().hex}@example.com",
                        "password": "test-password-123",
                    },
                )
                assert account.status_code == 201
                params = StdioServerParameters(
                    command=sys.executable,
                    args=["-m", "app.modules.documents.mcp_server"],
                    env={
                        "DOCUMENT_API_URL": f"http://127.0.0.1:{port}/api/v1/documents",
                        "DOCUMENT_ACCESS_TOKEN": account.json()["access_token"],
                    },
                )
                async with (
                    stdio_client(params) as (incoming, outgoing),
                    ClientSession(incoming, outgoing) as session,
                ):
                    await session.initialize()
                    catalog = await session.list_tools()
                    assert "document_execute" in {tool.name for tool in catalog.tools}
                    upload = await session.call_tool(
                        "document_upload",
                        {
                            "filename": "note.txt",
                            "content_base64": "SGVsbG8=",
                        },
                    )
                    assert not upload.isError
                    key = upload.structuredContent["id"]
                    started = await session.call_tool(
                        "document_execute",
                        {
                            "request_key": str(uuid.uuid4()),
                            "operation": "read_document",
                            "arguments": {"file_id": key},
                            "file_ids": [key],
                        },
                    )
                    assert not started.isError
                    run = started.structuredContent["id"]
                    await execute_document_run({}, run)
                    result = await session.call_tool("document_status", {"run_id": run})
                    assert result.structuredContent["status"] == "completed"
                    assert result.structuredContent["result"]["data"]["lines"][0]["text"] == "Hello"
        finally:
            server.should_exit = True
            await task
            await close_arq_pool()
