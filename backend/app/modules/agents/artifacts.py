"""Immutable artifacts bound to a specific producer and upstream versions."""

import uuid

from sqlalchemy import select

from app.modules.agents.contracts import fingerprint
from app.modules.agents.models import AgentArtifact, AgentDependency


async def inputs_for(session, run):
    rows = (
        (
            await session.execute(
                select(AgentArtifact)
                .join(AgentDependency, AgentDependency.artifact_id == AgentArtifact.id)
                .where(AgentDependency.downstream_id == run.id)
            )
        )
        .scalars()
        .all()
    )
    return [{"id": str(row.id), "kind": row.kind, **row.data} for row in rows]


async def publish(session, run, kind, payload, refs):
    artifact = AgentArtifact(
        id=uuid.uuid4(),
        run_id=run.id,
        artifact_key=f"result:v{run.attempt}",
        kind=kind,
        data={
            "schema_version": 1,
            "producer_run_id": str(run.id),
            "producer_attempt": run.attempt,
            "logical_key": run.task_key,
            "artifact_version": run.attempt,
            "input_hash": run.input_hash,
            "content_hash": fingerprint(payload),
            "artifact_refs": [r["id"] for r in refs],
            "payload": payload,
        },
    )
    session.add(artifact)
    await session.flush()
    return artifact
