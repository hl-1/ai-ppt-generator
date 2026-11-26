"""Version one role handoff contracts. No page-classification taxonomy."""

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, Field

from app.engine.content.slide_draft import FlexBlockContent


def fingerprint(value) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()
    ).hexdigest()


class ContentClaim(BaseModel):
    text: str
    source_refs: list[str] = Field(default_factory=list)


class PageContentDraft(BaseModel):
    blocks: list[FlexBlockContent] = Field(min_length=1, max_length=30)
    claims: list[ContentClaim] = Field(default_factory=list)
    speaker_notes: str = ""
    gaps: list[str] = Field(default_factory=list)


class ReviewIssue(BaseModel):
    issue_id: str
    severity: Literal["error", "warning"]
    owner: Literal["content", "design", "researcher"]
    page_id: str
    block_id: str | None = None
    message: str
    evidence: str = ""
    acceptance: str
    rule_code: str = Field(default="semantic", max_length=80)
    anchor_id: str = Field(default="page", max_length=160)


def stable_issues(issues):
    """Issue identity never depends on a model's ID or its changing explanation."""
    return [
        {
            **i,
            "issue_id": fingerprint(
                [
                    i["page_id"],
                    i.get("rule_code", "semantic"),
                    i.get("block_id") or i.get("anchor_id", "page"),
                ]
            )[:32],
        }
        for i in issues
    ]


class ReviewReport(BaseModel):
    issues: list[ReviewIssue] = Field(default_factory=list)


class EvidenceBundle(BaseModel):
    entries: list[dict] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
