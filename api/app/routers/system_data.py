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

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from ..auth import auth_store
from ..celf_queries import metadata_exemplars as exemplar_queries
from ..celf_queries.access import AccessContext
from ..database_backend import SQLiteBackend
from ..http_auth import require_admin
from ..services import store
from ..system_data import SystemDataService
from ..system_store import system_store

router = APIRouter(tags=["system-data"])

system_data = SystemDataService(
    {
        "system": SQLiteBackend("system", system_store.path),
        "auth": SQLiteBackend("auth", auth_store.path),
    }
)

# Top-level fields each keyed mutation accepts. Unknown fields are rejected
# instead of ignored so a typo cannot silently narrow what the caller thinks
# it is changing.
_UPDATE_FIELDS = frozenset({"key", "values"})
_DELETE_FIELDS = frozenset({"key"})


def _reject_unknown_fields(body: dict[str, Any], allowed: frozenset[str], *, operation: str) -> None:
    unknown = sorted(str(field) for field in body if field not in allowed)
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=(
                f"System Data {operation} accepts only "
                f"{', '.join(sorted(allowed))}; unknown field(s): {', '.join(unknown)}."
            ),
        )


def _supplied_object_field(
    body: dict[str, Any],
    name: str,
    *,
    operation: str,
) -> dict[str, Any]:
    """Return a present, non-null, non-empty object field from a mutation body.

    Supplied-field semantics: a missing field, an explicit null, and a value
    of the wrong shape are three different failures and each gets its own
    diagnostic. Null is never treated as omission.
    """
    if name not in body:
        raise HTTPException(
            status_code=422,
            detail=f"System Data {operation} requires a '{name}' object.",
        )
    value = body[name]
    if value is None:
        raise HTTPException(
            status_code=422,
            detail=(
                f"System Data {operation} cannot set '{name}' to null; "
                f"send the '{name}' object instead."
            ),
        )
    if not isinstance(value, dict):
        raise HTTPException(
            status_code=422,
            detail=f"System Data {operation} requires '{name}' to be an object.",
        )
    if not value:
        raise HTTPException(
            status_code=422,
            detail=f"System Data {operation} requires '{name}' to contain at least one entry.",
        )
    return value


@router.delete("/api/system/data/response-cache-records")
def clear_system_response_cache(request: Request) -> dict[str, Any]:
    """Clear saved responses through an administrator-only maintenance endpoint."""
    require_admin(request)
    try:
        total = store.response_cache_count()
        if total:
            store.delete_store("_response_cache", force=True)
        return {"deleted": total}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/api/system/data/response-cache-records/{record_id}")
def delete_system_response_cache_record(record_id: str, request: Request) -> dict[str, Any]:
    require_admin(request)
    try:
        store.delete_record("_response_cache", record_id)
        return {"deleted": record_id}
    except Exception as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/api/system/data")
def get_system_data(request: Request) -> dict[str, Any]:
    """List durable system databases through the backend-neutral contract."""
    require_admin(request)
    try:
        return {"databases": system_data.databases()}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/api/system/data/metadata-exemplars")
def get_system_metadata_exemplars(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    field: str = Query(default="", max_length=120),
    kind: str = Query(default="", max_length=40),
    language: str = Query(default="", max_length=40),
    scope_id: str = Query(default="", max_length=200),
    schema_id: str = Query(default="", max_length=200),
    record_id: str = Query(default="", max_length=300),
) -> dict[str, Any]:
    """Inspect progressive metadata exemplars as read-only System Data."""
    access = AccessContext.for_user(require_admin(request))
    try:
        return exemplar_queries.exemplar_page(
            access,
            exemplar_queries.ExemplarFilter(
                field=field, kind=kind, language=language, scope_id=scope_id, schema_id=schema_id, record_id=record_id,
            ),
            offset=offset,
            limit=limit,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/api/system/data/{database}/{table}")
def get_system_data_table(
    database: str,
    table: str,
    request: Request,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    require_admin(request)
    try:
        return system_data.rows(database, table, limit=limit, offset=offset)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/system/data/{database}/{table}")
def insert_system_data_row(
    database: str,
    table: str,
    body: dict[str, Any],
    request: Request,
) -> dict[str, Any]:
    require_admin(request)
    try:
        return system_data.insert(database, table, body)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/api/system/data/{database}/{table}")
def update_system_data_row(
    database: str,
    table: str,
    body: dict[str, Any],
    request: Request,
) -> dict[str, Any]:
    """Sparse row update: 'key' selects the row and 'values' the new column values.

    Supplied-field semantics: both fields are required objects; only those two
    top-level fields are accepted; an explicit null is rejected rather than
    read as an omission. Whether the table may change at all is decided
    separately by the System Data mutation policy.
    """
    require_admin(request)
    _reject_unknown_fields(body, _UPDATE_FIELDS, operation="update")
    key = _supplied_object_field(body, "key", operation="update")
    values = _supplied_object_field(body, "values", operation="update")
    try:
        return system_data.update(database, table, key, values)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/api/system/data/{database}/{table}")
def delete_system_data_row(
    database: str,
    table: str,
    body: dict[str, Any],
    request: Request,
) -> dict[str, Any]:
    """Delete rows by primary key; 'key' is the only accepted top-level field.

    Supplied-field semantics: the key object is required, must not be null,
    and unknown top-level fields are rejected.
    """
    require_admin(request)
    _reject_unknown_fields(body, _DELETE_FIELDS, operation="delete")
    key = _supplied_object_field(body, "key", operation="delete")
    try:
        return system_data.delete(database, table, key)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
