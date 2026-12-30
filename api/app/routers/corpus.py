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

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import (
    APIRouter,
    HTTPException,
    Query,
    Request,
)
from fastapi.responses import JSONResponse

from ..celf_queries import document_intelligence_reads as intelligence_reads
from ..celf_queries.access import AccessContext, NotFound
from ..claim_memory import validated_claims_citing
from ..concurrency import capacity_coordinator, provider_capacity_key, provider_limit
from ..config import settings
from ..corpus_builder import (
    SemanticProjectionUnavailable,
    pdf_corpus_builds,
    pdf_corpus_repository,
)
from ..corpus_review_state import _queue_counts
from ..http_auth import require_admin
from ..llm import TouchupFailure
from ..metadata_adjudication_cache import clear as clear_adjudication_cache
from ..metadata_adjudication_cache import suggestions as adjudication_suggestions
from ..metadata_schema import MetadataSchema, SchemaImportError
from ..metadata_schema_store import SchemaLocked, SchemaNotFound, SchemaStore
from ..models import (
    BuildWarningAcknowledgement,
    MetadataSchemaPreview,
    PdfCorpusBoundaryAdjudication,
    PdfCorpusBuildCreate,
    PdfCorpusBuildResume,
    PdfCorpusBulkDisposition,
    PdfCorpusBulkMetadataPatch,
    PdfCorpusEvidencePatch,
    PdfCorpusEvidenceSuggestLlm,
    PdfCorpusManifestPatch,
    PdfCorpusMetadataCacheClear,
    PdfCorpusMetadataDecision,
    PdfCorpusMetadataDecisionBatch,
    PdfCorpusProviderSwitch,
    PdfCorpusRecordAccept,
    PdfCorpusRecordDisposition,
    PdfCorpusRecordFromSelection,
    PdfCorpusRecordMerge,
    PdfCorpusRecordPatch,
    PdfCorpusRecordRerun,
    PdfCorpusRecordSplit,
    PdfCorpusRecordTextPatch,
    PdfCorpusReviewDecision,
    PdfCorpusSecondOpinion,
    PdfCorpusSemanticAliasImport,
    PdfCorpusSemanticAliasSet,
    PdfCorpusTextTouchupProposalStatus,
    PdfCorpusTextTouchupRequest,
    PdfSourceUnitPolicy,
)
from ..semantic_identity_store import AliasConflict
from ..system_store import system_store
from .corpus_common import (
    _resolve_pdf_corpus_provider,
    _resolved_build_operation_payload,
)
from .corpus_diagnostics import router as corpus_diagnostics_router
from .corpus_publication import router as corpus_publication_router
from .corpus_setup import router as corpus_setup_router

logger = logging.getLogger(__name__)
router = APIRouter(tags=["corpus-builder"])
router.include_router(corpus_setup_router)
router.include_router(corpus_publication_router)
router.include_router(corpus_diagnostics_router)


@router.post("/api/pdf/assets/{asset_id}/units/preview")
def preview_pdf_asset_units(asset_id: str, body: PdfSourceUnitPolicy) -> dict[str, Any]:
    """How a source-unit policy would divide this source (counts and samples; nothing is saved)."""
    try:
        return pdf_corpus_repository.preview_unit_policy(asset_id, body.model_dump(exclude_none=True))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Source asset not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/pdf/assets/{asset_id}/units")
def derive_pdf_asset_units(asset_id: str, body: PdfSourceUnitPolicy) -> dict[str, Any]:
    """Create a source asset whose evidence units follow the policy; the original is kept."""
    try:
        return pdf_corpus_repository.derive_asset_with_units(asset_id, body.model_dump(exclude_none=True))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Source asset not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/pdf/corpus-builds")
def create_pdf_corpus_build(body: PdfCorpusBuildCreate) -> dict[str, Any]:
    try:
        payload = _resolve_pdf_corpus_provider(body.model_dump(exclude_none=True))
        # With no server profile to adopt from, an omitted concurrency keeps the
        # historical single-slot default. Persisting the effective value means
        # every consumer and the UI read the build's real concurrency instead of
        # guessing.
        payload.setdefault("max_concurrent_requests", 1)
        return pdf_corpus_builds.create(payload)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="PDF asset not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/pdf/corpus-builds")
def list_pdf_corpus_builds(offset: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=200), asset_id: str | None = None) -> dict[str, Any]:
    return pdf_corpus_repository.list_builds(offset=offset, limit=limit, asset_id=asset_id)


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
    except SchemaNotFound as exc:
        raise _schema_errors(exc) from exc


