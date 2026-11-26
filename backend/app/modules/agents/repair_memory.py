"""Project-local repair strategies learned only from independent approvals."""

from app.modules.agents.contracts import fingerprint
from app.modules.image_decks import content_center as center

FIELDS = ("visible_text", "speaker_notes", "composition", "evidence", "gaps")


def key(root, issues):
    return fingerprint(
        {
            "version": 1,
            "contract": center.contract(root.input["content_context"]),
            "skill": root.skill,
            "policy": root.input.get("execution_policy"),
            "rules": sorted(
                {i.get("rule_code", "semantic") for i in issues if i["severity"] == "error"}
            ),
        }
    )


async def lookup(root, issues):
    return await center.read(root.project_id, "repair_strategy", key(root, issues))


async def learn(session, run, root, report):
    import uuid

    from sqlalchemy.dialects.postgresql import insert

    from app.modules.agents.fixed_image import page_passed
    from app.modules.agents.models import AgentRun
    from app.modules.image_decks.content_models import ContentCheckpoint

    for sid, candidate in report.get("pages", {}).items():
        history = root.state.get("candidate_history", {}).get(sid, [])
        if not history or not page_passed(report, sid):
            continue
        previous = await session.get(AgentRun, uuid.UUID(history[-1]["review"]))
        issues = [i for i in previous.result["issues"] if i["page_id"] == sid]
        old = previous.result["pages"][sid]
        changed = [field for field in FIELDS if old.get(field) != candidate.get(field)]
        if changed:
            payload = {
                "changed_fields": changed,
                "verified_review_run": str(run.id),
                "result_hash": fingerprint(candidate),
            }
            await session.execute(
                insert(ContentCheckpoint)
                .values(
                    id=uuid.uuid4(),
                    project_id=root.project_id,
                    kind="repair_strategy",
                    input_hash=key(root, issues),
                    content_hash=fingerprint(payload),
                    payload=payload,
                )
                .on_conflict_do_nothing(constraint="uq_image_content_checkpoint")
            )
