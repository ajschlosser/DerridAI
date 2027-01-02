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

"""Corpus publication endpoints: publishing a finished build and downloading
its publication artifact or integrity file.

Part of the corpus-router decomposition; the corpus façade composes this
router with the other per-workspace routers. Every URL here is unchanged
from the single-module router it came from — see
tests/test_corpus_route_table.py for the pin.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from ..corpus.corpus_builder import pdf_corpus_builds, pdf_corpus_repository
from ..models import PdfCorpusPublishRequest

# No tags here on purpose: the corpus façade's APIRouter carries
# tags=["corpus-builder"], and FastAPI applies those to every route as it
# includes this router. Adding tags here would duplicate them in OpenAPI.
router = APIRouter()


@router.post("/api/pdf/corpus-builds/{build_id}/publish")
def publish_pdf_corpus_build(build_id: str, body: PdfCorpusPublishRequest) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.publish(
            build_id, require_acceptance=body.require_acceptance, accept_unreviewed=body.accept_unreviewed
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/api/pdf/publications/{publication_id}/download")
def download_pdf_corpus_publication(publication_id: str) -> FileResponse:
    try:
        path = pdf_corpus_repository.publication_path(publication_id)
    except ValueError as exc:
        # A legacy plaintext-only publication is clearly rejected rather than
        # served (owner ruling D19: current compressed format only).
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not path.exists():
        raise HTTPException(status_code=404, detail="Publication not found")
    return FileResponse(path, media_type="application/zstd", filename=f"{publication_id}.jsonl.zst")


@router.get("/api/pdf/publications/{publication_id}/integrity")
def download_pdf_corpus_publication_integrity(publication_id: str) -> FileResponse:
    try:
        path = pdf_corpus_repository.publication_path(publication_id)
        integrity = pdf_corpus_repository.publication_integrity_path(publication_id)
    except ValueError as exc:
        # Legacy plaintext-only publication: clearly rejected (owner ruling D19).
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not path.exists() or not integrity.exists():
        raise HTTPException(status_code=404, detail="Publication integrity file not found")
    return FileResponse(integrity, media_type="text/plain", filename=f"{publication_id}.sha512")