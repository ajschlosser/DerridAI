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

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from ..celf_queries import vector_records as vector_queries
from ..celf_queries.access import AccessContext, AccessDenied, InvalidQuery, NotFound
from ..chroma_store import StoreAlreadyExistsError
from ..chroma_writes import (
    StaleRecordRevisionError,
    StoreRecordWriteError,
    store_managed_key_errors,
    store_record_write_errors,
)
from ..config import settings
from ..content_filter import enforce_researcher_text
from ..http_auth import request_user, require_admin
from ..models import (
    BulkUpsert,
    DeriveLanguageStoresRequest,
    EmbeddingPreflightRequest,
    RecordAuditEntry,
    RecordStatusRequest,
    RecordUpsert,
    SearchRequest,
    StoreCreate,
    StoredRecordPatch,
    StoreDriftRequest,
    StoreEmbeddingUpdate,
    StoreLanguageUpdate,
    StoreProtectionUpdate,
)
from ..pipelines.store import pipeline_store
from ..pipelines.store_search import (
    SEARCH_FEATURE,
    StoreSearchRequest,
    compile_store_search_pipeline,
    execute_store_search,
    resolve_store_search_pipeline,
)
from ..researcher_view import sanitize_records_payload
from ..services import store

router = APIRouter(tags=["stores"])

logger = logging.getLogger(__name__)

# Bounds for the error-response contract. A ValueError escaping a deeper
# layer can quote stored content, so the client-facing detail is bounded and
# the raw exception is logged server-side only (the shared job-failure
# contract's raw-text destination).
_CLIENT_DETAIL_LIMIT = 400
_RAW_LOG_DETAIL_LIMIT = 2000


class SyncSuppressionRequest(BaseModel):
    record_id: str = Field(min_length=1, max_length=500)
    fingerprint: str = Field(min_length=1, max_length=500)


