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

"""Corpus metadata workspace endpoints: metadata enrichment and its
reviewer controls, evidence suggestions and patches, precedents and the
adjudication-suggestion cache, metadata exemplars, editorial memory, and
the metadata-schema library (list/import/create/preview/get/export/
update/delete, admin-only).

The schema library keeps its module-level ``metadata_schemas`` store here
— it is constructed once from the corpus repository root and every schema
endpoint shares the one instance.

Part of the corpus-router decomposition; the corpus façade composes this
router with the other per-workspace routers. Every URL here is unchanged
from the single-module router it came from — see
tests/test_corpus_route_table.py for the pin.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from ..corpus.corpus_builder import pdf_corpus_builds, pdf_corpus_repository
from ..corpus.corpus_review_state import _queue_counts
from ..http_auth import require_admin
from ..llm import TouchupFailure
from ..metadata.metadata_adjudication_cache import clear as clear_adjudication_cache
from ..metadata.metadata_adjudication_cache import (
    suggestions as adjudication_suggestions,
)
from ..metadata.metadata_schema import MetadataSchema, SchemaImportError
from ..metadata.metadata_schema_store import (
    SchemaInvalid,
    SchemaLocked,
    SchemaNotFound,
    SchemaStore,
)
from ..models import (
    MetadataSchemaPreview,
    PdfCorpusBulkMetadataPatch,
    PdfCorpusEvidencePatch,
    PdfCorpusEvidenceSuggestLlm,
    PdfCorpusMetadataCacheClear,
    PdfCorpusMetadataDecision,
    PdfCorpusMetadataDecisionBatch,
    PdfCorpusRecordPatch,
    PdfCorpusRecordRerun,
)
from ..system_store import system_store
from .corpus_common import (
    _resolve_pdf_corpus_provider,
    _resolved_build_operation_payload,
)

logger = logging.getLogger(__name__)

# The schema library is one store for the whole process, built from the
# corpus repository root; the schema endpoints below share it.
metadata_schemas = SchemaStore(pdf_corpus_repository.root)

# No tags here on purpose: the corpus façade's APIRouter carries
# tags=["corpus-builder"], and FastAPI applies those to every route as it
# includes this router. Adding tags here would duplicate them in OpenAPI.
router = APIRouter()


metadata_schemas = SchemaStore(pdf_corpus_repository.root)


def _schema_errors(exc: Exception) -> HTTPException:
    if isinstance(exc, SchemaNotFound):
        return HTTPException(status_code=404, detail="Metadata schema not found")
    return HTTPException(status_code=422, detail=str(exc))


@router.get("/api/pdf/metadata-schemas")
def list_metadata_schemas(request: Request):
    require_admin(request)
    return {"items": metadata_schemas.list()}


@router.post("/api/pdf/metadata-schemas/import")
def import_metadata_schema(request: Request, payload: dict[str, Any]):
    require_admin(request)
    try:
        return metadata_schemas.import_(payload).model_dump(mode="json")
    except (SchemaImportError, SchemaLocked, ValueError) as exc:
        raise _schema_errors(exc) from exc


@router.post("/api/pdf/metadata-schemas")
def create_metadata_schema(request: Request, body: MetadataSchema):
    require_admin(request)
    try:
        return metadata_schemas.save(body).model_dump(mode="json")
    except (SchemaLocked, ValueError) as exc:
        raise _schema_errors(exc) from exc


@router.post("/api/pdf/metadata-schemas/preview")
def preview_metadata_schema_group(request: Request, body: MetadataSchemaPreview):
    require_admin(request)
    try:
        payload = body.model_dump(exclude_none=True, by_alias=False)
        for key in ("schema_", "group", "text", "run"):
            payload.pop(key, None)
        if body.run and not str(payload.get("provider_profile_id") or "").strip():
            profiles = system_store.researcher_profiles(include_secrets=True)
            if profiles:
                payload["provider_profile_id"] = profiles[0].get("id")
        request_payload = _resolve_pdf_corpus_provider(payload) if body.run else {}
        return pdf_corpus_builds.preview_schema_group(body.schema_, body.group, body.text, request_payload, body.run)
    except (ValueError, TouchupFailure) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/pdf/metadata-schemas/{schema_id}")
def get_metadata_schema(request: Request, schema_id: str):
    require_admin(request)
    try:
        return metadata_schemas.get(schema_id).model_dump(mode="json")
    except (SchemaNotFound, SchemaInvalid) as exc:
        raise _schema_errors(exc) from exc


@router.get("/api/pdf/metadata-schemas/{schema_id}/export")
def export_metadata_schema(request: Request, schema_id: str):
    require_admin(request)
    try:
        return JSONResponse(metadata_schemas.export(schema_id), headers={"Content-Disposition": f'attachment; filename="{schema_id}.derridai-schema.json"'})
    except (SchemaNotFound, SchemaInvalid) as exc:
        raise _schema_errors(exc) from exc


@router.put("/api/pdf/metadata-schemas/{schema_id}")
def update_metadata_schema(request: Request, schema_id: str, body: MetadataSchema):
    require_admin(request)
    try:
        return metadata_schemas.save(body, schema_id).model_dump(mode="json")
    except (SchemaNotFound, SchemaLocked, ValueError) as exc:
        raise _schema_errors(exc) from exc


@router.delete("/api/pdf/metadata-schemas/{schema_id}")
def delete_metadata_schema(request: Request, schema_id: str):
    require_admin(request)
    try:
        metadata_schemas.delete(schema_id)
        return {"deleted": schema_id}
    except (SchemaNotFound, SchemaLocked) as exc:
        raise _schema_errors(exc) from exc


@router.post("/api/pdf/corpus-builds/{build_id}/settle-metadata")
def settle_pdf_corpus_metadata(build_id: str) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.settle_metadata_unresolved(build_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch("/api/pdf/corpus-builds/{build_id}/records/{record_id}/metadata")
def patch_pdf_corpus_record_metadata(
    build_id: str, record_id: str, body: PdfCorpusRecordPatch, include_state: bool = False
) -> dict[str, Any]:
    try:
        record = pdf_corpus_builds.patch_metadata(build_id, record_id, body.changes, body.expected_revision)
        if include_state:
            records = pdf_corpus_builds.repo.load_records(build_id)
            return {
                "record": record,
                "build": pdf_corpus_builds.repo.get_build(build_id),
                "queue_counts": _queue_counts(records),
            }
        return record
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/pdf/corpus-builds/{build_id}/records/{record_id}/metadata-decision")
def decide_pdf_corpus_record_metadata(build_id: str, record_id: str, body: PdfCorpusMetadataDecision) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.metadata_decision(build_id, record_id, body.field, body.value, body.expected_revision, body.confirm_no_supported_value, body.evidence_block_ids, body.evidence_source, body.evidence_note, body.external_evidence_block_ids)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/pdf/corpus-builds/{build_id}/records/{record_id}/metadata-decisions")
def decide_pdf_corpus_record_metadata_batch(
    build_id: str,
    record_id: str,
    body: PdfCorpusMetadataDecisionBatch,
) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.apply_metadata_decisions(
            build_id,
            record_id,
            body.changes,
            body.expected_revision,
            body.confirmed_absent_fields,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/pdf/corpus-builds/{build_id}/records/{record_id}/field-precedents")
def get_pdf_corpus_record_field_precedents(build_id: str, record_id: str) -> dict[str, Any]:
    """Every field's precedents kept from the last enrichment, re-verified for this reviewer."""
    try:
        return pdf_corpus_builds.record_precedents(build_id, record_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc


@router.get("/api/pdf/corpus-builds/{build_id}/records/{record_id}/precedents")
def get_pdf_corpus_record_precedents(
    build_id: str, record_id: str, field: str, refresh: bool = False
) -> dict[str, Any]:
    """Advisory reviewed precedents for one field, as metadata enrichment used them (``refresh`` searches again)."""
    try:
        return pdf_corpus_builds.metadata_precedents(build_id, record_id, field, refresh=refresh)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/pdf/corpus-builds/{build_id}/records/{record_id}/metadata-cache")
def get_pdf_corpus_metadata_cache(build_id: str, record_id: str, field: str) -> dict[str, Any]:
    try:
        record = pdf_corpus_repository.get_record(build_id, record_id)
        build = pdf_corpus_repository.get_build(build_id)
        cached = adjudication_suggestions(
            record_id=record_id,
            text=str(record.get("text") or ""),
            field=field,
            cardinality="list" if isinstance(record.get(field), list) else "single",
            schema_version=str(build.get("schema_version") or ""),
        )
        return {"suggestions": cached or {}}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/api/pdf/corpus-builds/{build_id}/records/{record_id}/metadata-cache")
def clear_pdf_corpus_metadata_cache(
    build_id: str,
    record_id: str,
    body: PdfCorpusMetadataCacheClear | None = None,
) -> dict[str, Any]:
    try:
        if not any(
            str(row.get("record_id") or "") == record_id
            for row in pdf_corpus_repository.load_records(build_id)
        ):
            raise KeyError(record_id)
        return {
            "cleared": clear_adjudication_cache(
                record_id=record_id,
                field=body.field if body else None,
            )
        }
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc


@router.delete("/api/pdf/metadata-cache")
def clear_all_pdf_corpus_metadata_cache() -> dict[str, Any]:
    return {"cleared": clear_adjudication_cache()}


@router.get("/api/pdf/corpus-builds/{build_id}/records/{record_id}/evidence-suggestions")
def suggest_pdf_corpus_record_evidence(
    request: Request, build_id: str, record_id: str, field: str = Query(min_length=1, max_length=120), limit: int = Query(5, ge=1, le=20)
) -> dict[str, Any]:
    require_admin(request)
    try:
        return pdf_corpus_builds.suggest_evidence_result(build_id, record_id, field, limit)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc


@router.post("/api/pdf/corpus-builds/{build_id}/records/{record_id}/evidence-suggestions/llm")
def suggest_pdf_corpus_record_evidence_llm(
    request: Request, build_id: str, record_id: str, body: PdfCorpusEvidenceSuggestLlm
) -> dict[str, Any]:
    require_admin(request)
    payload = body.model_dump(exclude={"field", "limit"}, exclude_none=True)
    try:
        items = pdf_corpus_builds.suggest_evidence_llm(
            build_id, record_id, body.field, _resolve_pdf_corpus_provider(payload), body.limit
        )
        return {"items": items}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch("/api/pdf/corpus-builds/{build_id}/records/{record_id}/evidence")
def patch_pdf_corpus_record_evidence(build_id: str, record_id: str, body: PdfCorpusEvidencePatch) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.patch_evidence(
            build_id, record_id, body.field, body.block_ids, body.confidence, body.reason, body.expected_revision,
            body.source_kind, body.external_block_ids,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch("/api/pdf/corpus-builds/{build_id}/records/metadata")
def bulk_patch_pdf_corpus_record_metadata(build_id: str, body: PdfCorpusBulkMetadataPatch) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.bulk_patch_metadata(
            build_id, body.changes, record_ids=body.record_ids, apply_to_all=body.apply_to_all,
            review_queue=body.review_queue, query=body.query,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/pdf/corpus-builds/{build_id}/metadata-exemplars/diagnosis")
def diagnose_pdf_corpus_metadata_exemplars(build_id: str) -> dict[str, Any]:
    """Why a build has (or lacks) metadata exemplars; counts only, no record content."""
    from ..metadata.metadata_exemplar_projection import (
        diagnose_build_metadata_exemplars,
    )

    try:
        return diagnose_build_metadata_exemplars(pdf_corpus_repository, build_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc


@router.post("/api/pdf/corpus-builds/{build_id}/metadata-exemplars/project")
def project_pdf_corpus_metadata_exemplars(build_id: str) -> dict[str, Any]:
    """Rebuild this build's exemplar projection now and report the real error, if any."""
    try:
        return pdf_corpus_builds._project_metadata_exemplars(build_id, force=True)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except Exception as exc:
        logger.exception("Metadata exemplar projection failed")
        raise HTTPException(status_code=503, detail=f"Metadata exemplar projection failed: {exc}") from exc


@router.post("/api/pdf/corpus-builds/{build_id}/metadata/retry")
def retry_pdf_corpus_metadata(build_id: str, body: PdfCorpusRecordRerun) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.retry_incomplete_metadata(
            build_id, _resolved_build_operation_payload(build_id, body, pdf_corpus_builds)
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/pdf/corpus-builds/{build_id}/editorial-memory")
def get_pdf_corpus_editorial_memory(build_id: str) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.editorial_memory(build_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc


@router.delete("/api/pdf/corpus-builds/{build_id}/editorial-memory")
def reset_pdf_corpus_editorial_memory(build_id: str) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.reset_editorial_memory(build_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc


@router.post("/api/pdf/corpus-builds/{build_id}/autonomous/run")
def run_pdf_corpus_autonomous(build_id: str, body: PdfCorpusRecordRerun):
    try:
        return pdf_corpus_builds.start_autonomous(build_id, _resolve_pdf_corpus_provider(body.model_dump(exclude_none=True)))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/pdf/corpus-builds/{build_id}/metadata/enrich")
def rerun_pdf_corpus_metadata_enrichment(build_id: str, body: PdfCorpusRecordRerun) -> dict[str, Any]:
    try:
        request = body.model_dump(exclude_none=True)
        request.update(_resolve_pdf_corpus_provider(request))
        return pdf_corpus_builds.rerun_metadata_enrichment(build_id, request)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/pdf/corpus-builds/{build_id}/records/{record_id}/rerun-metadata")
def rerun_pdf_corpus_record_metadata(build_id: str, record_id: str, body: PdfCorpusRecordRerun) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.rerun_metadata(build_id, record_id, _resolve_pdf_corpus_provider(body.model_dump(exclude_none=True)))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
