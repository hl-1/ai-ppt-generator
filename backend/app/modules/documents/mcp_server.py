"""Run the user-scoped document API as an MCP stdio server."""

import binascii
import os
from base64 import b64decode
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from mcp.server.fastmcp import FastMCP

MAX_UPLOAD = 20 * 1024**2


def build_server(api_url: str, access_token: str) -> FastMCP:
    url = urlsplit(api_url)
    if (
        url.scheme not in {"https", "http"}
        or not url.hostname
        or url.username
        or url.password
        or url.query
        or url.fragment
        or not access_token.strip()
        or (url.scheme == "http" and url.hostname not in {"localhost", "127.0.0.1", "::1"})
    ):
        raise ValueError("Set DOCUMENT_API_URL (HTTPS or loopback HTTP) and DOCUMENT_ACCESS_TOKEN.")
    api_url = api_url.rstrip("/")
    server = FastMCP(
        "Workspace Documents",
        instructions=(
            "Files and tasks are isolated to the configured workspace account. "
            "Submit a concrete file operation or an Agent task, then poll for results. "
            "Use the authenticated document API to download files and previews."
        ),
    )

    async def call(method, path, **kwargs):
        async with httpx.AsyncClient(
            base_url=f"{api_url}/",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=30,
            trust_env=False,
        ) as client:
            response = await client.request(method, path, **kwargs)
        if response.is_error:
            detail = ""
            try:
                value = response.json().get("detail", "")
                detail = value[:500] if isinstance(value, str) else ""
            except (ValueError, AttributeError):
                pass
            raise ValueError(f"Document API returned HTTP {response.status_code}. {detail}".strip())
        return response.json()

    @server.tool()
    async def document_operations() -> dict[str, Any]:
        """Get schemas for supported document operations and their arguments."""
        return await call("GET", "operations")

    @server.tool()
    async def document_upload(filename: str, content_base64: str) -> dict[str, Any]:
        """Upload a file as standard base64 and return its file ID. Maximum 20 MiB."""
        if len(content_base64) > 4 * ((MAX_UPLOAD + 2) // 3):
            raise ValueError("The file exceeds the upload limit.")
        try:
            data = b64decode(content_base64, validate=True)
        except (ValueError, binascii.Error) as error:
            raise ValueError("Expected standard base64 data.") from error
        if not 0 < len(data) <= MAX_UPLOAD:
            raise ValueError("The file is empty or exceeds the upload limit.")
        return await call("POST", "files", files={"file": (filename, data)})

    @server.tool()
    async def document_execute(
        request_key: UUID,
        operation: str,
        arguments: dict,
        file_ids: list[UUID] | None = None,
        template_id: UUID | None = None,
        template_version: int | None = None,
    ) -> dict[str, Any]:
        """Queue a specific tool with explicit arguments and authorized input file IDs."""
        return await call(
            "POST",
            "operations",
            json={
                "request_key": str(request_key),
                "operation": operation,
                "arguments": arguments,
                "file_ids": [str(key) for key in file_ids or []],
                "template_id": str(template_id) if template_id else None,
                "template_version": template_version,
            },
        )

    @server.tool()
    async def document_start(request: dict) -> dict[str, Any]:
        """Queue a natural language Agent task. Supply request_key, mode and instruction."""
        return await call("POST", "runs", json=request)

    @server.tool()
    async def document_status(run_id: UUID) -> dict[str, Any]:
        """Get a document run, including results, progress events and output file IDs."""
        return await call("GET", f"runs/{run_id}")

    @server.tool()
    async def document_cancel(run_id: UUID) -> dict[str, Any]:
        """Cancel a queued or running document run."""
        return await call("POST", f"runs/{run_id}/cancel")

    @server.tool()
    async def document_templates() -> list[dict[str, Any]]:
        """List latest versions of Word style templates available to this account."""
        return await call("GET", "templates")

    @server.tool()
    async def document_batch_start(request_key: UUID, items: list[dict]) -> dict[str, Any]:
        """Queue up to eight independent requests, with a distinct request_key for each item."""
        return await call("POST", "batches", json={"request_key": str(request_key), "items": items})

    @server.tool()
    async def document_batch_status(batch_id: UUID) -> dict[str, Any]:
        """Get the aggregate status and results of a batch of document runs."""
        return await call("GET", f"batches/{batch_id}")

    @server.tool()
    async def document_batch_cancel(batch_id: UUID) -> dict[str, Any]:
        """Cancel unfinished runs in a document batch."""
        return await call("POST", f"batches/{batch_id}/cancel")

    return server


def main():
    build_server(
        os.getenv("DOCUMENT_API_URL", "http://localhost:39173/api/v1/documents"),
        os.getenv("DOCUMENT_ACCESS_TOKEN", ""),
    ).run(transport="stdio")


if __name__ == "__main__":
    main()