def _stamped_audit_entries(
    entries: list[RecordAuditEntry],
    username: str,
    *,
    label: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Convert typed audit entries, enforcing actor integrity.

    Why: the server owns who performed an edit. A client-supplied
    ``initiated_by`` that disagrees with the authenticated administrator is a
    refusal, not a silent rewrite — the entry is dropped, the caller gets a
    precise error, and nothing is written. An entry without an actor is
    stamped with the administrator the server authenticated.
    """
    stamped: list[dict[str, Any]] = []
    errors: list[str] = []
    for position, entry in enumerate(entries):
        if entry.initiated_by is not None and entry.initiated_by != username:
            errors.append(
                f"{label}[{position}]: initiated_by cannot attribute an edit to "
                "another user; omit it so the server stamps the authenticated administrator."
            )
            continue
        stamped.append({**entry.model_dump(), "initiated_by": username})
    return stamped, errors


def _store_error_response(
    exc: Exception, *, not_found_detail: str = "Not found."
) -> HTTPException:
    """Translate a store or query failure into an HTTP response.

    Expected, client-facing failures keep a distinguishable status and a message
    that is safe to show: a missing store or record becomes 404, an invalid
    request becomes 400, a write conflict becomes 409, and a denied access
    becomes 403. Anything else is an internal failure — its traceback is logged
    and the client receives a generic 500, so internal exception strings never
    reach API clients.
    """
    if isinstance(exc, HTTPException):
        # Pass an already-formed response through unchanged (fresh instance so the
        # handler's `raise ... from exc` never builds a self-referential cause).
        return HTTPException(
            status_code=exc.status_code, detail=exc.detail, headers=exc.headers
        )
    if isinstance(exc, (StoreAlreadyExistsError, PermissionError)):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, AccessDenied):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, (NotFound, KeyError)):
        return HTTPException(status_code=404, detail=not_found_detail)
    if store._is_missing_collection_error(exc):
        return HTTPException(status_code=404, detail=not_found_detail)
    if isinstance(exc, StaleRecordRevisionError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, StoreRecordWriteError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, ValueError):
        # The store boundary's validation errors are client-safe by design,
        # but a ValueError escaping a deeper layer can quote stored content.
        # Bound what the client sees; the full exception stays in the server
        # log (the shared job-failure contract's raw-text destination).
        logger.warning(
            "Store request validation failed: %s", str(exc)[:_RAW_LOG_DETAIL_LIMIT]
        )
        return HTTPException(status_code=400, detail=str(exc)[:_CLIENT_DETAIL_LIMIT])
    logger.exception("Store request failed", exc_info=exc)
    return HTTPException(status_code=500, detail="Internal server error.")


@router.get("/api/stores")
def list_stores() -> dict[str, Any]:
    try:
        return {"stores": store.list_stores()}
    except Exception as exc:
        raise _store_error_response(exc) from exc


@router.get("/api/stores/{store_name}/sync-suppressions")
def get_sync_suppressions(store_name: str, request: Request) -> dict[str, Any]:
    require_admin(request)
    from ..system_store import system_store

    return {"store": store_name, "suppressions": system_store.vector_sync_suppressions(store_name)}


@router.post("/api/stores/{store_name}/sync-suppressions")
def set_sync_suppression(store_name: str, body: SyncSuppressionRequest, request: Request) -> dict[str, Any]:
    require_admin(request)
    from ..system_store import system_store

    suppressions = system_store.set_vector_sync_suppression(store_name, body.record_id, body.fingerprint)
    return {"store": store_name, "suppressions": suppressions}


@router.post("/api/stores")
def create_store(body: StoreCreate) -> dict[str, Any]:
    try:
        return store.create_store(
            body.name,
            body.metadata,
            description=body.description,
            embedding_provider=body.embedding_provider,
            embedding_model=body.embedding_model,
            embedding_dimension=body.embedding_dimension,
            distance_metric=body.distance_metric,
            retrieval_mode=body.retrieval_mode,
            text_field=body.text_field,
            filter_fields=body.filter_fields,
            language_codes=body.language_codes,
            collection_role=body.collection_role,
            protected=body.protected,
        )
    except StoreAlreadyExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise _store_error_response(exc, not_found_detail="Store not found.") from exc


@router.post("/api/stores/preflight/embedding")
def preflight_embedding(body: EmbeddingPreflightRequest) -> dict[str, Any]:
    try:
        return store.preflight_embedding(
            provider=body.embedding_provider,
            model=body.embedding_model,
            embedding_dimension=body.embedding_dimension,
            distance_metric=body.distance_metric,
        )
    except Exception as exc:
        raise _store_error_response(exc) from exc


@router.get("/api/stores/{store_name}")
def get_store(store_name: str) -> dict[str, Any]:
    try:
        return store.get_store(store_name)
    except Exception as exc:
        raise _store_error_response(exc, not_found_detail="Store not found.") from exc


@router.put("/api/stores/{store_name}/embedding")
def update_store_embedding(
    store_name: str,
    body: StoreEmbeddingUpdate,
) -> dict[str, Any]:
    try:
        return store.set_embedding(
            store_name,
            provider=body.embedding_provider,
            model=body.embedding_model,
        )
    except Exception as exc:
        raise _store_error_response(exc, not_found_detail="Store not found.") from exc


@router.put("/api/stores/{store_name}/languages")
def update_store_languages(
    store_name: str,
    body: StoreLanguageUpdate,
) -> dict[str, Any]:
    try:
        return store.set_language_tags(
            store_name,
            language_codes=body.language_codes,
            collection_role=body.collection_role,
        )
    except Exception as exc:
        raise _store_error_response(exc, not_found_detail="Store not found.") from exc


@router.put("/api/stores/{store_name}/protection")
def update_store_protection(store_name: str, body: StoreProtectionUpdate) -> dict[str, Any]:
    try:
        return store.set_protection(store_name, body.protected)
    except Exception as exc:
        raise _store_error_response(exc, not_found_detail="Store not found.") from exc


@router.post("/api/stores/{store_name}/derive-languages")
def derive_language_stores(
    store_name: str,
    body: DeriveLanguageStoresRequest,
) -> dict[str, Any]:
    try:
        return store.derive_language_stores(
            store_name,
            en_name=body.en_name,
            fr_name=body.fr_name,
            overwrite=body.overwrite,
        )
    except Exception as exc:
        raise _store_error_response(exc, not_found_detail="Store not found.") from exc


@router.delete("/api/stores/{store_name}")
def delete_store(store_name: str, force: bool = Query(default=False)) -> dict[str, Any]:
    try:
        store.delete_store(store_name, force=force)
        return {"deleted": store_name}
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise _store_error_response(exc, not_found_detail="Store not found.") from exc


@router.delete("/api/stores/{store_name}/works/{work:path}")
def delete_store_work(store_name: str, work: str) -> dict[str, Any]:
    try:
        return store.delete_work_with_language_sync(store_name, work)
    except Exception as exc:
        raise _store_error_response(exc, not_found_detail="Store not found.") from exc


@router.get("/api/response-cache/records")
def get_response_cache_records(
    request: Request,
    limit: int = Query(default=50, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    query: str | None = Query(default=None),
) -> dict[str, Any]:
    # Response Library access (owner ruling D25): administrators browse the
    # whole library; every other authenticated user sees only the responses
    # they saved. Records without a recorded owner stay admin-visible —
    # ownership is never guessed.
    user = request_user(request)
    owner = None if user.role == "admin" else user.username
    try:
        return store.get_response_cache_records(
            limit=limit,
            offset=offset,
            query=query,
            owner=owner,
        )
    except Exception as exc:
        raise _store_error_response(exc) from exc


@router.get("/api/stores/{store_name}/records")
def get_records(
    store_name: str,
    request: Request,
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    work: str | None = Query(default=None),
    sort_field: str | None = Query(default=None),
    sort_dir: str = Query(default="asc", pattern="^(asc|desc)$"),
    filters: str | None = Query(default=None),
    include_updates: bool = Query(default=False),
) -> dict[str, Any]:
    access = AccessContext.for_user(request_user(request))
    try:
        parsed_filters: dict[str, str] = {}
        if filters:
            candidate = json.loads(filters)
            if not isinstance(candidate, dict):
                raise ValueError("filters must encode a JSON object")
            parsed_filters = {str(key): str(value) for key, value in candidate.items()}
        if include_updates and access.is_admin:
            # Audit history is an administrator-only, history-specific read.
            return store.get_records(
                store_name, limit=limit, offset=offset, work=work, sort_field=sort_field,
                sort_dir=sort_dir, filters=parsed_filters, include_updates=True,
            )
        return vector_queries.records_page(
            access, store_name, limit=limit, offset=offset, work=work,
            sort_field=sort_field, sort_dir=sort_dir, filters=parsed_filters,
        )
    except (ValueError, InvalidQuery) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise _store_error_response(exc, not_found_detail="Store not found.") from exc


@router.get("/api/stores/{store_name}/works")
def list_store_works(store_name: str, request: Request) -> dict[str, Any]:
    access = AccessContext.for_user(request_user(request))
    try:
        stats = vector_queries.works(access, store_name)
        return {"works": [item["work"] for item in stats], "stats": stats}
    except Exception as exc:
        raise _store_error_response(exc, not_found_detail="Store not found.") from exc


@router.post("/api/stores/{store_name}/records/status")
def record_status(store_name: str, body: RecordStatusRequest) -> dict[str, Any]:
    try:
        return {"existing_ids": store.existing_ids(store_name, body.ids)}
    except Exception as exc:
        raise _store_error_response(exc, not_found_detail="Store not found.") from exc


@router.post("/api/stores/{store_name}/drift")
def store_drift(store_name: str, body: StoreDriftRequest) -> dict[str, Any]:
    try:
        return store.drift_report(
            store_name,
            [item.model_dump(mode="json") for item in body.items],
        )
    except Exception as exc:
        raise _store_error_response(exc, not_found_detail="Store not found.") from exc


@router.get("/api/stores/{store_name}/export")
def export_store(
    store_name: str,
    work: str | None = Query(default=None),
) -> dict[str, Any]:
    try:
        return {
            "store": store.get_store(store_name),
            "records": store.export_records(store_name, work=work),
            "work": work,
        }
    except Exception as exc:
        raise _store_error_response(exc, not_found_detail="Store not found.") from exc


@router.get("/api/stores/{store_name}/records/{chroma_id:path}")
def get_record(
    store_name: str,
    chroma_id: str,
    request: Request,
    include_updates: bool = Query(default=False),
) -> dict[str, Any]:
    access = AccessContext.for_user(request_user(request))
    try:
        # Researcher responses never expose raw audit history. Admin clients can
        # request it explicitly for a history-specific operation.
        record = vector_queries.record(access, store_name, chroma_id, include_updates=include_updates)
    except Exception as exc:
        raise _store_error_response(exc, not_found_detail="Record not found.") from exc
    if record is None:
        raise HTTPException(status_code=404, detail="Record not found.")
    return record


@router.post("/api/stores/{store_name}/records")
def create_record(store_name: str, body: RecordUpsert, request: Request) -> dict[str, Any]:
    try:
        require_admin(request)
        record = dict(body.record)
        # Audit history is server-managed: a full-record payload never carries it.
        record.pop("updates", None)
        errors = store_managed_key_errors(record.keys()) + store_record_write_errors(record)
        if errors:
            raise StoreRecordWriteError(errors)
        return store.upsert_with_language_sync(
            store_name,
            [record],
            document_field=body.document_field,
            id_field=body.id_field,
            embedding_field=body.embedding_field,
            id_prefix=body.id_prefix,
        )
    except Exception as exc:
        raise _store_error_response(exc, not_found_detail="Store not found.") from exc


@router.patch("/api/stores/{store_name}/records/{chroma_id:path}")
def patch_record(
    store_name: str,
    chroma_id: str,
    body: StoredRecordPatch,
    request: Request,
) -> dict[str, Any]:
    try:
        user = require_admin(request)
        entries, entry_errors = _stamped_audit_entries(
            body.audit_entries, user.username, label="audit_entries"
        )
        if entry_errors:
            raise StoreRecordWriteError(entry_errors)
        result = store.patch_existing(
            store_name,
            chroma_id,
            dict(body.changes),
            audit_entries=entries,
            document_field=body.document_field,
            embedding_field=body.embedding_field,
            expected_record_revision=body.expected_record_revision,
            # The edit identity belongs in the audit trail (internal store);
            # chroma_writes keeps the assertion actor type-only (D08).
            actor=user.username,
        )
        mirror = store.get_record(store_name, chroma_id, include_updates=False) or {}
        mirror["_chroma_id"] = chroma_id
        language_sync = store.sync_language_children(
            store_name,
            [mirror],
            id_field="_chroma_id",
        )
        return {**result, "language_sync": language_sync}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise _store_error_response(exc, not_found_detail="Store not found.") from exc


@router.delete("/api/stores/{store_name}/records/{chroma_id:path}")
def delete_record(store_name: str, chroma_id: str) -> dict[str, Any]:
    try:
        return store.delete_record_with_language_sync(store_name, chroma_id)
    except Exception as exc:
        raise _store_error_response(exc, not_found_detail="Record not found.") from exc


@router.post("/api/stores/{store_name}/records/bulk")
def bulk_upsert(store_name: str, body: BulkUpsert, request: Request) -> dict[str, Any]:
    try:
        user = require_admin(request)
        records: list[dict[str, Any]] = []
        audit_entries_by_id: dict[str, list[dict[str, Any]]] = {}
        replace_updates_by_id: dict[str, list[dict[str, Any]]] = {}
        errors: list[str] = []

        for position, item in enumerate(body.items):
            label = f"items[{position}]"
            record = dict(item.record)
            # Audit history is server-managed: a full-record payload never carries it.
            record.pop("updates", None)
            if item.chroma_id:
                record[body.id_field] = item.chroma_id
            raw_id = record.get(body.id_field)
            if raw_id is None or str(raw_id).strip() == "":
                errors.append(f"{label}: missing '{body.id_field}'.")
            errors.extend(
                f"{label}: {message}"
                for message in store_managed_key_errors(record.keys())
                + store_record_write_errors(record)
            )
            stamped, entry_errors = _stamped_audit_entries(
                item.audit_entries, user.username, label=f"{label}.audit_entries"
            )
            errors.extend(entry_errors)
            replacement_errors: list[str] = []
            stamped_replacement: list[dict[str, Any]] = []
            if item.replace_updates is not None:
                stamped_replacement, replacement_errors = _stamped_audit_entries(
                    item.replace_updates, user.username, label=f"{label}.replace_updates"
                )
                errors.extend(replacement_errors)
            records.append(record)
            if raw_id is not None and str(raw_id).strip():
                storage_id = str(raw_id)
                chroma_id = f"{body.id_prefix}::{storage_id}" if body.id_prefix else storage_id
                if item.audit_entries:
                    audit_entries_by_id[chroma_id] = stamped
                if item.replace_updates is not None:
                    replace_updates_by_id[chroma_id] = stamped_replacement
        if errors:
            # One invalid item refuses the whole batch: nothing is written,
            # mirrored, or indexed when any part of the batch fails validation.
            raise StoreRecordWriteError(errors)
        return store.upsert_with_language_sync(
            store_name,
            records,
            document_field=body.document_field,
            id_field=body.id_field,
            embedding_field=body.embedding_field,
            id_prefix=body.id_prefix,
            audit_entries_by_id=audit_entries_by_id,
            replace_updates_by_id=replace_updates_by_id,
        )
    except Exception as exc:
        raise _store_error_response(exc, not_found_detail="Store not found.") from exc


@router.post("/api/stores/{store_name}/search")
def search(store_name: str, body: SearchRequest, request: Request) -> dict[str, Any]:
    try:
        user = request_user(request)
        if user.role != "admin":
            enforce_researcher_text({"query": body.query, "where": body.where})
            if body.pipeline_id:
                raise HTTPException(
                    status_code=403,
                    detail="Only administrators may run a specific search pipeline version.",
                )
        pipeline, resolved_hash = resolve_store_search_pipeline(
            mode=body.mode, pipeline_id=body.pipeline_id, pipeline_version=body.pipeline_version
        )
        execution = execute_store_search(
            compile_store_search_pipeline(pipeline),
            store=store,
            request=StoreSearchRequest(
                store=store_name,
                query=body.query,
                n_results=body.n_results,
                where=body.where,
                fetch_k=body.fetch_k,
                lambda_mult=body.lambda_mult,
            ),
            resolved_hash=resolved_hash,
            owner=user.username,
            collection_identity=_search_collection_identity(store_name),
            parallel=settings.pipeline_parallel_branches,
        )
        identity = {
            "feature": SEARCH_FEATURE,
            "pipeline_id": pipeline.pipeline_id,
            "pipeline_version": pipeline.version,
            "pipeline_hash": resolved_hash,
            "trace_id": execution.trace.run_id,
        }
        try:
            pipeline_store.put_run(execution.trace)
        except Exception:  # noqa: BLE001 - telemetry must never block search results
            identity["trace_warning"] = "Pipeline trace persistence failed."
        result = {"results": execution.results, "pipeline": identity}
        if user.role != "admin":
            return sanitize_records_payload(result, max_chars=settings.researcher_text_max_chars)
        return result
    except HTTPException:
        raise
    except Exception as exc:
        raise _store_error_response(exc, not_found_detail="Store not found.") from exc


def _search_collection_identity(store_name: str) -> dict[str, Any]:
    """Embedding identity for the trace; unknown when the collection cannot be opened."""
    try:
        collection = store._collection(store_name)
        provider, model = store._embedding_spec(collection)
    except Exception:  # noqa: BLE001 - the retrieval stage reports the real failure
        return {}
    identity: dict[str, Any] = {"embedding_provider": provider, "embedding_model": model}
    try:
        identity["scope_size"] = int(collection.count())
    except Exception:  # noqa: BLE001 - scope size is optional telemetry; the trace simply omits it
        identity.pop("scope_size", None)
    return identity
