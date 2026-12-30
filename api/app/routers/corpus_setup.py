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

"""Corpus setup endpoints: source acquisition and the pre-build asset
lifecycle — uploads, URL and catalogue imports, ledger decode, asset
listing and curation (language, metadata, layout, voices, page estimates),
scan/content retrieval, and the corpus profile list.

Part of the corpus-router decomposition; the corpus façade composes this
router with the other per-workspace routers. Every URL here is unchanged
from the single-module router it came from — see
tests/test_corpus_route_table.py for the pin.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

from ..celf_queries import source_documents as document_queries
from ..celf_queries.access import AccessContext, InvalidQuery, NotFound
from ..config import settings
from ..corpus.corpus_builder import (
    CORPUS_PROFILES,
    pdf_corpus_builds,
    pdf_corpus_repository,
)
from ..http_auth import require_admin
from ..llm_tools import run_pdf_llm
from ..models import (
    GutenbergImport,
    PageEstimatePatch,
    PdfAssetLanguagePatch,
    PdfAssetMetadataPatch,
    PdfAudioVoiceAssignments,
    PdfDocumentLayoutPatch,
    PdfLlmRequest,
    PdfPageLabelsPatch,
    PdfSourceUrlImport,
)
from ..pdf_tools import extract_pdf_text
from ..source.source_media import (
    fetch_source_url,
    load_gutenberg_etext,
    search_project_gutenberg,
    search_wikisource,
)
from .corpus_common import _resolve_pdf_corpus_provider

logger = logging.getLogger(__name__)

# No tags here on purpose: the corpus façade's APIRouter carries
# tags=["corpus-builder"], and FastAPI applies those to every route as it
# includes this router. Adding tags here would duplicate them in OpenAPI.
router = APIRouter()


def _page_llm(
    mode: str,
    profile_id: str | None,
    model: str | None,
    *,
    provider: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
) -> Any:
    """The model-assisted page-number chooser, only when asked for and a provider profile is named.

    Administrator profiles live in the browser, so their provider, endpoint and key travel on the request exactly as
    they do for a build; a published researcher profile is resolved on the server. Nothing here is persisted.
    """
    if mode != "auto_llm" or not profile_id:
        return None
    payload: dict[str, Any] = {"provider_profile_id": profile_id}
    for key, value in (("model", model), ("provider", provider), ("base_url", base_url), ("api_key", api_key)):
        if value:
            payload[key] = value
    return pdf_corpus_builds.page_marker_chooser(_resolve_pdf_corpus_provider(payload))


def _attach_wikisource_scans(asset: dict[str, Any], data: bytes, url: str) -> dict[str, Any]:
    """Best-effort DjVu page renders for a Wikisource import. The transcription is already saved."""
    try:
        from urllib.parse import urlparse

        from ..source.source_wikisource import is_wikisource_host

        parsed = urlparse(url)
        host = parsed.hostname or ""
    except ValueError:
        return asset
    # Hostname comparison, not substring containment, and the provider's own
    # predicate: "wikisource.org.evil.com" or a query string mentioning the
    # host must not open the scan fetch. ProviderHttp stays the real defense;
    # this keeps the gate honest.
    if not is_wikisource_host(host):
        return asset
    try:
        from ..source.source_provider import ProviderHttp
        from ..source.source_wikisource import (
            fetch_wikisource_scans,
            scan_targets_from_html,
        )

        targets = scan_targets_from_html(data.decode("utf-8", errors="replace"))
        if not targets:
            return asset
        base = f"{parsed.scheme}://{parsed.netloc}"
        scans, warnings = fetch_wikisource_scans(ProviderHttp("wikimedia"), base, targets)
        if scans or warnings:
            return pdf_corpus_repository.store_source_scans(
                asset["asset_id"], scans, source="wikisource_djvu", warnings=warnings,
            )
    except Exception:
        logger.warning("Wikisource scan download failed", exc_info=True)
    return asset


@router.post("/api/pdf/extract")
async def pdf_extract(
    file: UploadFile = File(...),
    page: int | None = Query(default=None, ge=1),
) -> dict[str, Any]:
    try:
        # The same upload ceiling as every other source-ingestion route: a
        # quick text extraction must not buffer an unbounded upload in memory.
        limit = settings.pdf_max_upload_mb * 1024 * 1024
        chunks: list[bytes] = []
        total = 0
        while chunk := await file.read(1024 * 1024):
            total += len(chunk)
            if total > limit:
                raise HTTPException(
                    status_code=413,
                    detail=f"Source exceeds the {settings.pdf_max_upload_mb} MiB upload limit",
                )
            chunks.append(chunk)
        return extract_pdf_text(b"".join(chunks), page=page)
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("PDF extraction failed")
        raise HTTPException(
            status_code=500,
            detail=f"PDF extraction failed: {exc}",
        ) from exc


@router.post("/api/pdf/assets")
async def create_pdf_asset(
    file: UploadFile = File(...),
    ocr_mode: str = Form(default="auto"),
    ocr_languages: str = Form(default="eng+fra+deu"),
    source_illegibility: float = Form(default=0),
    page_number_detection: str = Form(default="auto"),
    provider_profile_id: str = Form(default=""),
    model: str = Form(default=""),
    provider: str = Form(default=""),
    base_url: str = Form(default=""),
    api_key: str = Form(default=""),
    audio_diarization: bool = Form(default=True),
) -> dict[str, Any]:
    if ocr_mode not in {"auto", "never", "always"}:
        raise HTTPException(status_code=422, detail="ocr_mode must be auto, never, or always")
    if source_illegibility < 0 or source_illegibility > 100:
        raise HTTPException(status_code=422, detail="source_illegibility must be between 0 and 100")
    if page_number_detection not in {"auto", "auto_llm", "off"}:
        raise HTTPException(status_code=422, detail="page_number_detection must be auto, auto_llm, or off")
    try:
        from ..source.source_safety import MAX_SOURCE_BYTES

        max_bytes = settings.pdf_max_upload_mb * 1024 * 1024
        if not str(file.filename or "").lower().endswith(".pdf") and file.content_type != "application/pdf":
            max_bytes = min(max_bytes, MAX_SOURCE_BYTES)
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail=f"Source exceeds the {max_bytes // (1024 * 1024)} MiB upload limit",
                )
            chunks.append(chunk)
        data = b"".join(chunks)
        # Extraction, OCR and page-number detection are blocking and can take minutes;
        # running them on the event loop would stall every other API request meanwhile.
        return await run_in_threadpool(
            pdf_corpus_repository.save_asset,
            data,
            filename=file.filename or "source.pdf",
            ocr_mode=ocr_mode,
            ocr_languages=ocr_languages or "eng+fra+deu",
            source_illegibility=source_illegibility,
            content_type=file.content_type or "",
            detect_page_numbers=page_number_detection != "off",
            page_llm=_page_llm(
                page_number_detection, provider_profile_id, model,
                provider=provider, base_url=base_url, api_key=api_key,
            ),
            audio_diarization=audio_diarization,
        )
    except HTTPException:
        # The streaming size ceiling above answers 413; a broad handler must
        # not mask it as a server error.
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("PDF asset ingestion failed")
        raise HTTPException(status_code=500, detail=f"PDF asset ingestion failed: {exc}") from exc


@router.post("/api/corpus/ledger/decode")
async def decode_corpus_ledger(file: UploadFile = File(...)) -> dict[str, Any]:
    """Decode an uploaded ``.jsonl.zst`` publication into plain JSONL text.

    The browser importer only reads plaintext JSONL, so archival ledgers are
    decompressed, validated, and evidence-rehydrated here rather than guessed at
    client-side.
    """
    import tempfile

    from .. import derridai_ledger

    name = file.filename or "ledger.jsonl.zst"
    if not name.endswith(".zst"):
        raise HTTPException(status_code=400, detail="Expected a .jsonl.zst ledger.")
    limit = settings.pdf_max_upload_mb * 1024 * 1024
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "ledger.jsonl.zst"
        size = 0
        with target.open("wb") as handle:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(status_code=413, detail="The ledger exceeds the upload size limit.")
                handle.write(chunk)
        try:
            records = derridai_ledger.read_jsonl_zst(target)
        except (derridai_ledger.LedgerValidationError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    text = "\n".join(json.dumps(record, ensure_ascii=False) for record in records) + "\n"
    return {"text": text, "record_count": len(records), "filename": name.removesuffix(".zst")}


@router.post("/api/pdf/assets/url")
def import_pdf_asset_url(body: PdfSourceUrlImport) -> dict[str, Any]:
    try:
        data, filename, content_type = fetch_source_url(body.url, max_bytes=settings.pdf_max_upload_mb * 1024 * 1024)
        asset = pdf_corpus_repository.save_asset(
            data, filename=filename, source_illegibility=body.source_illegibility,
            content_type=content_type, source_url=body.url,
            detect_page_numbers=body.page_number_detection != "off",
            page_llm=_page_llm(
                body.page_number_detection, body.provider_profile_id, body.model,
                provider=body.provider, base_url=body.base_url, api_key=body.api_key,
            ),
        )
        return _attach_wikisource_scans(asset, data, body.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except httpx.HTTPStatusError as exc:
        # The remote site refused or lacked the page: an upstream problem, not a server fault.
        logger.warning("URL source fetch returned %s for %s", exc.response.status_code, body.url)
        raise HTTPException(
            status_code=502,
            detail=f"The source site returned HTTP {exc.response.status_code} for {body.url}.",
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Could not reach the source site: {exc}") from exc
    except Exception as exc:
        logger.exception("URL source ingestion failed")
        raise HTTPException(status_code=500, detail=f"URL source ingestion failed: {exc}") from exc


@router.get("/api/pdf/gutenberg/search")
def search_gutenberg_texts(q: str = Query(default="", max_length=200), limit: int = Query(default=12, ge=1, le=30)) -> dict[str, Any]:
    try:
        return {"items": search_project_gutenberg(q, limit)}
    except Exception as exc:
        logger.exception("Project Gutenberg search failed")
        raise HTTPException(status_code=502, detail=f"Project Gutenberg search failed: {exc}") from exc


@router.get("/api/pdf/wikisource/search")
def search_wikisource_texts(
    q: str = Query(default="", max_length=200),
    limit: int = Query(default=12, ge=1, le=30),
    language: str = Query(default="en", pattern="^[a-z]{2,3}$"),
) -> dict[str, Any]:
    try:
        return {"items": search_wikisource(q, limit, language)}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Wikisource search failed")
        raise HTTPException(status_code=502, detail=f"Wikisource search failed: {exc}") from exc


@router.post("/api/pdf/gutenberg/import")
def import_gutenberg_text(body: GutenbergImport) -> dict[str, Any]:
    try:
        text, catalog = load_gutenberg_etext(body.etext_id)
        return pdf_corpus_repository.save_asset(
            text.encode("utf-8"), filename=f"{catalog.get('title') or body.etext_id}.txt",
            source_illegibility=body.source_illegibility, content_type="text/plain",
            catalog_metadata=catalog, source_url=f"https://www.gutenberg.org/ebooks/{body.etext_id}",
            detect_page_numbers=body.page_number_detection != "off",
            page_llm=_page_llm(
                body.page_number_detection, body.provider_profile_id, body.model,
                provider=body.provider, base_url=body.base_url, api_key=body.api_key,
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Project Gutenberg import failed")
        raise HTTPException(status_code=502, detail=f"Project Gutenberg import failed: {exc}") from exc


@router.get("/api/pdf/assets")
def list_pdf_assets() -> dict[str, Any]:
    return {"items": pdf_corpus_repository.list_assets()}


@router.delete("/api/pdf/assets/{asset_id}")
def delete_pdf_asset(asset_id: str, cascade: bool = Query(default=False)) -> dict[str, Any]:
    try:
        return pdf_corpus_builds.discard_source(asset_id, cascade=cascade)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="PDF asset not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/api/pdf/assets/{asset_id}")
def get_pdf_asset(asset_id: str) -> dict[str, Any]:
    try:
        return pdf_corpus_repository.get_asset(asset_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="PDF asset not found") from exc


@router.patch("/api/pdf/assets/{asset_id}/voice-assignments")
def patch_audio_voice_assignments(asset_id: str, body: PdfAudioVoiceAssignments) -> dict[str, Any]:
    """Name diarized voices and project the reviewed names into current records."""
    try:
        return pdf_corpus_builds.update_voice_assignments(asset_id, body.assignments)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Source asset not found.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch("/api/pdf/assets/{asset_id}/page-labels")
def patch_pdf_asset_page_labels(asset_id: str, body: PdfPageLabelsPatch) -> dict[str, Any]:
    try:
        return pdf_corpus_repository.update_page_labels(asset_id, body.labels)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="PDF asset not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch("/api/pdf/assets/{asset_id}/page-estimate")
def patch_pdf_asset_page_estimate(asset_id: str, body: PageEstimatePatch) -> dict[str, Any]:
    try:
        return pdf_corpus_repository.apply_page_estimate(
            asset_id, words_per_page=body.words_per_page, one_record_per_page=body.one_record_per_page,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="PDF asset not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/pdf/assets/{asset_id}/scans/{index}")
def get_pdf_asset_scan(asset_id: str, index: int) -> FileResponse:
    try:
        path = pdf_corpus_repository.scan_image_path(asset_id, index)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Scan page not found") from exc
    return FileResponse(path, media_type="image/jpeg")


@router.patch("/api/pdf/assets/{asset_id}/language")
def patch_pdf_asset_language(asset_id: str, body: PdfAssetLanguagePatch) -> dict[str, Any]:
    try:
        return pdf_corpus_repository.update_asset_language(
            asset_id,
            language=body.language,
            skipped=body.skip_language,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="PDF asset not found") from exc


@router.patch("/api/pdf/assets/{asset_id}/metadata")
def patch_pdf_asset_metadata(asset_id: str, body: PdfAssetMetadataPatch) -> dict[str, Any]:
    try:
        return pdf_corpus_repository.update_asset_metadata(
            asset_id,
            metadata=body.metadata,
            skip_fields=body.skip_fields,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="PDF asset not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/pdf/assets/{asset_id}/language-suggestion")
def suggest_pdf_asset_language(asset_id: str, body: PdfLlmRequest) -> dict[str, Any]:
    if body.mode != "detect_language":
        raise HTTPException(status_code=422, detail="Language suggestions require detect_language mode.")
    try:
        asset = pdf_corpus_repository.get_asset(asset_id)
        initial = asset.get("initial_metadata") if isinstance(asset.get("initial_metadata"), dict) else {}
        if initial.get("language"):
            return {"mode": "detect_language", "language": initial["language"], "source": "existing"}
        source = "\n\n".join(str(block.get("text") or "") for block in pdf_corpus_repository.load_blocks(asset_id))
        body.raw_text = source[:12000]
        return run_pdf_llm(body)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="PDF asset not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Source language suggestion failed")
        raise HTTPException(status_code=502, detail=f"Source language could not be suggested: {exc}") from exc


@router.patch("/api/pdf/assets/{asset_id}/document-layout")
def patch_pdf_asset_document_layout(asset_id: str, body: PdfDocumentLayoutPatch) -> dict[str, Any]:
    try:
        return pdf_corpus_repository.update_document_layout(asset_id, body.model_dump(exclude_none=True))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="PDF asset not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/pdf/assets/{asset_id}/content")
def get_pdf_asset_content(asset_id: str) -> FileResponse:
    try:
        asset = pdf_corpus_repository.get_asset(asset_id)
        suffix = str(asset.get("content_suffix") or ".pdf")
        path = pdf_corpus_repository.asset_content_path(asset_id, suffix)
        media_type = str(asset.get("media_type") or "application/pdf").split(";", 1)[0]
        return FileResponse(path, media_type=media_type, headers={"Content-Disposition": f'inline; filename="{asset.get("filename") or "source"}"'})
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="PDF asset not found") from exc


@router.get("/api/pdf/assets/{asset_id}/blocks")
def get_pdf_asset_blocks(
    asset_id: str,
    request: Request,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=1000),
    ids: str = Query(default="", max_length=20000),
    around: str = Query(default="", max_length=200),
    page: int | None = Query(default=None, ge=1),
) -> dict[str, Any]:
    access = AccessContext.for_user(require_admin(request))
    try:
        return document_queries.source_units_page(
            access,
            asset_id,
            offset=offset,
            limit=limit,
            ids=[value.strip() for value in ids.split(",") if value.strip()],
            around=around or None,
            page=page,
            repository=pdf_corpus_repository,
        )
    except NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidQuery as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/pdf/corpus-profiles")
def list_pdf_corpus_profiles() -> dict[str, Any]:
    return {"items": list(CORPUS_PROFILES.values())}
