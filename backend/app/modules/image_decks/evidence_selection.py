"""Model-selected immutable excerpts, resolved to original text by the server."""

from pydantic import BaseModel, Field

from app.engine.content.outline import EvidenceItem
from app.infrastructure.llm.errors import EvidenceValidationError
from app.modules.agents.contracts import fingerprint
from app.modules.image_decks.content_center import PreparedContentBatch, PreparedPage

CONTRACT = "evidence-selection-v1"


class EvidencePointer(BaseModel):
    source_ref: str = Field(min_length=1, max_length=32)
    excerpt_id: str = Field(min_length=1, max_length=64)


class SelectedPage(PreparedPage):
    evidence: list[EvidencePointer] = Field(default_factory=list, max_length=30)


class SelectedContentBatch(BaseModel):
    pages: list[SelectedPage] = Field(min_length=1, max_length=3)


class EvidenceCorrection(EvidencePointer):
    page_id: str
    evidence_index: int = Field(ge=0, lt=30)


class EvidenceCorrections(BaseModel):
    corrections: list[EvidenceCorrection] = Field(min_length=1, max_length=90)


def excerpt_sources(sources):
    """Cover every source character; overlap retains statements crossing a window."""
    result = []
    for source in sources:
        text = source.get("text", "")
        excerpts = []
        for start in range(0, len(text), 400):
            quote = text[start : start + 480]
            if quote.strip():
                excerpts.append(
                    {
                        "excerpt_id": fingerprint([CONTRACT, source["ref"], start, quote])[:24],
                        "quote": quote,
                    }
                )
        result.append(
            {
                "ref": source["ref"],
                "heading": source.get("heading", ""),
                "locator": source.get("locator", ""),
                "excerpts": excerpts,
            }
        )
    return result


def resolve(batch, sources):
    catalog = {
        (source["ref"], excerpt["excerpt_id"]): excerpt["quote"]
        for source in excerpt_sources(sources)
        for excerpt in source["excerpts"]
    }
    issues, pages = [], []
    for page in batch.pages:
        evidence = []
        for index, pointer in enumerate(page.evidence):
            quote = catalog.get((pointer.source_ref, pointer.excerpt_id))
            if quote is None:
                issues.append(
                    {
                        "page_id": page.page_id,
                        "evidence_index": index,
                        "source_ref": pointer.source_ref,
                        "excerpt_id": pointer.excerpt_id,
                        "reason": "unknown_excerpt",
                    }
                )
            else:
                evidence.append(EvidenceItem(source_ref=pointer.source_ref, quote=quote))
        pages.append({**page.model_dump(exclude={"evidence"}), "evidence": evidence})
    if issues:
        raise EvidenceValidationError(issues)
    return PreparedContentBatch(pages=pages)


def correct(batch, corrections, issues):
    expected = {(i["page_id"], i["evidence_index"]) for i in issues}
    positions = [(c.page_id, c.evidence_index) for c in corrections.corrections]
    if len(positions) != len(expected) or set(positions) != expected:
        raise EvidenceValidationError(issues)
    updated = batch.model_copy(deep=True)
    pages = {p.page_id: p for p in updated.pages}
    for correction in corrections.corrections:
        pages[correction.page_id].evidence[correction.evidence_index] = EvidencePointer(
            source_ref=correction.source_ref, excerpt_id=correction.excerpt_id
        )
    return updated
