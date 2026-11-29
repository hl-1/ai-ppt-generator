"""Authenticated device proposals; desktop authority remains on the current computer."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.modules.desktop import service
from app.modules.documents.models import DocumentFile, DocumentRun
from app.modules.documents.schemas import RunInfo, RunRequest
from app.modules.projects.router import CurrentUser, QueueDep, SessionDep

router = APIRouter(prefix="/desktop", tags=["desktop"])
Device = Annotated[uuid.UUID, Header(alias="X-Desktop-Device")]


class ClaimRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)


class ReceiptRequest(ClaimRequest):
    operation_id: uuid.UUID
    claim_token: str = Field(min_length=32, max_length=128)
    state: Literal["committed", "failed", "cancelled", "needs_review"]


async def owned(session, user_id, run_id, *, lock=False):
    run = await session.get(DocumentRun, run_id, with_for_update=lock)
    if run is None or run.user_id != user_id:
        raise HTTPException(404, "找不到任务")
    return run


@router.post("/runs", response_model=RunInfo, status_code=202)
async def start(
    body: RunRequest,
    device: Device,
    session: SessionDep,
    current_user: CurrentUser,
    queue: QueueDep,
):
    from app.modules.documents.router import _check_pending, _dispatch, _prepare_run

    await session.refresh(current_user, with_for_update=True)
    run = await session.scalar(
        select(DocumentRun).where(
            DocumentRun.user_id == current_user.id, DocumentRun.request_key == body.request_key
        )
    )
    if run:
        if run.request.get("desktop_original") != body.model_dump(mode="json") or run.request.get(
            "desktop_device_id"
        ) != str(device):
            raise HTTPException(409, "请求标识已用于其他任务或设备")
    else:
        await _check_pending(session, current_user.id, 1)
        # Keep the remote output in its normal workspace. Device saving is a separate proposal.
        prepared = body.model_copy(
            update={"save_destination": "workspace", "destination_path": None}
        )
        run = await _prepare_run(session, current_user.id, prepared)
        run.request = {
            **run.request,
            "desktop_device_id": str(device),
            "desktop_original": body.model_dump(mode="json"),
            "desktop_delivery": body.save_destination in {"mac", "custom_path"},
        }
        session.add(run)
    await session.commit()
    await session.refresh(run)
    await _dispatch(queue, [run])
    return run


@router.get("/proposals")
async def pending(device: Device, session: SessionDep, current_user: CurrentUser):
    runs = await session.scalars(
        select(DocumentRun)
        .where(
            DocumentRun.user_id == current_user.id,
            DocumentRun.result["desktop_actions"].is_not(None),
        )
        .order_by(DocumentRun.created_at.desc())
        .limit(100)
    )
    return [
        {"run_id": str(run.id), **service.public(item)}
        for run in runs
        for item in run.result.get("desktop_actions", [])
        if item["device_id"] == str(device)
        and item["state"] in {"pending", "claimed"}
        and run.status not in {"cancelled", "failed"}
    ]


@router.post("/runs/{run_id}/proposals", status_code=201)
async def propose_save(
    run_id: uuid.UUID,
    file_id: uuid.UUID,
    device: Device,
    session: SessionDep,
    current_user: CurrentUser,
):
    run = await owned(session, current_user.id, run_id, lock=True)
    file = await session.get(DocumentFile, file_id)
    if (
        file is None
        or file.user_id != current_user.id
        or file.run_id != run.id
        or run.status not in {"completed", "partial"}
    ):
        raise HTTPException(409, "该任务没有可保存的已完成文件")
    existing = next(
        (
            row
            for row in run.result.get("desktop_actions", [])
            if row["file_id"] == str(file_id)
            and row["device_id"] == str(device)
            and row["state"] in {"pending", "claimed"}
        ),
        None,
    )
    if existing:
        return service.public(existing)
    item = service.proposal(device, "save", path=file.filename, file=file)
    run.result = {**run.result, "desktop_actions": [*run.result.get("desktop_actions", []), item]}
    await session.commit()
    return service.public(item)


@router.post("/runs/{run_id}/proposals/{proposal_id}/claim")
async def claim(
    run_id: uuid.UUID,
    proposal_id: uuid.UUID,
    body: ClaimRequest,
    device: Device,
    session: SessionDep,
    current_user: CurrentUser,
):
    run = await owned(session, current_user.id, run_id, lock=True)
    item = service.find(run, proposal_id)
    token = service.claim(run, item, device, body.revision)
    await session.commit()
    return {"claim_token": token, "proposal": service.public(item)}


@router.post("/runs/{run_id}/proposals/{proposal_id}/renew")
async def renew(
    run_id: uuid.UUID,
    proposal_id: uuid.UUID,
    body: ReceiptRequest,
    device: Device,
    session: SessionDep,
    current_user: CurrentUser,
):
    import hashlib
    import secrets
    from datetime import timedelta

    run = await owned(session, current_user.id, run_id, lock=True)
    item = service.find(run, proposal_id)
    if (
        run.status in {"cancelled", "failed"}
        or item["state"] != "claimed"
        or item["device_id"] != str(device)
        or body.revision != item["revision"]
        or not secrets.compare_digest(
            item.get("claim_hash", ""), hashlib.sha256(body.claim_token.encode()).hexdigest()
        )
    ):
        raise HTTPException(409, "提议已失效，请核对本机结果")
    item["lease_until"] = (service.now() + timedelta(minutes=5)).isoformat()
    service.replace(run, item)
    await session.commit()
    return service.public(item)


@router.post("/runs/{run_id}/proposals/{proposal_id}/receipt")
async def receipt(
    run_id: uuid.UUID,
    proposal_id: uuid.UUID,
    body: ReceiptRequest,
    device: Device,
    session: SessionDep,
    current_user: CurrentUser,
):
    run = await owned(session, current_user.id, run_id, lock=True)
    item = service.find(run, proposal_id)
    service.receipt(
        run, item, device, body.revision, body.claim_token, body.operation_id, body.state
    )
    await session.commit()
    return {"recorded": True, "run_status": run.status}
