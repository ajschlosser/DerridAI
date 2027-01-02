# This file is part of DerridAI, a cELF-compliant research workspace
# Copyright © 2026  Aaron John Schlosser, PhD
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""Corpus review workspace endpoints: the review queue and its rebuild,
record text edits, semantic-alias curation, research-claim cross-
references, second opinions, accept/disposition/review-decision
controls (single and bulk), review undo/redo, retired records, the
record context and preview reads, the deprecated viewed marker, and
the text-touchup pair.

Part of the corpus-router decomposition; the corpus façade composes this
router with the other per-workspace routers. Every URL here is unchanged
from the single-module router it came from — see
tests/test_corpus_route_table.py for the pin.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from ..claim_memory import validated_claims_citing
from ..corpus.corpus_builder import pdf_corpus_builds, pdf_corpus_repository
from ..models import (
    PdfCorpusBulkDisposition,
    PdfCorpusRecordAccept,
    PdfCorpusRecordDisposition,
    PdfCorpusRecordTextPatch,
    PdfCorpusReviewDecision,
    PdfCorpusSecondOpinion,
    PdfCorpusSemanticAliasImport,
    PdfCorpusSemanticAliasSet,
    PdfCorpusTextTouchupProposalStatus,
    PdfCorpusTextTouchupRequest,
)
from ..record_revision import declared_record_revision
from ..semantic_identity_store import AliasConflict
from ..system_store import system_store
from .corpus_common import _resolve_pdf_corpus_provider

# No tags here on purpose: the corpus façade's APIRouter carries
# tags=["corpus-builder"], and FastAPI applies those to every route as it
# includes this router. Adding tags here would duplicate them in OpenAPI.
router = APIRouter()


@router.get("/api/pdf/corpus-builds/{build_id}/records")
def list_pdf_corpus_records(
    build_id: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    needs_review: bool | None = None,
    disposition: str | None = Query(default=None, pattern="^(pending|accepted|rejected)$"),
    metadata_incomplete: bool | None = None,
    source_problem: bool | None = None,
    review_queue: str | None = Query(default=None, pattern="^(ready|issues|metadata|source|topology|accepted|rejected)$"),
    query: str = "",
    cursor: str | None = Query(default=None, max_length=512),
    direction: str = Query(default="forward", pattern="^(forward|backward)$"),
) -> dict[str, Any]:
    try:
        return pdf_corpus_repository.page_records(build_id, offset=offset, limit=limit, needs_review=needs_review, disposition=disposition, metadata_incomplete=metadata_incomplete, source_problem=source_problem, review_queue=review_queue, query=query, cursor=cursor, direction=direction)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except ValueError as exc:
        from ..corpus.corpus_queue_projection import QueueCursorError, StaleQueueCursor
        if isinstance(exc, QueueCursorError):
            raise HTTPException(
                status_code=409 if isinstance(exc, StaleQueueCursor) else 422,
                detail={"code": exc.code, "message": str(exc)},
            ) from exc
        raise


