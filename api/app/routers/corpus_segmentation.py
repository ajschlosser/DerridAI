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

"""Corpus segmentation endpoints: how a source divides into records.

The source-unit policy pair (preview and derive) lives before any build
exists; the manifest trio (regenerate, patch, confirm) and the record
surgery endpoints (merge, create-from-selection, boundary
adjudication, split) shape the build's segmentation and its manifest.
The manifest continuation endpoints preserve the build's stored
concurrency through the shared operation-payload helper.

Part of the corpus-router decomposition; the corpus façade composes this
router with the other per-workspace routers. Every URL here is unchanged
from the single-module router it came from — see
tests/test_corpus_route_table.py for the pin.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from ..corpus.corpus_builder import pdf_corpus_builds, pdf_corpus_repository
from ..models import (
    PdfCorpusBoundaryAdjudication,
    PdfCorpusManifestPatch,
    PdfCorpusRecordFromSelection,
    PdfCorpusRecordMerge,
    PdfCorpusRecordRerun,
    PdfCorpusRecordSplit,
    PdfSourceUnitPolicy,
)
from .corpus_common import (
    _resolve_pdf_corpus_provider,
    _resolved_build_operation_payload,
)

# No tags here on purpose: the corpus façade's APIRouter carries
# tags=["corpus-builder"], and FastAPI applies those to every route as it
# includes this router. Adding tags here would duplicate them in OpenAPI.
router = APIRouter()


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


@router.post("/api/pdf/corpus-builds/{build_id}/records/{record_id}/merge")
def merge_pdf_corpus_record(build_id: str, record_id: str, body: PdfCorpusRecordMerge) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.merge(build_id, record_id, body.direction, body.expected_revision)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus record not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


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
