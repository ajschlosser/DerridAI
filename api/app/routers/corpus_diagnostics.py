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

"""Corpus diagnostics endpoints: administrator inspection of model activity
and build runs, enrichment metrics, the enrichment ledger export, and the
unfinished-build download.

Part of the corpus-router decomposition; the corpus façade composes this
router with the other per-workspace routers. Every URL here is unchanged
from the single-module router it came from — see
tests/test_corpus_route_table.py for the pin.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse

from ..corpus.corpus_builder import pdf_corpus_builds
from ..http_auth import require_admin

# No tags here on purpose: the corpus façade's APIRouter carries
# tags=["corpus-builder"], and FastAPI applies those to every route as it
# includes this router. Adding tags here would duplicate them in OpenAPI.
router = APIRouter()


@router.get("/api/pdf/corpus-builds/{build_id}/llm-live-output")
def get_pdf_corpus_llm_live_output(build_id: str, request: Request) -> dict[str, Any]:
    """Current unvalidated model drafts for an administrator who opened Model activity."""
    require_admin(request)
    try:
        return pdf_corpus_builds.llm_live_output(build_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc


@router.get("/api/pdf/corpus-builds/{build_id}/llm-trace")
def get_pdf_corpus_llm_trace(build_id: str, request: Request) -> dict[str, Any]:
    """Rendered prompts and validated/raw outputs for administrator build inspection."""
    require_admin(request)
    try:
        return pdf_corpus_builds.llm_trace(build_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc


@router.get("/api/pdf/corpus-enrichment-metrics")
def get_pdf_corpus_enrichment_metrics(build_id: str = "", run_id: str = "", arm: str = "", group_by: str = ""):
    try:
        return pdf_corpus_builds.enrichment_metrics(build_id, run_id, arm, group_by)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc


@router.get("/api/pdf/corpus-enrichment-ledger.csv")
def export_pdf_corpus_enrichment_ledger():
    """Every ledger event as one CSV row with its experiment columns, for analysis outside the app."""
    return Response(pdf_corpus_builds.enrichment_ledger_csv(), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="enrichment-ledger.csv"'})


@router.get("/api/pdf/corpus-builds/{build_id}/download-unfinished")
def download_unfinished_pdf_corpus_build(build_id: str) -> FileResponse:
    """Download current build state for inspection without publishing it."""
    try:
        artifact = pdf_corpus_builds.create_unfinished_export(build_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    return FileResponse(
        artifact["path"],
        media_type="application/zip",
        filename=str(artifact["filename"]),
    )