@router.post("/api/pdf/corpus-builds/{build_id}/review-queue/rebuild")
def rebuild_pdf_corpus_review_queue(build_id: str) -> dict[str, Any]:
    try:
        return pdf_corpus_repository.rebuild_review_queue(build_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc


@router.patch("/api/pdf/corpus-builds/{build_id}/records/{record_id}/text")
def patch_pdf_corpus_record_text(build_id: str, record_id: str, body: PdfCorpusRecordTextPatch) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.patch_record_text(build_id, record_id, body.text, body.expected_revision, body.resolve_source_issues)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/pdf/corpus-builds/{build_id}/semantic-aliases")
def get_pdf_corpus_semantic_aliases(build_id: str, include_retired: bool = False) -> dict[str, Any]:
    """Reviewed alias sets: which surfaces a reviewer has said name one identity."""
    try:
        return pdf_corpus_builds.semantic_aliases(build_id, include_retired=include_retired)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/api/pdf/corpus-builds/{build_id}/semantic-aliases")
def create_pdf_corpus_semantic_alias(build_id: str, body: PdfCorpusSemanticAliasSet) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.save_semantic_alias(
            build_id, kind=body.kind, canonical_label=body.canonical_label,
            aliases=body.aliases, reason=body.reason, replaces=body.replaces,
        )
    except AliasConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build or alias set not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/pdf/corpus-builds/{build_id}/semantic-aliases/sources")
def get_pdf_corpus_semantic_alias_sources(build_id: str) -> dict[str, Any]:
    """Other corpus builds with reviewed identities that can be imported into this one."""
    try:
        return {"items": pdf_corpus_builds.semantic_alias_sources(build_id)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc


@router.post("/api/pdf/corpus-builds/{build_id}/semantic-aliases/import")
def import_pdf_corpus_semantic_aliases(build_id: str, body: PdfCorpusSemanticAliasImport) -> dict[str, Any]:
    """Copy reviewed identities from another build; clashes are skipped and reported."""
    try:
        return pdf_corpus_builds.import_semantic_aliases(build_id, body.source_build_id, body.alias_set_ids)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build or alias set not found") from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/api/pdf/corpus-builds/{build_id}/semantic-aliases/{alias_set_id}")
def retire_pdf_corpus_semantic_alias(build_id: str, alias_set_id: str) -> dict[str, Any]:
    """Retire a reviewed alias set; it stays in the build's history."""
    try:
        return pdf_corpus_builds.retire_semantic_alias(build_id, alias_set_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build or alias set not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/pdf/corpus-builds/{build_id}/records/{record_id}/research-claims")
def get_pdf_corpus_record_research_claims(build_id: str, record_id: str) -> dict[str, Any]:
    """Reviewer-validated Research claims that cite this record (cross-reference only)."""
    try:
        record = pdf_corpus_repository.get_record(build_id, record_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    return {"items": validated_claims_citing(system_store, record)}


@router.get("/api/pdf/corpus-builds/{build_id}/second-opinions")
def list_pdf_corpus_second_opinions(build_id: str) -> dict[str, Any]:
    try:
        return {"items": pdf_corpus_builds.pending_second_opinions(build_id)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc


@router.post("/api/pdf/corpus-builds/{build_id}/records/{record_id}/second-opinion")
def submit_pdf_corpus_second_opinion(build_id: str, record_id: str, body: PdfCorpusSecondOpinion) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.submit_second_opinion(build_id, record_id, body.field, body.value)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/pdf/corpus-builds/{build_id}/records/{record_id}/accept")
def accept_pdf_corpus_record(build_id: str, record_id: str, body: PdfCorpusRecordAccept) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.accept_record(build_id, record_id, body.accepted, body.expected_revision)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    except ValueError as exc:
        # A stale expected_revision (or any refused disposition) is a 422,
        # matching the sibling disposition endpoint; letting it escape turned
        # a staleness guard into a 500.
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/pdf/corpus-builds/{build_id}/records/{record_id}/disposition")
def set_pdf_corpus_record_disposition(build_id: str, record_id: str, body: PdfCorpusRecordDisposition) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.set_disposition(build_id, record_id, body.disposition, body.reason, body.expected_revision)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/pdf/corpus-builds/{build_id}/records/{record_id}/review-decision")
def decide_pdf_corpus_record(build_id: str, record_id: str, body: PdfCorpusReviewDecision) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.review_decision(build_id, record_id, body.disposition, body.reason, body.expected_revision, body.review_queue)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/pdf/corpus-builds/{build_id}/records/{record_id}/review-status")
def get_pdf_corpus_record_review_status(build_id: str, record_id: str) -> dict[str, Any]:
    """Small authoritative read used to resolve ambiguous background-save outcomes."""
    try:
        record = pdf_corpus_repository.get_record(build_id, record_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    disposition = str(
        record.get("review_disposition")
        or (
            "accepted"
            if record.get("accepted")
            else "rejected"
            if record.get("rejected")
            else "pending"
        )
    )
    return {
        "record_id": str(record.get("record_id") or record_id),
        "record_revision": declared_record_revision(record, operation="the review projection"),
        "review_disposition": disposition,
        "accepted": disposition == "accepted",
        "rejected": disposition == "rejected",
        "needs_review": bool(record.get("needs_review")),
    }


@router.post("/api/pdf/corpus-builds/{build_id}/records/disposition")
def bulk_pdf_corpus_record_disposition(build_id: str, body: PdfCorpusBulkDisposition) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.bulk_disposition(build_id, body.disposition, body.reason, body.needs_review, body.query, body.filter_disposition, body.review_queue, body.record_ids)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/pdf/corpus-builds/{build_id}/review/undo")
def undo_pdf_corpus_review_edit(build_id: str) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.undo_last_review_edit(build_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="No review edit is available to undo") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/pdf/corpus-builds/{build_id}/review/redo")
def redo_pdf_corpus_review_edit(build_id: str) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.redo_last_review_edit(build_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="No review edit is available to redo") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/pdf/corpus-builds/{build_id}/retired-records")
def list_retired_pdf_corpus_records(build_id: str) -> dict[str, Any]:
    try:
        return {"items": pdf_corpus_builds.retired_records(build_id)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc


@router.get("/api/pdf/corpus-builds/{build_id}/records/{record_id}/context")
def get_pdf_corpus_record_context(build_id: str, record_id: str, before: int = Query(default=6, ge=0, le=30), after: int = Query(default=6, ge=0, le=30)) -> dict[str, Any]:
    """The text of neighbouring records, in document order, for reading a record in context."""
    try:
        return pdf_corpus_repository.record_context(build_id, record_id, before=before, after=after)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc


@router.get("/api/pdf/corpus-builds/{build_id}/records/{record_id}/preview")
def preview_pdf_corpus_record(build_id: str, record_id: str) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.preview_record(build_id, record_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc


@router.post("/api/pdf/corpus-builds/{build_id}/records/{record_id}/viewed", deprecated=True)
def mark_pdf_corpus_record_viewed(build_id: str, record_id: str) -> dict[str, Any]:
    """Compatibility read of historical activity; does not count opens or mutate Records."""
    try:
        return pdf_corpus_builds.record_view(build_id, record_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc


@router.post("/api/pdf/corpus-builds/{build_id}/records/{record_id}/text-touchup")
def touchup_pdf_corpus_record_text(build_id: str, record_id: str, body: PdfCorpusTextTouchupRequest) -> dict[str, Any]:
    try:
        payload = _resolve_pdf_corpus_provider(body.model_dump(exclude_none=True))
        instructions = str(payload.pop("instructions", "") or "")
        text_override = payload.pop("text", None)
        result = pdf_corpus_builds.touchup_record_text(build_id, record_id, payload, instructions, text_override)
        pdf_corpus_builds.save_text_touchup_proposal(build_id, record_id, result)
        return result
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch("/api/pdf/corpus-builds/{build_id}/records/{record_id}/text-touchup-proposal")
def set_pdf_corpus_text_touchup_proposal_status(build_id: str, record_id: str, body: PdfCorpusTextTouchupProposalStatus) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.set_text_touchup_proposal_status(
            build_id, record_id, body.status
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