@router.get("/api/pdf/metadata-schemas/{schema_id}/export")
def export_metadata_schema(request: Request, schema_id: str):
    require_admin(request)
    try:
        return JSONResponse(metadata_schemas.export(schema_id), headers={"Content-Disposition": f'attachment; filename="{schema_id}.derridai-schema.json"'})
    except SchemaNotFound as exc:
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


@router.get("/api/pdf/corpus-builds/{build_id}")
def get_pdf_corpus_build(build_id: str) -> dict[str, Any]:
    try:
        build = pdf_corpus_repository.get_build(build_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    # Not stored: these are live readings of what the build is waiting for right now.
    build["llm_activity"] = pdf_corpus_builds.llm_activity(build_id)
    request_payload = build.get("request") if isinstance(build.get("request"), dict) else {}
    provider = str(request_payload.get("provider") or build.get("provider") or "ollama")
    model = str(request_payload.get("model") or build.get("model") or "")
    capacity_key = provider_capacity_key(
        provider_profile_id=str(request_payload.get("provider_profile_id") or "") or None,
        provider=provider,
        base_url=str(request_payload.get("base_url") or "") or None,
        model=model or None,
    )
    capacity_limit = provider_limit(
        request_payload.get("max_concurrent_requests"), default=1, maximum=64
    )
    provider_snapshot = capacity_coordinator.snapshot(
        "provider_generation", capacity_key, limit=capacity_limit
    )
    build["provider_capacity"] = {
        "limit": provider_snapshot.limit,
        "active": provider_snapshot.active,
        "waiting": provider_snapshot.waiting,
    }
    if provider == "ollama":
        ollama_limit = capacity_coordinator.configured_limit(
            "ollama_runtime",
            "global",
            fallback=max(1, int(settings.rag_ollama_max_concurrent)),
        )
        ollama_snapshot = capacity_coordinator.snapshot(
            "ollama_runtime", "global", limit=ollama_limit
        )
        build["ollama_capacity"] = {
            "limit": ollama_snapshot.limit,
            "active": ollama_snapshot.active,
            "waiting": ollama_snapshot.waiting,
        }
    return build


@router.post("/api/pdf/corpus-builds/{build_id}/reconcile")
def reconcile_pdf_corpus_build(build_id: str) -> dict[str, Any]:
    """Recompute authoritative review aggregates and publication validation."""
    try:
        return pdf_corpus_builds.reconcile_review_state(build_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/pdf/corpus-builds/{build_id}/document-intelligence")
def get_pdf_corpus_document_intelligence(build_id: str, request: Request) -> dict[str, Any]:
    """Retained derived linguistic-analysis run for inspection and reproducibility."""
    access = AccessContext.for_user(require_admin(request))
    try:
        value = intelligence_reads.build_document_intelligence(
            access,
            build_id,
            builds_service=pdf_corpus_builds,
        )
    except NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if value is None:
        raise HTTPException(
            status_code=404,
            detail="Document intelligence has not run for this build.",
        )
    return value


@router.get("/api/pdf/corpus-builds/{build_id}/semantic-content-graph")
def get_pdf_corpus_semantic_content_graph(build_id: str) -> dict[str, Any]:
    """Current reviewer-safe semantic graph rebuilt from the latest Record revisions."""
    try:
        return pdf_corpus_builds.semantic_content_graph(build_id)
    except SemanticProjectionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc


@router.get("/api/pdf/corpus-builds/{build_id}/semantic-content-graph/view")
def get_pdf_corpus_semantic_content_graph_view(
    build_id: str,
    q: str = Query("", max_length=200),
    types: list[str] = Query(default_factory=list),
    relation_kind: str = Query("all", pattern="^(all|semantic|observational)$"),
    focus: str = Query("", max_length=200),
    node_limit: int = Query(80, ge=1, le=250),
    edge_limit: int = Query(400, ge=0, le=1200),
    min_mentions: int = Query(0, ge=0),
    index_offset: int = Query(0, ge=0),
    index_limit: int = Query(50, ge=1, le=200),
    index_sort: str = Query("mentions", pattern="^(mentions|label|degree|records)$"),
) -> dict[str, Any]:
    """Bounded, ranked view of the semantic graph (overview or one entity's neighbourhood).

    Large corpora can hold tens of thousands of entities; clients receive a capped
    slice, facet counts, and a paged index, with truncation reported explicitly.
    """
    try:
        return pdf_corpus_builds.semantic_content_graph_view(
            build_id,
            query=q,
            types=types,
            relation_kind=relation_kind,
            focus=focus,
            node_limit=node_limit,
            edge_limit=edge_limit,
            min_mentions=min_mentions,
            index_offset=index_offset,
            index_limit=index_limit,
            index_sort=index_sort,
        )
    except SemanticProjectionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc


@router.get("/api/pdf/corpus-builds/{build_id}/records/{record_id}/semantic-map")
def get_pdf_corpus_record_semantic_map(build_id: str, record_id: str) -> dict[str, Any]:
    """Reviewer-safe semantic map of one Record and the Records it shares nodes with."""
    try:
        return pdf_corpus_builds.record_semantic_map(build_id, record_id)
    except SemanticProjectionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build or record not found") from exc


@router.get("/api/records/{record_id}/semantic-map")
def get_record_semantic_map(record_id: str) -> dict[str, Any]:
    """Read or materialize the semantic map associated with a published Record.

    Missing historical provenance produces a valid empty map instead of a
    "map not available" failure. Records with provenance materialize and persist
    their current projection on first access.
    """
    build_id = system_store.get_record_build_id(record_id)
    if build_id:
        try:
            return pdf_corpus_builds.record_semantic_map(build_id, record_id)
        except SemanticProjectionUnavailable as exc:
            # Rebuild contention is retryable; it is not "no relationships derived".
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except KeyError:
            pass
    return {
        "version": 1,
        "kind": "record_semantic_map",
        "record_id": record_id,
        "record_revision": 0,
        "record_text_sha256": "",
        "layers": {
            "document_intelligence": {"status": "missing"},
            "terms": {"status": "missing"},
        },
        "mentions": [],
        "nodes": [],
        "edges": [],
        "linked_records": [],
        "summary": {
            "local_nodes": 0,
            "shown_local_nodes": 0,
            "neighbor_nodes": 0,
            "in_record_edges": 0,
            "outward_edges": 0,
            "linked_records": 0,
        },
        "epistemic_note": (
            "No semantic relationships have been derived for this Record yet. "
            "The map remains a valid empty derived projection."
        ),
    }


@router.get("/api/records/{record_id}/semantic-map-build")
def get_record_semantic_map_build(record_id: str) -> dict[str, Any]:
    """Resolve the build whose Document Intelligence covers a published Record.

    A published Record never carries `build_id` (it is stripped at publication);
    this looks up the provenance recorded when the build was published so the
    reviewer-safe semantic map endpoints above can still be reached by record_id.
    """
    return {"build_id": system_store.get_record_build_id(record_id)}


@router.get("/api/works/{work}/semantic-map-builds")
def get_work_semantic_map_builds(work: str) -> dict[str, Any]:
    """Resolve the build(s) whose Document Intelligence covers a Work's Records."""
    return {"build_ids": system_store.list_build_ids_for_work(work)}


@router.get("/api/works/{work}/semantic-map-records")
def get_work_semantic_map_records(work: str) -> dict[str, Any]:
    """Published Record IDs (with their builds) of a Work, so a Record's semantic map can be opened from the Work.

    IDs only: no text or metadata leaves here, so this is as safe for researchers as the build lookup above.
    """
    return {"records": system_store.list_records_for_work(work)}


@router.get("/api/works/{work}/semantic-map")
def get_work_semantic_map(work: str) -> dict[str, Any]:
    """Persisted visual Work map projected from the canonical semantic graph.

    The first request after an invalidation materializes System Data. Subsequent
    requests are indexed reads and do not rescan corpus Records or relationships.
    """
    rows = system_store.list_records_for_work(work, limit=500)
    records_by_build: dict[str, list[str]] = {}
    for row in rows:
        build_id = str(row.get("build_id") or "")
        record_id = str(row.get("record_id") or "")
        if build_id and record_id:
            records_by_build.setdefault(build_id, []).append(record_id)

    sources: list[dict[str, Any]] = []
    generations: dict[str, int] = {}
    for build_id, record_ids in records_by_build.items():
        payload: dict[str, Any] | None = None
        try:
            payload = pdf_corpus_builds.work_semantic_map(build_id, work)
        except SemanticProjectionUnavailable:
            # Rebuild contention: fall through to the per-Record derivation below.
            payload = None
        except KeyError:
            # Older records may have acquired their Work association at publication
            # even when the build-time Record lacked a work field. The Record
            # projections are still persisted; derive the same visual source
            # contract from their local canonical nodes.
            pass
        generations[build_id] = int(system_store.semantic_map_state(build_id).get("generation") or 0)
        if payload is not None:
            for source in payload.get("sources") or []:
                if isinstance(source, dict) and str(source.get("id") or "") in record_ids:
                    sources.append(source)
            continue

        for record_id in record_ids:
            try:
                record_map = pdf_corpus_builds.record_semantic_map(build_id, record_id)
            except SemanticProjectionUnavailable as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            except KeyError:
                continue
            local_nodes = [
                node
                for node in record_map.get("nodes") or []
                if isinstance(node, dict) and node.get("local")
            ]
            sources.append({
                "id": record_id,
                "work": work,
                "concepts": sorted({
                    str(node.get("label") or "")
                    for node in local_nodes
                    if node.get("type") == "concept" and node.get("label")
                }, key=str.casefold),
                "topics": sorted({
                    str(node.get("label") or "")
                    for node in local_nodes
                    if node.get("type") == "topic" and node.get("label")
                }, key=str.casefold),
                "persons": sorted({
                    str(node.get("label") or "")
                    for node in local_nodes
                    if node.get("type") in {"person", "character"} and node.get("label")
                }, key=str.casefold),
            })

    deduped: dict[str, dict[str, Any]] = {}
    for source in sources:
        record_id = str(source.get("id") or "")
        key = record_id or json.dumps(source, sort_keys=True, ensure_ascii=False)
        deduped.setdefault(key, source)
    return {
        "state": "ready" if deduped else "empty",
        "kind": "work_semantic_map_sources",
        "work": work,
        "sources": list(deduped.values()),
        "record_count": len(deduped),
        "build_generations": generations,
    }


@router.get("/api/pdf/corpus-builds/{build_id}/semantic-content-graph/nodes/{node_id}")
def get_pdf_corpus_semantic_graph_node(build_id: str, node_id: str) -> dict[str, Any]:
    """One semantic-graph node with its relations and Records, for graph walking."""
    try:
        return pdf_corpus_builds.semantic_graph_node(build_id, node_id)
    except SemanticProjectionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build or graph node not found") from exc


@router.post("/api/pdf/corpus-builds/{build_id}/document-intelligence/rerun")
def rerun_pdf_corpus_document_intelligence(build_id: str) -> dict[str, Any]:
    """Refresh derived document NLP after text/topology review changes."""
    try:
        return pdf_corpus_builds.rerun_document_intelligence(build_id)
    except SemanticProjectionUnavailable as exc:
        # The rerun ends with a graph read; sustained write contention there is
        # a retryable conflict, and the saved analysis stays inspectable.
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch("/api/pdf/corpus-builds/{build_id}/provider-profile")
def patch_pdf_corpus_provider_profile(build_id: str, body: PdfCorpusProviderSwitch) -> dict[str, Any]:
    try:
        resolved = _resolve_pdf_corpus_provider(body.model_dump(exclude_none=True))
        return pdf_corpus_builds.switch_provider_profile(build_id, resolved)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/pdf/corpus-builds/{build_id}/manifest/regenerate")
def regenerate_pdf_corpus_manifest(build_id: str, body: PdfCorpusRecordRerun):
    try:
        payload = _resolved_build_operation_payload(build_id, body, pdf_corpus_builds)
        return pdf_corpus_builds.regenerate_manifest(build_id, payload)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch("/api/pdf/corpus-builds/{build_id}/manifest")
def patch_pdf_corpus_manifest(build_id: str, body: PdfCorpusManifestPatch) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.patch_manifest(build_id, body.changes, body.expected_revision)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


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
        from ..corpus_queue_projection import QueueCursorError, StaleQueueCursor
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


@router.post("/api/pdf/corpus-builds/{build_id}/confirm-manifest")
def confirm_pdf_corpus_manifest(build_id: str, body: PdfCorpusRecordRerun) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.confirm_manifest(
            build_id, _resolved_build_operation_payload(build_id, body, pdf_corpus_builds)
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/pdf/corpus-builds/{build_id}/warnings/acknowledge")
def acknowledge_pdf_corpus_warnings(build_id: str, body: BuildWarningAcknowledgement, request: Request) -> dict[str, Any]:
    user = require_admin(request)
    try:
        build = pdf_corpus_builds.acknowledge_warnings(build_id, body.warnings, user.username)
        # Only what changed: the acknowledgements, not the whole build.
        return {"build_id": build["build_id"], "warning_acknowledgements": build.get("warning_acknowledgements") or {}}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/pdf/corpus-builds/{build_id}/cancel")
def cancel_pdf_corpus_build(build_id: str) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.cancel(build_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc


@router.post("/api/pdf/corpus-builds/{build_id}/pause")
def pause_pdf_corpus_build(build_id: str) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.pause(build_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.delete("/api/pdf/corpus-builds/{build_id}")
def delete_pdf_corpus_build(build_id: str) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.discard_build(build_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/pdf/corpus-builds/{build_id}/settle-metadata")
def settle_pdf_corpus_metadata(build_id: str) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.settle_metadata_unresolved(build_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/pdf/corpus-builds/{build_id}/resume")
def resume_pdf_corpus_build(build_id: str, body: PdfCorpusBuildResume) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.resume(
            build_id, body.model_dump(exclude_unset=True, exclude_none=True),
            resolve_provider=_resolve_pdf_corpus_provider,
        )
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


@router.patch("/api/pdf/corpus-builds/{build_id}/records/{record_id}/text")
def patch_pdf_corpus_record_text(build_id: str, record_id: str, body: PdfCorpusRecordTextPatch) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.patch_record_text(build_id, record_id, body.text, body.expected_revision, body.resolve_source_issues)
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


@router.get("/api/pdf/corpus-builds/{build_id}/records/{record_id}/research-claims")
def get_pdf_corpus_record_research_claims(build_id: str, record_id: str) -> dict[str, Any]:
    """Reviewer-validated Research claims that cite this record (cross-reference only)."""
    try:
        record = pdf_corpus_repository.get_record(build_id, record_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    return {"items": validated_claims_citing(system_store, record)}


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
        "record_revision": int(record.get("record_revision") or 1),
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


@router.post("/api/pdf/corpus-builds/{build_id}/records/{record_id}/merge")
def merge_pdf_corpus_record(build_id: str, record_id: str, body: PdfCorpusRecordMerge) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.merge(build_id, record_id, body.direction, body.expected_revision)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/pdf/corpus-builds/{build_id}/retired-records")
def list_retired_pdf_corpus_records(build_id: str) -> dict[str, Any]:
    try:
        return {"items": pdf_corpus_builds.retired_records(build_id)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc


@router.get("/api/pdf/corpus-builds/{build_id}/metadata-exemplars/diagnosis")
def diagnose_pdf_corpus_metadata_exemplars(build_id: str) -> dict[str, Any]:
    """Why a build has (or lacks) metadata exemplars; counts only, no record content."""
    from ..metadata_exemplar_projection import diagnose_build_metadata_exemplars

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


@router.get("/api/pdf/corpus-builds/{build_id}/records/{record_id}/context")
def get_pdf_corpus_record_context(build_id: str, record_id: str, before: int = Query(default=6, ge=0, le=30), after: int = Query(default=6, ge=0, le=30)) -> dict[str, Any]:
    """The text of neighbouring records, in document order, for reading a record in context."""
    try:
        return pdf_corpus_repository.record_context(build_id, record_id, before=before, after=after)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc


@router.post("/api/pdf/corpus-builds/{build_id}/records/{record_id}/from-selection")
def create_pdf_corpus_record_from_selection(build_id: str, record_id: str, body: PdfCorpusRecordFromSelection) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.create_from_selection(
            build_id, record_id, body.start, body.end, body.left, body.right, body.expected_revision,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/pdf/corpus-builds/{build_id}/records/{record_id}/boundary-adjudication")
def adjudicate_pdf_corpus_boundary(build_id: str, record_id: str, body: PdfCorpusBoundaryAdjudication) -> dict[str, Any]:
    try:
        payload = _resolve_pdf_corpus_provider(body.model_dump(exclude_none=True))
        direction = str(payload.pop("direction"))
        return pdf_corpus_builds.adjudicate_record_boundary(build_id, record_id, direction, payload)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/pdf/corpus-builds/{build_id}/records/{record_id}/split")
def split_pdf_corpus_record(build_id: str, record_id: str, body: PdfCorpusRecordSplit) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.split(build_id, record_id, body.after_block_id, body.expected_revision, body.offset)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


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
