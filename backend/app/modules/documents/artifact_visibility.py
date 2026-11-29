import uuid
from collections import defaultdict
from pathlib import PurePosixPath

from sqlalchemy import select

from app.modules.documents.models import DocumentFile, DocumentRun


def _file_ids(items):
    return {uuid.UUID(item["file_id"]) for item in items or [] if item.get("file_id")}


def _local_binding(action, files):
    if action.get("state") != "done" or action.get("rollback") or action.get("directory"):
        return set()
    if action.get("operation") == "read":
        return _file_ids(files)
    if action.get("operation") == "save" and action.get("file_id"):
        return {uuid.UUID(action["file_id"])}
    return set()


async def removed_artifacts(session, user_id, conversation, turns):
    local_action = DocumentRun.result["local_action"]
    actions = (
        await session.execute(
            select(local_action, DocumentRun.result["files"])
            .where(
                DocumentRun.user_id == user_id,
                conversation,
                DocumentRun.status == "completed",
                local_action["state"].astext == "done",
                local_action["operation"].astext.in_(("read", "save", "delete")),
            )
            .order_by(DocumentRun.created_at, DocumentRun.id)
        )
    ).all()
    # Bind the actual local path to a saved or imported file. A delete request can
    # carry an unrelated attachment, so its request file IDs do not prove identity.
    present = defaultdict(set)
    removed = defaultdict(set)
    for action, files in actions:
        if action.get("rollback") or not action.get("path"):
            continue
        path = PurePosixPath(action["path"])
        if action["operation"] == "delete":
            targets = (
                [target for target in present if target == path or path in target.parents]
                if action.get("directory")
                else [path]
            )
            for target in targets:
                removed[target].update(present.pop(target, set()))
        elif binding := _local_binding(action, files):
            if action["operation"] == "save":
                present[path] = binding
            else:
                present[path].update(binding)

    removed_ids = {file_id for ids in removed.values() for file_id in ids}
    if not removed_ids:
        return {}

    candidates = {}
    local_paths = {}
    file_ids = removed_ids | {file_id for ids in present.values() for file_id in ids}
    for turn in turns:
        action = turn.result.get("local_action", {})
        files = turn.result.get("files")
        binding = _local_binding(action, files) if turn.status == "completed" else set()
        if binding and action.get("path"):
            local_paths[turn.id] = PurePosixPath(action["path"])
        ids = _file_ids(files) | _file_ids(turn.result.get("previews")) | binding
        ids.update(uuid.UUID(file_id) for file_id in turn.request.get("file_ids", []))
        candidates[turn.id] = ids
        file_ids.update(ids)

    roots = dict(
        (
            await session.execute(
                select(DocumentFile.id, DocumentFile.root_id).where(
                    DocumentFile.user_id == user_id, DocumentFile.id.in_(file_ids)
                )
            )
        ).all()
    )

    def roots_for(ids):
        return {roots[file_id] for file_id in ids if file_id in roots}

    # A surviving alias can still provide a workspace preview. Only links to the
    # removed path itself must stay unavailable in that case.
    removed_by_path = {
        path: roots_for(ids) - roots_for(present.get(path, ())) for path, ids in removed.items()
    }
    live_roots = roots_for(file_id for ids in present.values() for file_id in ids)
    removed_roots = roots_for(removed_ids) - live_roots
    return {
        run_id: sorted(
            file_id
            for file_id in ids
            if roots.get(file_id) in removed_roots
            or roots.get(file_id) in removed_by_path.get(local_paths.get(run_id), ())
        )
        for run_id, ids in candidates.items()
    }
