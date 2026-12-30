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

"""Corpus build lifecycle endpoints: creating and listing builds, the
build detail read (with its live provider-capacity readings),
reconciliation, provider switching, warning acknowledgement, and the
cancel/pause/delete/resume controls.

Part of the corpus-router decomposition; the corpus façade composes this
router with the other per-workspace routers. Every URL here is unchanged
from the single-module router it came from — see
tests/test_corpus_route_table.py for the pin.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from ..concurrency import capacity_coordinator, provider_capacity_key, provider_limit
from ..config import settings
from ..corpus.corpus_builder import pdf_corpus_builds, pdf_corpus_repository
from ..http_auth import require_admin
from ..models import (
    BuildWarningAcknowledgement,
    PdfCorpusBuildCreate,
    PdfCorpusBuildResume,
    PdfCorpusProviderSwitch,
)
from .corpus_common import _resolve_pdf_corpus_provider

# No tags here on purpose: the corpus façade's APIRouter carries
# tags=["corpus-builder"], and FastAPI applies those to every route as it
# includes this router. Adding tags here would duplicate them in OpenAPI.
router = APIRouter()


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


@router.patch("/api/pdf/corpus-builds/{build_id}/provider-profile")
def patch_pdf_corpus_provider_profile(build_id: str, body: PdfCorpusProviderSwitch) -> dict[str, Any]:
    try:
        resolved = _resolve_pdf_corpus_provider(body.model_dump(exclude_none=True))
        return pdf_corpus_builds.switch_provider_profile(build_id, resolved)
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
