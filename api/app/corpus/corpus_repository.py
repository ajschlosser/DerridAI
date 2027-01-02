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

"""SQLite-backed persistence for Corpus Builder: builds, assets, records and publications.

This module owns the repository layer Corpus Builder reads and writes
through: build directories and their JSON payloads, asset staging and
extraction, Record persistence with conditional-write conflict detection
(``RecordStateConflict``), review checkpoints, page labels and estimates,
and publication artifacts with SHA-512 sidecars. Payload writes are
atomic - a unique sibling tempfile, then a rename that retries only
Windows sharing conflicts - so concurrent workers and an active reviewer
never observe a half-written payload. Assertion-status values written
before the cELF rename are normalized on read.

Moved verbatim out of corpus_builder.py, which keeps the class and its
support names as compatibility exports; new persistence logic belongs
here rather than in the facade.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from typing import Any

import fitz
from pydantic import ValidationError

from ..config import settings
from ..field_assertions import migrate_record_assertions
from ..language_segmentation import profile_metadata as language_segmentation_profile
from ..main_text_start import infer_main_text_start
from ..metadata import metadata_exemplar_journal
from ..metadata.metadata_schema import MetadataSchema
from ..operation_events import note_corpus_build, note_resource_changed
from ..page_markers import DETECTOR_VERSION as PAGE_DETECTOR_VERSION
from ..persistence_errors import PersistenceBusyError
from ..source.source_quality import assess_extracted_source
from ..system_store import system_store
from . import corpus_document_context, corpus_queue_projection
from .corpus_extraction import _image_bytes_to_pdf, extract_source_document
from .corpus_record_quality import iso_now
from .corpus_review_queue import (
    QueueFilter,
    QueueSelection,
    QueueSelectionCache,
    select_queue,
)
from .corpus_review_state import _decorate_review_state
from .corpus_reviewer_helpers import (
    _operation_from_build,
    _present_for_reviewer,
    _scrub_canonical_transport,
)


def corpus_root() -> Path:
    root = Path(settings.chroma_data_root).expanduser().resolve() / ".home" / "pdf-corpus"
    for part in ("assets", "builds", "publications"):
        (root / part).mkdir(parents=True, exist_ok=True)
    return root


def _atomic_replace(source: str | Path, target: str | Path) -> None:
    """Retry only Windows sharing/access conflicts; preserve the original on exhaustion."""
    for attempt in range(5):
        try:
            os.replace(source, target)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in {5, 32} or attempt == 4:
                raise
            time.sleep(0.005 * (2 ** attempt))


def _json_write(path: Path, payload: Any) -> None:
    """Write JSON atomically without a shared temporary filename.

    Multiple Corpus Builder workers can persist telemetry while a reviewer is
    active. A fixed ``*.tmp`` path lets concurrent writers truncate/interleave
    one another before ``os.replace``. Use a unique sibling tempfile instead.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        _atomic_replace(tmp, path)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            # Safe: best-effort removal of a leftover temp file after the
            # atomic replace succeeded or the original error is propagating.
            pass


def _json_read(path: Path, default: Any = None) -> Any:
    for attempt in range(4):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except PermissionError:
            if os.name != "nt" or attempt == 3:
                raise
            # Windows can briefly deny opens while another repository atomically replaces this file.
            time.sleep(0.005 * (2 ** attempt))
        except (FileNotFoundError, json.JSONDecodeError):
            return default


# 2026: renamed to match the cELF Core Specification's assertion-status vocabulary
# (llm_inferred -> model_inferred, human_confirmed_absent -> confirmed_absent). Builds and
# records written before the rename still have the old values on disk; normalize them the
# first time they are read, in place, the same way _with_start_inference backfills a field
# that did not exist yet.
_STATUS_VOCABULARY_MIGRATIONS = {"llm_inferred": "model_inferred", "human_confirmed_absent": "confirmed_absent"}
_STATUS_BEARING_KEYS = {"status", "source"}


def _migrate_status_vocabulary(value: Any) -> Any:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _STATUS_BEARING_KEYS and isinstance(item, str) and item in _STATUS_VOCABULARY_MIGRATIONS:
                value[key] = _STATUS_VOCABULARY_MIGRATIONS[item]
            else:
                _migrate_status_vocabulary(item)
    elif isinstance(value, list):
        for item in value:
            _migrate_status_vocabulary(item)
    return value


def _block_map_digest(blocks: list[dict[str, Any]]) -> str:
    """Content identity of an extraction block map, for tamper-evident archives."""
    return hashlib.sha256(
        json.dumps(blocks, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _block_maps_equivalent(
    current: list[dict[str, Any]], proposed: list[dict[str, Any]]
) -> bool:
    """Whether repagination would leave the locator-relevant topology unchanged.

    Comparison covers the facts a saved locator depends on — block identity, text, and
    page — in document order. A reconfirmation that recomputes the same map is not a
    topology repair and must not advance the block-map generation (owner ruling D02
    separates cosmetic no-ops from repairs that can invalidate evidence).
    """

    def identity(blocks: list[dict[str, Any]]) -> list[tuple[str, str, Any]]:
        return [
            (str(block.get("block_id") or ""), str(block.get("text") or ""), block.get("page"))
            for block in blocks
        ]

    return identity(current) == identity(proposed)


class RecordStateConflict(ValueError):
    """A conditional Record write lost a concurrent canonical-state race."""


def _is_sqlite_lock_error(exc: BaseException) -> bool:
    """Adapter-local recognition of SQLite's transient lock vocabulary."""

    return isinstance(exc, sqlite3.OperationalError) and (
        "database is locked" in str(exc).casefold()
        or "database table is locked" in str(exc).casefold()
        or "database schema is locked" in str(exc).casefold()
    )


class PdfCorpusRepository:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or corpus_root()
        for part in ("assets", "builds", "publications"):
            (self.root / part).mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._asset_ingest_lock = threading.RLock()
        # Registry access stays under _lock. Retain entries after deletion so a
        # queued caller cannot obtain a different admission lock for the same ID.
        self._checkpoint_locks: dict[str, Any] = {}
        # Review paging is read-heavy. Keep a small, read-only parsed snapshot cache so
        # changing pages does not JSON-decode and migrate the entire corpus on every
        # GraphQL request. The SQLite file signature catches writers in another process;
        # local writers also invalidate explicitly below.
        self._review_records_cache: dict[
            str, tuple[tuple[int, int], list[dict[str, Any]]]
        ] = {}
        self._review_records_cache_capacity = 4
        self._queue_selection_cache = QueueSelectionCache()
        # (payload digest, schema signature) pairs known to be fixed points of
        # ``migrate_record_assertions``/``_migrate_status_vocabulary``. Migration is
        # idempotent and every writer already migrates, so re-running it on every read
        # of an unchanged payload was most of the cost of loading or saving a corpus.
        self._migration_fixed_points: set[tuple[bytes, bytes]] = set()
        # Per-Record payload-write counters, maintained in memory and bumped under
        # _lock by every committed write (save_records, update_record, reconcile).
        # They let consumers validate cached derivations cheaply: an equal counter
        # proves no committed write since, a changed one proves the cache may be
        # stale. Counters reset with the process; a fresh instance starts every
        # Record at zero, which only ever forces recomputation.
        self._record_write_tokens: dict[str, dict[str, int]] = {}
        self._metadata_projection_callback: Callable[[str], None] | None = None
        self._initialized_record_databases: dict[str, tuple[int, int, int]] = {}
        # A cold JSONL -> SQLite bootstrap creates the database file before its
        # canonical rows are committed. Track that narrow window separately from
        # the repository lock so ordinary initialized reads remain lock-free while
        # concurrent cold readers wait for the bootstrap leader to finish.
        self._record_bootstrap_guard = threading.Lock()
        self._record_bootstrapping: set[str] = set()

    def asset_meta_path(self, asset_id: str) -> Path:
        return self.root / "assets" / f"{asset_id}.json"

    def asset_pdf_path(self, asset_id: str) -> Path:
        return self.root / "assets" / f"{asset_id}.pdf"

    def asset_blocks_path(self, asset_id: str) -> Path:
        return self.root / "assets" / f"{asset_id}.blocks.jsonl"

    def asset_block_map_archive_path(self, asset_id: str, generation: int) -> Path:
        """The preserved copy of a superseded extraction block map.

        Repagination re-mints every positional block ID, so the map that earlier locators
        were minted against is archived here before it is replaced. Archives are immutable
        once written and are deleted with the asset.
        """
        return self.root / "assets" / f"{asset_id}.blockmap.gen-{int(generation)}.json"

    def asset_content_path(self, asset_id: str, suffix: str = ".pdf") -> Path:
        suffix = suffix if str(suffix).startswith(".") else f".{suffix}"
        return self.root / "assets" / f"{asset_id}{suffix}"

    def save_asset(
        self, data: bytes, *, filename: str, ocr_mode: str = "auto", ocr_languages: str = "eng+fra+deu",
        source_illegibility: float = 0, content_type: str = "", catalog_metadata: dict[str, Any] | None = None,
        source_url: str | None = None, detect_page_numbers: bool = True,
        page_llm: Any = None, audio_diarization: bool = True,
    ) -> dict[str, Any]:
        if not data:
            raise ValueError("The uploaded source was empty.")
        from ..source.source_media import (
            clamp_illegibility,
            content_suffix_for,
            declared_text_charset,
            detect_media_kind,
            infer_initial_metadata,
            media_type_for,
        )
        from ..source.source_quality import page_source_quality_report
        from ..source.source_safety import (
            check_size,
            executable_version,
            extraction_provenance,
        )

        check_size(data, settings.pdf_max_upload_mb * 1024 * 1024)
        illegibility = clamp_illegibility(source_illegibility)
        kind = detect_media_kind(filename, data, content_type)
        declared_charset = declared_text_charset(content_type)
        # OCR is an image-region operation. Keep legacy request fields accepted for
        # compatibility, but never let them affect text, audio, URL, or Gutenberg
        # extraction identities or behavior.
        if kind not in {"pdf", "image"}:
            ocr_mode = "never"
            illegibility = 0.0
        digest = hashlib.sha256(data).hexdigest()
        # Default PDF uploads keep the historical content-addressed id.
        if kind == "audio":
            extraction_contract = "source-extraction-v3-word-speakers"
        elif kind == "rtf":
            # The decoder now honours group-scoped \ucN counts, the
            # keyword-terminating space, per-half surrogate fallbacks, and
            # the four-digit hex cap; assets extracted before that decode
            # to different text and must not be served for a reimport of
            # the same bytes.
            extraction_contract = "source-extraction-v3-rtf-unicode-fidelity"
        else:
            extraction_contract = "source-extraction-v2"
        identity = digest
        if kind != "pdf" or ocr_mode != "auto" or illegibility:
            identity = hashlib.sha256(
                f"{digest}|{kind}|{extraction_contract}|{ocr_mode}|{illegibility:.2f}".encode()
            ).hexdigest()
        if declared_charset and kind in {"html", "text", "gutenberg", "url"}:
            # A usable declared charset changes the decoded text, so it changes
            # the asset: separate it from the legacy forced decode and from
            # other declarations. Undeclared and utf-8-family imports keep
            # their historical identities (see declared_text_charset).
            identity = hashlib.sha256(f"{identity}|charset-{declared_charset}".encode()).hexdigest()
        if catalog_metadata and catalog_metadata.get("gutenberg_id"):
            identity = hashlib.sha256(f"{identity}|gutenberg|{catalog_metadata['gutenberg_id']}".encode()).hexdigest()
        if kind == "audio" and not audio_diarization:
            # Preserve the historical/default audio identity when diarization is on;
            # only the explicit no-diarization variant needs a distinct source id.
            identity = hashlib.sha256(f"{identity}|audio-diarization-off".encode()).hexdigest()
        if page_llm is not None and kind not in {"pdf", "audio", "image"}:
            identity = hashlib.sha256(f"{identity}|page-detection-llm".encode()).hexdigest()
        if not detect_page_numbers and kind not in {"pdf", "audio", "image"}:
            # A different page structure is a different asset; keep the two apart.
            identity = hashlib.sha256(f"{identity}|page-detection-off".encode()).hexdigest()
        else:
            identity = hashlib.sha256(f"{identity}|page-detect-v{PAGE_DETECTOR_VERSION}".encode()).hexdigest() if kind not in {"pdf", "audio", "image"} else identity
        asset_id = f"pdf-{identity[:24]}"
        suffix = ".pdf" if kind == "pdf" else content_suffix_for(kind, filename)
        meta_path = self.asset_meta_path(asset_id)
        # Keep extractor admission serialized without holding canonical coordination.
        # Lock order is ingestion then repository; extraction runs outside the latter.
        with self._asset_ingest_lock:
            with self._lock:
                existing = _json_read(meta_path)
                existing_suffix = str(existing.get("content_suffix") or ".pdf") if isinstance(existing, dict) else suffix
                if isinstance(existing, dict) and self.asset_content_path(asset_id, existing_suffix).exists():
                    return existing
            extracted = self._extract_for_ingest(
                data, filename=filename, kind=kind, ocr_mode=ocr_mode, ocr_languages=ocr_languages,
                source_illegibility=illegibility, catalog_metadata=catalog_metadata,
                detect_page_numbers=detect_page_numbers, page_llm=page_llm,
                audio_diarization=audio_diarization, charset=declared_charset,
            )
            if catalog_metadata and catalog_metadata.get("gutenberg_id"):
                extracted["media_kind"] = "gutenberg"
            blocks = list(extracted.pop("blocks"))
            if not isinstance(extracted.get("initial_metadata"), dict):
                extracted["initial_metadata"] = infer_initial_metadata(
                    "\n\n".join(str(block.get("text") or "") for block in blocks),
                    embedded=extracted.get("metadata") if isinstance(extracted.get("metadata"), dict) else {},
                    blocks=blocks, catalog=catalog_metadata,
                )
            checked_at = iso_now()
            provenance = extraction_provenance(
                str(extracted.get("extractor") or kind),
                contract=extraction_contract,
            )
            if extracted.get("ocr_pages"):
                provenance["tools"]["tesseract"] = executable_version("tesseract")
                provenance["ocr_languages"] = ocr_languages
            meta = {
                "asset_id": asset_id,
                "sha256": digest,
                "filename": extracted["filename"],
                "created_at": checked_at,
                "content_suffix": suffix,
                "media_type": media_type_for(str(extracted.get("media_kind") or kind), extracted["filename"]),
                "source_illegibility": illegibility,
                "source_quality": page_source_quality_report(blocks, extracted.get("pages") or []),
                "deterministic_checked_at": checked_at,
                "extraction_provenance": provenance,
                "catalog_metadata": dict(catalog_metadata or {}),
                # The extraction map starts at generation 1; a repagination that changes
                # locator-relevant topology supersedes it and advances the generation.
                "block_map_generation": 1,
                **({} if not source_url else {"source_url": source_url}),
                **extracted,
            }
            staged = self.root / "assets" / f".ingest-{uuid.uuid4().hex}"
            staged.mkdir()
            published: list[Path] = []
            try:
                self._stage_asset(staged, data, blocks, meta)
                with self._lock:
                    existing = _json_read(meta_path)
                    existing_suffix = str(existing.get("content_suffix") or ".pdf") if isinstance(existing, dict) else suffix
                    if isinstance(existing, dict) and self.asset_content_path(asset_id, existing_suffix).exists():
                        return existing
                    try:
                        for source, target in (
                            (staged / "content", self.asset_content_path(asset_id, suffix)),
                            (staged / "blocks", self.asset_blocks_path(asset_id)),
                            (staged / "meta", meta_path),
                        ):
                            _atomic_replace(source, target)
                            published.append(target)
                    except BaseException:
                        for target in reversed(published):
                            target.unlink(missing_ok=True)
                        raise
                return meta
            finally:
                shutil.rmtree(staged)

    @staticmethod
    def _stage_asset(staged: Path, data: bytes, blocks: list[dict[str, Any]], meta: dict[str, Any]) -> None:
        # Metadata is the publication marker and is replaced last. Flush source
        # artifacts before admission; repository coordination only covers renames.
        with (staged / "content").open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        with (staged / "blocks").open("w", encoding="utf-8") as handle:
            for block in blocks:
                handle.write(json.dumps(block, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        _json_write(staged / "meta", meta)

    def preview_unit_policy(self, asset_id: str, policy: dict[str, Any] | None) -> dict[str, Any]:
        """Counts and sample units for a source-unit policy, without saving anything."""
        from ..unit_policy import preview

        resolved_policy = dict(policy or {})
        if not resolved_policy.get("language"):
            asset = self.get_asset(asset_id)
            initial = asset.get("initial_metadata") if isinstance(asset.get("initial_metadata"), dict) else {}
            embedded = asset.get("metadata") if isinstance(asset.get("metadata"), dict) else {}
            source_language = initial.get("language") or embedded.get("language")
            if source_language not in (None, ""):
                resolved_policy["language"] = str(source_language)
        return preview(self.load_blocks(asset_id), resolved_policy)

    def derive_asset_with_units(self, asset_id: str, policy: dict[str, Any] | None) -> dict[str, Any]:
        """A new source asset whose evidence units follow ``policy``.

        The original asset is untouched. The derived asset shares the original bytes and content
        digest, divides prose blocks deterministically (text conserved), and remembers where it
        came from. Choosing ``default`` returns the asset this one was derived from, if any.
        """
        from ..source.source_quality import page_source_quality_report
        from ..unit_policy import apply_unit_policy, normalize_policy

        resolved = normalize_policy(policy)
        source = _json_read(self.asset_meta_path(asset_id))
        if not isinstance(source, dict):
            raise KeyError(asset_id)
        origin_id = str(source.get("derived_from_asset_id") or asset_id)
        if resolved["mode"] == "default":
            return self.get_asset(origin_id)
        origin = _json_read(self.asset_meta_path(origin_id))
        if not isinstance(origin, dict):
            raise KeyError(origin_id)
        if resolved["mode"] in {"sentence", "auto"} and not resolved.get("language"):
            initial = origin.get("initial_metadata") if isinstance(origin.get("initial_metadata"), dict) else {}
            embedded = origin.get("metadata") if isinstance(origin.get("metadata"), dict) else {}
            source_language = initial.get("language") or embedded.get("language")
            if source_language not in (None, ""):
                resolved = {**resolved, "language": str(source_language)}
        size_key = resolved.get("chars", "") if resolved["mode"] != "auto" else f"auto{resolved['max_chars']}"
        per_key = f"|per{resolved['per']}" if resolved.get("per") else ""
        language_key = f"|lang{resolved['language']}" if resolved.get("language") else ""
        digest = hashlib.sha256(
            f"{origin_id}|units|{resolved['mode']}|{size_key}{per_key}{language_key}".encode()
        ).hexdigest()
        derived_id = f"pdf-{digest[:24]}"
        meta_path = self.asset_meta_path(derived_id)
        with self._lock:
            existing = _json_read(meta_path)
            if isinstance(existing, dict):
                return self.get_asset(derived_id)
            blocks = self._load_block_rows(origin_id)
            derived_blocks, remap = apply_unit_policy(blocks, resolved)
            # A split child is a sub-paragraph unit: the paragraph identity belongs
            # to the source paragraph, not to each of its fragments, so children
            # drop it (R04 keeps paragraph_index a one-block-one-paragraph fact).
            for block in derived_blocks:
                if block.get("parent_block_id"):
                    block.pop("paragraph_index", None)
            children: dict[str, list[str]] = {
                str(block.get("block_id")): remap[index] for index, block in enumerate(blocks)
            }
            pages = []
            for page in origin.get("pages") or []:
                page = dict(page)
                page["block_ids"] = list(dict.fromkeys(
                    child for old in page.get("block_ids") or [] for child in children.get(str(old), [str(old)])
                ))
                pages.append(page)
            suffix = str(origin.get("content_suffix") or ".pdf")
            source_path = self.asset_content_path(origin_id, suffix)
            if source_path.exists():
                self.asset_content_path(derived_id, suffix).write_bytes(source_path.read_bytes())
            excluded = sum(1 for block in derived_blocks if block.get("excluded_reason"))
            meta = {
                **origin,
                "asset_id": derived_id,
                "created_at": iso_now(),
                "derived_from_asset_id": origin_id,
                "unit_policy": resolved,
                **(
                    {
                        "unit_segmentation": language_segmentation_profile(
                            str(resolved.get("language") or "") or None,
                            "\n".join(str(block.get("text") or "") for block in blocks[:8]),
                        )
                    }
                    if resolved["mode"] in {"sentence", "auto"}
                    else {}
                ),
                "pages": pages,
                "block_count": len(derived_blocks),
                "included_block_count": len(derived_blocks) - excluded,
                "excluded_block_count": excluded,
                "source_quality": page_source_quality_report(derived_blocks, pages),
                # A derived asset is a new block map, not a continuation of the
                # origin's: it starts at generation 1 with no repagination history.
                # Inheriting origin's counter/history would point this asset's
                # locators at archives that describe a different map (R04).
                "block_map_generation": 1,
                "block_map_history": [],
            }
            with self.asset_blocks_path(derived_id).open("w", encoding="utf-8") as handle:
                for block in derived_blocks:
                    handle.write(json.dumps(block, ensure_ascii=False) + "\n")
            _json_write(meta_path, meta)
            return self.get_asset(derived_id)

    def _extract_for_ingest(
        self, data: bytes, *, filename: str, kind: str, ocr_mode: str, ocr_languages: str,
        source_illegibility: float, catalog_metadata: dict[str, Any] | None,
        detect_page_numbers: bool = True,
        page_llm: Any = None,
        audio_diarization: bool = True,
        charset: str = "",
    ) -> dict[str, Any]:
        from ..source.source_media import (
            extract_non_pdf,
            infer_initial_metadata,
            png_text_metadata,
        )

        if kind == "image":
            pdf_bytes = _image_bytes_to_pdf(data, filename)
            extracted = extract_source_document(
                pdf_bytes, filename=filename,
                ocr_mode="always" if source_illegibility >= 99.9 else ocr_mode,
                ocr_languages=ocr_languages, source_illegibility=source_illegibility,
            )
            extracted["media_kind"] = "image"
            metadata = dict(extracted.get("metadata") or {})
            metadata.update(png_text_metadata(data))
            extracted["metadata"] = metadata
            extracted["initial_metadata"] = infer_initial_metadata(
                "\n\n".join(str(block.get("text") or "") for block in extracted.get("blocks") or []),
                embedded=metadata, blocks=list(extracted.get("blocks") or []), catalog=catalog_metadata,
            )
            return extracted
        if kind == "pdf":
            extracted = extract_source_document(
                data, filename=filename, ocr_mode=ocr_mode, ocr_languages=ocr_languages,
                source_illegibility=source_illegibility,
            )
            extracted["media_kind"] = "pdf"
            extracted["initial_metadata"] = infer_initial_metadata(
                "\n\n".join(str(block.get("text") or "") for block in extracted.get("blocks") or []),
                embedded=extracted.get("metadata") if isinstance(extracted.get("metadata"), dict) else {},
                blocks=list(extracted.get("blocks") or []), catalog=catalog_metadata,
            )
            return extracted
        return extract_non_pdf(
            data, filename=filename, kind=kind, catalog=catalog_metadata,
            detect_page_numbers=detect_page_numbers, page_llm=page_llm,
            audio_diarization=audio_diarization, charset=charset,
        )

    def get_asset(self, asset_id: str) -> dict[str, Any]:
        meta = _json_read(self.asset_meta_path(asset_id))
        if not isinstance(meta, dict):
            raise KeyError(asset_id)
        return self._with_extraction_quality(self._with_start_inference(meta))

    def _with_start_inference(self, meta: dict[str, Any]) -> dict[str, Any]:
        """Assets extracted before the inference existed get it the first time they are read, and keep it."""
        if meta.get("media_kind", "pdf") not in {"pdf", "image"}:
            return meta
        if "main_text_start_inference" in meta or not meta.get("asset_id"):
            return meta
        asset_id = str(meta["asset_id"])
        try:
            outline: list[tuple[int, str]] = []
            pdf_path = self.asset_pdf_path(asset_id)
            if pdf_path.exists():
                with fitz.open(pdf_path) as doc:
                    outline = [(int(page), str(title)) for _level, title, page in doc.get_toc(simple=True)]
            meta["outline"] = [{"page": page, "title": title} for page, title in outline[:400]]
            # Read the rows directly: load_blocks() calls get_asset(), which would re-enter this
            # inference (the key is not persisted yet) until the recursion limit, silently failing
            # and repeating that cost, plus its writes, on every read of such an asset.
            meta["main_text_start_inference"] = infer_main_text_start(self._load_block_rows(asset_id), meta.get("pages") or [], outline)
            with self._lock:
                _json_write(self.asset_meta_path(asset_id), meta)
        except Exception:  # noqa: BLE001 - a failed inference must never make an asset unreadable
            meta["main_text_start_inference"] = {"page": None, "confidence": 0.0, "clues": [], "offered": False}
        return meta

    def list_assets(self) -> list[dict[str, Any]]:
        items = []
        for path in sorted((self.root / "assets").glob("pdf-*.json"), reverse=True):
            item = _json_read(path)
            if isinstance(item, dict):
                items.append(self._with_extraction_quality(self._with_start_inference(item)))
        return items

    def _load_block_rows(self, asset_id: str) -> list[dict[str, Any]]:
        blocks: list[dict[str, Any]] = []
        path = self.asset_blocks_path(asset_id)
        if not path.exists():
            return blocks
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    blocks.append(json.loads(line))
        return blocks

    def block_map_generation(self, asset_id: str) -> int:
        """The asset's current extraction block-map generation.

        Generation 1 is the map produced by extraction. Every repagination that changes
        the locator-relevant topology supersedes the map and advances the generation; the
        superseded map is preserved as an archive (owner ruling D02: preserve the old map
        when a repair can invalidate evidence).
        """
        meta = _json_read(self.asset_meta_path(asset_id))
        if not isinstance(meta, dict):
            raise KeyError(asset_id)
        return int(meta.get("block_map_generation") or 1)

    def _archived_block_map(self, meta: dict[str, Any], generation: int) -> list[dict[str, Any]] | None:
        """The preserved block map for one superseded generation, or None when unprovable.

        An archive is only trusted when it parses, its generation matches, and its blocks
        digest matches the recorded history entry. A missing or tampered archive makes the
        generation unprovable: callers must then report locators stale instead of resolving
        them against a different map.
        """
        entry = next(
            (
                item
                for item in meta.get("block_map_history") or []
                if isinstance(item, dict) and int(item.get("generation") or 0) == generation
            ),
            None,
        )
        if entry is None:
            return None
        archive_path = self.root / str(entry.get("archive") or "")
        archive = _json_read(archive_path)
        if not isinstance(archive, dict) or int(archive.get("generation") or 0) != generation:
            return None
        blocks = archive.get("blocks")
        if not isinstance(blocks, list) or any(not isinstance(block, dict) for block in blocks):
            return None
        expected = str(entry.get("blocks_sha256") or "")
        if expected and expected != _block_map_digest(blocks):
            return None
        return blocks

    def build_block_map_state(self, build: dict[str, Any]) -> dict[str, Any]:
        """Which extraction block map a build's locators resolve against.

        ``pinned_generation`` is the asset generation the build's locators were minted
        against (``None`` when the build predates pinning). ``current_generation`` is the
        asset's present generation. ``proven`` says whether the pinned map is still
        available: the live block file when the generations match, a preserved archive
        otherwise. An unproven build must report its locators stale rather than resolve
        them against a map that means something else.

        A build without a pin is proven only while the asset has exactly one map ever
        (generation 1 and no history): with no repagination in the asset's life, the live
        map is the only map the build could have been minted against. Once an asset has
        been repaginated, an unpinned build cannot prove which map its locators name.
        """
        asset_id = str(build.get("asset_id") or "")
        meta = _json_read(self.asset_meta_path(asset_id))
        if not isinstance(meta, dict):
            raise KeyError(asset_id)
        current = int(meta.get("block_map_generation") or 1)
        pinned_raw = build.get("block_map_generation")
        pinned = (
            int(pinned_raw)
            if isinstance(pinned_raw, int) and not isinstance(pinned_raw, bool)
            else None
        )
        history = [
            item for item in meta.get("block_map_history") or [] if isinstance(item, dict)
        ]
        if pinned is None:
            proven = current == 1 and not history
        elif pinned == current:
            proven = True
        else:
            proven = 1 <= pinned < current and self._archived_block_map(meta, pinned) is not None
        return {"pinned_generation": pinned, "current_generation": current, "proven": proven}

    def _resolve_build_block_map(
        self, build: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """The extraction block map a build's locators were minted against.

        Returns ``(blocks, state)``. When ``state["proven"]`` is False the blocks are
        empty: an unprovable map must never be substituted with the current one, because
        positional block IDs mean different text under different paginations.
        """
        state = self.build_block_map_state(build)
        if not state["proven"]:
            return [], state
        asset_id = str(build.get("asset_id") or "")
        pinned = state["pinned_generation"]
        if pinned is None or pinned == state["current_generation"]:
            return self._load_block_rows(asset_id), state
        meta = _json_read(self.asset_meta_path(asset_id))
        blocks = self._archived_block_map(meta if isinstance(meta, dict) else {}, int(pinned))
        return (blocks if blocks is not None else []), state

    def _with_extraction_quality(self, meta: dict[str, Any]) -> dict[str, Any]:
        """Score extraction quality when the PDF is first loaded, including older assets."""
        if (isinstance(meta.get("extraction_noise"), dict) and isinstance(meta.get("source_quality"), dict)) or not meta.get("asset_id"):
            return meta
        asset_id = str(meta["asset_id"])
        try:
            quality = assess_extracted_source(self._load_block_rows(asset_id), meta.get("pages") or [])
            meta.update(quality)
            with self._lock:
                _json_write(self.asset_meta_path(asset_id), meta)
        except Exception:  # noqa: BLE001,S110 - quality must never make an asset unreadable
            return meta
        return meta

    def load_blocks(self, asset_id: str) -> list[dict[str, Any]]:
        with self._lock:
            self.get_asset(asset_id)
            return self._load_block_rows(asset_id)

    def load_selected_blocks(self, asset_id: str, block_ids: list[str]) -> list[dict[str, Any]]:
        from ..source.source_block_index import load_selected_blocks

        if not block_ids:
            return []
        with self._lock:
            if not isinstance(_json_read(self.asset_meta_path(asset_id)), dict):
                raise KeyError(asset_id)
            return load_selected_blocks(self.asset_blocks_path(asset_id), block_ids)

    def load_blocks_for_build(
        self, build: dict[str, Any], block_ids: list[str] | None = None
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """The blocks a build's locators name, resolved against its pinned generation.

        The same contract as unit resolution: when the pinned map cannot be proven
        the blocks are empty and the state says so — positional block IDs mean
        different text under different paginations, so a build must never resolve
        them against the current map. ``block_ids`` narrows the resolved map to
        the named blocks.
        """
        blocks, state = self._resolve_build_block_map(build)
        if block_ids is not None:
            wanted = {str(block_id) for block_id in block_ids}
            blocks = [
                block for block in blocks if str(block.get("block_id") or "") in wanted
            ]
        return blocks, state

    def update_page_labels(self, asset_id: str, labels: dict[int, str | None]) -> dict[str, Any]:
        """Apply explicit scholarly page-label overrides to a source asset.

        Physical PDF page identity never changes. Overrides update the auditable
        source metadata and block labels used for subsequently generated records.
        """
        with self._lock:
            asset = self.get_asset(asset_id)
            if asset.get("media_kind", "pdf") not in {"pdf", "image"}:
                raise ValueError("Page layout is unavailable for this source format.")
            normalized = {int(page): (str(label).strip() if label is not None else None) for page, label in labels.items()}
            valid_pages = {int(item.get("pdf_page") or 0) for item in asset.get("pages") or []}
            invalid = sorted(page for page in normalized if page not in valid_pages)
            if invalid:
                raise ValueError(f"Unknown physical PDF page(s): {', '.join(map(str, invalid[:12]))}")
            for page_info in asset.get("pages") or []:
                page_number = int(page_info.get("pdf_page") or 0)
                if page_number not in normalized:
                    continue
                if "original_printed_page_label" not in page_info:
                    page_info["original_printed_page_label"] = page_info.get("printed_page_label")
                page_info["printed_page_label"] = normalized[page_number]
                page_info["printed_page_label_source"] = "human_override"
            blocks = self.load_blocks(asset_id)
            for block in blocks:
                page_number = int(block.get("page") or 0)
                if page_number not in normalized:
                    continue
                if "original_printed_page_label" not in block:
                    block["original_printed_page_label"] = block.get("printed_page_label")
                block["printed_page_label"] = normalized[page_number]
                block["printed_page_label_source"] = "human_override"
            tmp = self.asset_blocks_path(asset_id).with_suffix(".blocks.jsonl.tmp")
            with tmp.open("w", encoding="utf-8") as handle:
                for block in blocks:
                    handle.write(json.dumps(block, ensure_ascii=False) + "\n")
            _atomic_replace(tmp, self.asset_blocks_path(asset_id))
            asset["page_label_revision"] = int(asset.get("page_label_revision") or 0) + 1
            asset["page_labels_updated_at"] = iso_now()
            _json_write(self.asset_meta_path(asset_id), asset)
        self._invalidate_asset_metadata_exemplars(asset_id)
        return asset

    def apply_page_estimate(self, asset_id: str, *, words_per_page: int, one_record_per_page: bool) -> dict[str, Any]:
        """Rebuild estimated pages from a reviewer-chosen word length. Printed pages are left alone.

        Repagination re-mints every positional block ID, so a repagination that changes
        the map is an intentional versioned topology repair, not a cosmetic edit (owner
        ruling D02): the superseded block map and page structure are preserved as an
        archive generation before they are replaced, and the asset's block-map generation
        advances. Builds keep the generation their locators were minted against, so an
        old locator still resolves to the paragraph it named — or is reported stale when
        its map cannot be proven. Reconfirming an estimate that recomputes the same map
        changes nothing and does not advance the generation.
        """
        from ..source.source_text import (
            MAX_WORDS_PER_PAGE,
            MIN_WORDS_PER_PAGE,
            blocks_from_word_groups,
            pack_paragraphs_by_words,
        )

        if not MIN_WORDS_PER_PAGE <= int(words_per_page) <= MAX_WORDS_PER_PAGE:
            raise ValueError(f"Words per page must be between {MIN_WORDS_PER_PAGE} and {MAX_WORDS_PER_PAGE}.")
        with self._lock:
            asset = self.get_asset(asset_id)
            detection = dict(asset.get("page_number_detection") or {})
            if detection.get("status") != "estimated":
                raise ValueError("Page length applies only when printed page numbers were not found.")
            paragraphs = [
                block for block in self._load_block_rows(asset_id)
                if block.get("type") == "paragraph" and not block.get("excluded_reason") and str(block.get("text") or "").strip()
            ]
            if not paragraphs:
                raise ValueError("This source has no text to paginate.")
            before = " ".join(word for block in paragraphs for word in str(block.get("text") or "").split())
            groups = pack_paragraphs_by_words(paragraphs, int(words_per_page))
            blocks, pages = blocks_from_word_groups(
                groups, extraction_method=str(paragraphs[0].get("extraction_method") or "text"),
            )
            after = " ".join(word for block in blocks for word in str(block.get("text") or "").split())
            if before != after:
                raise ValueError("Repaginating would change the source text.")
            for page in pages:
                page["words_per_page"] = int(words_per_page)
            detection.update({
                "status": "estimated",
                "pattern": "word_count",
                "convention": "word_count",
                "marker_count": len(pages),
                "first": 1 if pages else None,
                "last": len(pages) or None,
                "words_per_page": int(words_per_page),
                "one_record_per_page": bool(one_record_per_page),
                "confirmed": True,
            })
            asset["page_number_detection"] = detection
            asset["page_estimate"] = {
                "words_per_page": int(words_per_page),
                "one_record_per_page": bool(one_record_per_page),
                "confirmed": True,
            }
            current_rows = self._load_block_rows(asset_id)
            current_generation = int(asset.get("block_map_generation") or 1)
            superseded_generation: int | None = None
            if not _block_maps_equivalent(current_rows, blocks):
                # Versioned topology repair: preserve the superseded map before replacing
                # it, so locators minted against it stay resolvable or provably stale.
                archived_at = iso_now()
                archive_path = self.asset_block_map_archive_path(asset_id, current_generation)
                _json_write(archive_path, {
                    "generation": current_generation,
                    "archived_at": archived_at,
                    "reason": "repagination",
                    "replaced_by_words_per_page": int(words_per_page),
                    "page_count": len(asset.get("pages") or []),
                    "block_count": len(current_rows),
                    "blocks_sha256": _block_map_digest(current_rows),
                    "blocks": current_rows,
                    "pages": asset.get("pages") or [],
                })
                history = [
                    item for item in asset.get("block_map_history") or [] if isinstance(item, dict)
                ]
                history.append({
                    "generation": current_generation,
                    "archived_at": archived_at,
                    "archive": str(archive_path.relative_to(self.root)),
                    "words_per_page": int(words_per_page),
                    "block_count": len(current_rows),
                    "blocks_sha256": _block_map_digest(current_rows),
                })
                asset["block_map_history"] = history
                asset["block_map_generation"] = current_generation + 1
                superseded_generation = current_generation
            asset["pages"] = pages
            asset["page_count"] = len(pages)
            asset["block_count"] = len(blocks)
            asset["included_block_count"] = len(blocks)
            asset["excluded_block_count"] = 0
            tmp = self.asset_blocks_path(asset_id).with_suffix(".blocks.jsonl.tmp")
            with tmp.open("w", encoding="utf-8") as handle:
                for block in blocks:
                    handle.write(json.dumps(block, ensure_ascii=False) + "\n")
            _atomic_replace(tmp, self.asset_blocks_path(asset_id))
            _json_write(self.asset_meta_path(asset_id), asset)
        if superseded_generation is not None:
            self._mark_builds_source_map_stale(
                asset_id, superseded_generation, int(asset["block_map_generation"])
            )
        self._invalidate_asset_metadata_exemplars(asset_id)
        return asset

    def _mark_builds_source_map_stale(self, asset_id: str, previous_generation: int, current_generation: int) -> None:
        """Invalidate cached validation for builds whose locators named the superseded map.

        A cached validation verdict describes the block map that existed when it was
        computed. Repagination supersedes that map (R04), so the verdict may no longer
        license publication: every build on the asset receives an explicit stale-source-map
        validation marker. The next validation pass recomputes against the generation the
        build's locators were pinned to, and an unprovable pin reports stale locators
        instead of resolving them against the new map.
        """
        reason = (
            f"The asset's block map was repaginated (generation {previous_generation} -> "
            f"{current_generation}) after this build was created; its cached validation "
            "describes the superseded map. Revalidate the build before publication."
        )
        marker = {
            "valid": False,
            "source_valid": False,
            "metadata_valid": False,
            "source_reference_errors": [{"record_id": "", "field": "", "reason": reason}],
            "validation_issues": [{"code": "source_stale_map", "record_id": "", "field": "", "reason": reason}],
            "stale_source_map": {
                "previous_generation": previous_generation,
                "asset_block_map_generation": current_generation,
                "marked_at": iso_now(),
            },
        }
        offset = 0
        while True:
            listing = self.list_builds(offset=offset, limit=100, asset_id=asset_id)
            for item in listing["items"]:
                build_id = str(item["build_id"])
                try:
                    build = self._read_build_snapshot(build_id)
                except KeyError:
                    continue
                build["validation"] = json.loads(json.dumps(marker))
                self.save_build(build)
            offset += len(listing["items"])
            if offset >= listing["total"]:
                break

    def _invalidate_asset_metadata_exemplars(self, asset_id: str) -> None:
        offset = 0
        while True:
            listing = self.list_builds(offset=offset, limit=100, asset_id=asset_id)
            for build in listing["items"]:
                self.invalidate_metadata_exemplars(str(build["build_id"]))
            offset += len(listing["items"])
            if offset >= listing["total"]:
                break

    def store_source_scans(self, asset_id: str, scans: list[dict[str, Any]], *, source: str, warnings: list[str] | None = None) -> dict[str, Any]:
        """Save bounded provider scan images beside a text source. The transcription stays authoritative."""
        with self._lock:
            asset = self.get_asset(asset_id)
            folder = self.root / "assets" / f"{asset_id}.scans"
            folder.mkdir(parents=True, exist_ok=True)
            stored: list[dict[str, Any]] = []
            for index, scan in enumerate(scans, 1):
                data = scan.get("data")
                if not isinstance(data, (bytes, bytearray)) or not bytes(data).startswith(b"\xff\xd8"):
                    continue
                name = f"{index:04d}.jpg"
                (folder / name).write_bytes(bytes(data))
                stored.append({
                    "file": scan.get("file"),
                    "djvu_page": scan.get("djvu_page"),
                    "image": name,
                    "bytes": len(data),
                })
            labels = [page.get("printed_page_label") for page in asset.get("pages") or []]
            if stored and len(labels) == len(stored):
                for item, label in zip(stored, labels):
                    item["printed_page_label"] = label
            asset["scans"] = {
                "source": source,
                "count": len(stored),
                "pages": stored,
                "warnings": list(warnings or []),
            }
            _json_write(self.asset_meta_path(asset_id), asset)
            return asset

    def scan_image_path(self, asset_id: str, index: int) -> Path:
        asset = self.get_asset(asset_id)
        pages = (asset.get("scans") or {}).get("pages") or []
        if index < 1 or index > len(pages):
            raise KeyError(asset_id)
        name = str(pages[index - 1].get("image") or "")
        path = self.root / "assets" / f"{asset_id}.scans" / name
        if not path.is_file():
            raise KeyError(asset_id)
        return path

    def update_asset_language(self, asset_id: str, *, language: str | None, skipped: bool = False) -> dict[str, Any]:
        """Persist an explicit language decision without rewriting extracted source data."""
        with self._lock:
            asset = self.get_asset(asset_id)
            initial = dict(asset.get("initial_metadata") or {})
            provenance = dict(initial.get("field_provenance") or {})
            if skipped:
                initial.pop("language", None)
                initial["language_status"] = "confirmed_absent"
                provenance["language"] = {
                    "method": "human_review",
                    "confidence": 1.0,
                    "derivation": "human",
                    "status": "confirmed_absent",
                }
            else:
                assert language
                initial["language"] = language
                initial["language_status"] = "human_confirmed"
                provenance["language"] = {
                    "method": "human_review",
                    "confidence": 1.0,
                    "derivation": "human",
                    "status": "human_confirmed",
                }
            initial["field_provenance"] = provenance
            asset["initial_metadata"] = initial
            asset["metadata_revision"] = int(asset.get("metadata_revision") or 0) + 1
            asset["metadata_updated_at"] = iso_now()
            _json_write(self.asset_meta_path(asset_id), asset)
            return asset

    def update_asset_metadata(
        self,
        asset_id: str,
        *,
        metadata: dict[str, Any],
        skip_fields: list[str] | None = None,
    ) -> dict[str, Any]:
        """Persist explicit source metadata decisions without changing extracted source text."""
        from ..source.source_text import MANIFEST_FIELDS

        allowed = set(MANIFEST_FIELDS) | {"original_language", "document_is_translation"}
        unknown = (set(metadata) | set(skip_fields or [])) - allowed
        if unknown:
            raise ValueError("Unsupported source metadata field(s): " + ", ".join(sorted(unknown)))
        skipped = set(skip_fields or [])
        if skipped & set(metadata):
            raise ValueError("A source metadata field cannot be entered and skipped together.")
        with self._lock:
            asset = self.get_asset(asset_id)
            initial = dict(asset.get("initial_metadata") or {})
            provenance = dict(initial.get("field_provenance") or {})
            for field, value in metadata.items():
                if value in (None, "", []):
                    raise ValueError(f"Metadata field '{field}' needs a value or must be skipped.")
                if isinstance(value, str):
                    value = value.strip()
                    if not value:
                        raise ValueError(f"Metadata field '{field}' needs a value or must be skipped.")
                initial[field] = value
                provenance[field] = {
                    "method": "human_review",
                    "confidence": 1.0,
                    "derivation": "human",
                    "status": "human_confirmed",
                }
            for field in skipped:
                initial.pop(field, None)
                provenance[field] = {
                    "method": "human_review",
                    "confidence": 1.0,
                    "derivation": "human",
                    "status": "confirmed_absent",
                }
            initial["field_provenance"] = provenance
            asset["initial_metadata"] = initial
            asset["metadata_revision"] = int(asset.get("metadata_revision") or 0) + 1
            asset["metadata_updated_at"] = iso_now()
            _json_write(self.asset_meta_path(asset_id), asset)
            return asset

    def update_voice_assignments(
        self,
        asset_id: str,
        assignments: dict[str, str],
        *,
        reviewer: str = "",
    ) -> dict[str, Any]:
        """Review diarized voice identities without rewriting extracted blocks."""
        with self._lock:
            asset = self.get_asset(asset_id)
            if asset.get("media_kind") != "audio":
                raise ValueError("Voice assignments are available only for audio sources.")
            voices = list(dict.fromkeys(
                str(block.get("speaker") or "").strip()
                for block in self._load_block_rows(asset_id)
                if str(block.get("speaker") or "").strip()
            ))
            unknown = sorted(set(assignments) - set(voices))
            if unknown:
                raise ValueError("Unknown diarized voice(s): " + ", ".join(unknown))
            normalized: dict[str, dict[str, Any]] = {}
            previous = asset.get("voice_assignments")
            previous = previous if isinstance(previous, dict) else {}
            for voice_id in voices:
                name = str(assignments.get(voice_id) or "").strip()
                prior = previous.get(voice_id) if isinstance(previous.get(voice_id), dict) else {}
                normalized[voice_id] = {
                    "voice_id": voice_id,
                    "display_name": name,
                    "authority": "human" if name else "unassigned",
                    "reviewer": reviewer if name else "",
                    "updated_at": iso_now() if name != str(prior.get("display_name") or "") else prior.get("updated_at"),
                }
            asset["voice_assignments"] = normalized
            asset["voice_assignment_revision"] = int(asset.get("voice_assignment_revision") or 0) + 1
            asset["voice_assignments_updated_at"] = iso_now()
            _json_write(self.asset_meta_path(asset_id), asset)
            return asset

    def update_document_layout(self, asset_id: str, plan: dict[str, Any]) -> dict[str, Any]:
        """Persist reviewer-owned document structure and derive page metadata deterministically.

        The immutable physical PDF page remains the source coordinate. The layout plan may
        derive scholarly folios, main-text/bibliography regions, logical left/right pages,
        and alternating thread hints. These reviewer-owned facts outrank later LLM guesses.
        """
        with self._lock:
            from ..unit_policy import normalize_policy

            asset = self.get_asset(asset_id)
            if asset.get("media_kind", "pdf") not in {"pdf", "image"}:
                raise ValueError("Page layout is unavailable for this source format.")
            page_count = int(asset.get("page_count") or 0)
            layout = str(plan.get("page_layout") or "single")
            if layout not in {"single", "two_up"}:
                raise ValueError("page_layout must be single or two_up")
            order = str(plan.get("reading_order") or "left_to_right")
            if order not in {"left_to_right", "right_to_left"}:
                raise ValueError("reading_order must be left_to_right or right_to_left")
            main_pdf = int(plan["main_text_pdf_start"]) if plan.get("main_text_pdf_start") else None
            main_printed = int(plan["main_text_printed_start"]) if plan.get("main_text_printed_start") else None
            bib_pdf = int(plan["bibliography_pdf_start"]) if plan.get("bibliography_pdf_start") else None
            for value, name in ((main_pdf, "main_text_pdf_start"), (bib_pdf, "bibliography_pdf_start")):
                if value is not None and not 1 <= value <= max(1, page_count):
                    raise ValueError(f"{name} must be within the PDF page range")
            if main_pdf and bib_pdf and bib_pdf < main_pdf:
                raise ValueError("bibliography_pdf_start cannot precede main_text_pdf_start")
            slots = ["left", "right"] if order == "left_to_right" else ["right", "left"]
            first_slot = str(plan.get("main_text_slot") or slots[0])
            if first_slot not in {"left", "right"}:
                first_slot = slots[0]
            thread_mode = str(plan.get("thread_mode") or "continuous")
            valid_thread_modes = {"continuous", "odd_even", "even_odd", "left_right", "right_left"}
            if thread_mode not in valid_thread_modes:
                raise ValueError("Unsupported thread_mode")
            unit_policy = normalize_policy(plan.get("unit_policy"))
            from ..document_layout_regions import (
                apply_layout_regions,
                normalize_regions,
            )

            regions = normalize_regions(plan.get("layout_regions"), page_count)
            clean_plan = {
                "page_layout": layout, "reading_order": order,
                "main_text_pdf_start": main_pdf, "main_text_printed_start": main_printed,
                "main_text_slot": first_slot if layout == "two_up" else None,
                "bibliography_pdf_start": bib_pdf, "thread_mode": thread_mode,
                "thread_a_language": str(plan.get("thread_a_language") or "").strip() or None,
                "thread_b_language": str(plan.get("thread_b_language") or "").strip() or None,
                "unit_policy": unit_policy,
                "layout_regions": regions,
                "confirmed_by": "human", "updated_at": iso_now(),
            }
            pages = asset.get("pages") or []
            blocks = self.load_blocks(asset_id)
            page_lookup = {int(p.get("pdf_page") or 0): p for p in pages}
            # Reset prior derived structural fields while preserving extraction facts and manual labels.
            for page in pages:
                for key in ("logical_pages", "deterministic_region_type", "thread_ids"):
                    page.pop(key, None)
            for block in blocks:
                for key in ("logical_page_slot", "logical_printed_page_label", "deterministic_region_type", "document_thread", "thread_language", "layout_region_id", "layout_region_role", "layout_flow"):
                    block.pop(key, None)
            def printed_for(pdf_page: int, slot: str | None = None) -> int | None:
                if not (main_pdf and main_printed) or pdf_page < main_pdf:
                    return None
                if layout == "single":
                    return main_printed + (pdf_page-main_pdf)
                ordered = slots
                start_index = ordered.index(first_slot)
                absolute = (pdf_page-main_pdf)*2 + ordered.index(slot or ordered[0]) - start_index
                if absolute < 0:
                    return None
                return main_printed + absolute
            for pdf_page in range(1, page_count+1):
                page = page_lookup.get(pdf_page)
                if not page:
                    continue
                if bib_pdf and pdf_page >= bib_pdf:
                    region = "bibliography"
                elif main_pdf and pdf_page >= main_pdf:
                    region = "main_text"
                elif main_pdf:
                    region = "front_matter"
                else:
                    region = None
                if region:
                    page["deterministic_region_type"] = region
                logical = []
                for slot in (slots if layout == "two_up" else [None]):
                    number = printed_for(pdf_page, slot)
                    logical.append({"slot": slot or "full", "printed_page_label": str(number) if number else None})
                page["logical_pages"] = logical
                thread_ids = []
                if thread_mode in {"odd_even", "even_odd"}:
                    a_is_odd = thread_mode == "odd_even"
                    thread_ids = ["thread_a" if (pdf_page % 2 == 1) == a_is_odd else "thread_b"]
                elif thread_mode in {"left_right", "right_left"}:
                    a_slot = "left" if thread_mode == "left_right" else "right"
                    thread_ids = ["thread_a" if (slot or "full") == a_slot else "thread_b" for slot in (slots if layout == "two_up" else [None])]
                elif thread_mode == "continuous":
                    thread_ids = ["thread_a"]
                page["thread_ids"] = thread_ids
                # A deterministic generated label is intentionally lower priority than a human override.
                generated = logical[0].get("printed_page_label") if len(logical) == 1 else None
                if generated and page.get("printed_page_label_source") != "human_override":
                    page["printed_page_label"] = generated
                    page["printed_page_label_source"] = "document_layout_rule"
            # Bind block-side/thread metadata by physical geometry for two-up documents.
            for block in blocks:
                pdf_page = int(block.get("page") or 0)
                page = page_lookup.get(pdf_page) or {}
                region = page.get("deterministic_region_type")
                if region:
                    block["deterministic_region_type"] = region
                slot = None
                if layout == "two_up":
                    bbox = block.get("bbox") or [0,0,0,0]
                    width = float(page.get("width") or 0)
                    center = (float(bbox[0])+float(bbox[2]))/2 if len(bbox) >= 4 else 0
                    slot = "left" if not width or center < width/2 else "right"
                    block["logical_page_slot"] = slot
                    logical_label = printed_for(pdf_page, slot)
                    if logical_label:
                        block["logical_printed_page_label"] = str(logical_label)
                        block["printed_page_label"] = str(logical_label)
                        block["printed_page_label_source"] = "document_layout_rule"
                elif page.get("printed_page_label_source") == "document_layout_rule":
                    block["printed_page_label"] = page.get("printed_page_label")
                    block["printed_page_label_source"] = "document_layout_rule"
                thread = "thread_a"
                if thread_mode in {"odd_even", "even_odd"}:
                    a_is_odd = thread_mode == "odd_even"
                    thread = "thread_a" if (pdf_page % 2 == 1) == a_is_odd else "thread_b"
                elif thread_mode in {"left_right", "right_left"}:
                    a_slot = "left" if thread_mode == "left_right" else "right"
                    thread = "thread_a" if (slot or "full") == a_slot else "thread_b"
                block["document_thread"] = thread
                language = clean_plan.get("thread_a_language" if thread == "thread_a" else "thread_b_language")
                if language:
                    block["thread_language"] = language
            if regions:
                apply_layout_regions(blocks, pages, regions)
            tmp = self.asset_blocks_path(asset_id).with_suffix(".blocks.jsonl.tmp")
            with tmp.open("w", encoding="utf-8") as handle:
                for block in blocks:
                    handle.write(json.dumps(block, ensure_ascii=False) + "\n")
            _atomic_replace(tmp, self.asset_blocks_path(asset_id))
            asset["pages"] = pages
            asset["unit_policy"] = unit_policy
            asset["document_layout"] = clean_plan
            asset["document_layout_revision"] = int(asset.get("document_layout_revision") or 0) + 1
            _json_write(self.asset_meta_path(asset_id), asset)
            return asset

    def build_path(self, build_id: str) -> Path:
        return self.root / "builds" / build_id / "build.json"

    def build_records_path(self, build_id: str) -> Path:
        return self.root / "builds" / build_id / "records.jsonl"

    def build_records_db_path(self, build_id: str) -> Path:
        return self.root / "builds" / build_id / "records.sqlite3"

    def build_source_units_path(self, build_id: str) -> Path:
        return self.root / "builds" / build_id / "source_units.jsonl"

    def _set_source_units_projection_state(self, build_id: str, *, dirty: bool) -> None:
        build_path = self.build_path(build_id)
        build = _json_read(build_path)
        if not isinstance(build, dict):
            raise KeyError(build_id)
        state = dict(build.get("source_unit_projection") or {})
        revision = int(state.get("revision") or 0) + (1 if dirty else 0)
        build["source_unit_projection"] = {
            "revision": revision,
            "dirty": dirty,
            "updated_at": iso_now(),
        }
        _json_write(build_path, build)

    def source_unit_projection_dirty(self, build_id: str) -> bool:
        build = self.get_build(build_id)
        return bool((build.get("source_unit_projection") or {}).get("dirty"))

    def _source_units_for_build(
        self, build: dict[str, Any], rows: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Normalize unit rows against the extraction map the build's locators name.

        Resolution is generation-aware: a build's units merge only with blocks from the
        asset generation they were minted against, which repagination preserves. When the
        pinned map cannot be proven, units are returned flagged ``stale_source_map``
        instead of being merged with a map that means different text under the same IDs.
        """
        blocks, state = self._resolve_build_block_map(build)
        from .corpus_record_restructure import normalize_source_units

        proven = bool(state["proven"])
        pinned = state["pinned_generation"]
        return normalize_source_units(
            rows,
            blocks,
            source_document_id=str(build["asset_id"]),
            block_map_generation=(
                None if not proven
                else (pinned if pinned is not None else state["current_generation"])
            ),
            stale_source_map=not proven,
        )

    def load_source_units(self, build_id: str) -> list[dict[str, Any]]:
        """Load authoritative source units, resolved against the build's pinned block map.

        The load is read-only: normalizing on read never persists. Materializing units
        into the build's store is an explicit :meth:`save_source_units` operation, which
        keeps read-only normalization separate from intentional versioned repair (R04).
        """
        build = self.get_build(build_id)
        path = self.build_source_units_path(build_id)
        rows: list[dict[str, Any]] = []
        if path.exists():
            with path.open("r", encoding="utf-8") as handle:
                rows = [json.loads(line) for line in handle if line.strip()]
        return self._source_units_for_build(build, rows)

    def source_units_for_validation(self, build_id: str) -> list[dict[str, Any]] | None:
        """Read an existing SourceUnit topology without migrating legacy builds.

        Validation callbacks may run optimistically while review writes commit.
        Creating an in-memory SourceUnit migration for a legacy build changes the
        candidate Record payload by adding source_unit_ids/source_extracted_text,
        which creates artificial reconciliation conflicts and can overwrite a
        concurrent review candidate. Only builds with an explicit SourceUnit store
        use SourceUnit-aware validation; older builds stay on source_block_ids until
        an explicit structural/migration operation creates that store.

        A missing store returns ``None`` (the legacy source_block_ids path). A store
        that is present — even if empty — is normalized instead: ``normalize_source_units``
        synthesizes a compatibility unit per block, so an empty store still resolves to
        units rather than falling back silently while its records claim unit ids.

        For builds that do have a unit store, resolution is generation-aware: units are
        normalized against the block-map generation the build's locators were minted
        against, and an unprovable map flags them ``stale_source_map`` rather than
        merging them with incompatible new block IDs (R04).
        """
        build = self.get_build(build_id)
        path = self.build_source_units_path(build_id)
        if not path.exists():
            return None
        with path.open("r", encoding="utf-8") as handle:
            rows = [json.loads(line) for line in handle if line.strip()]
        return self._source_units_for_build(build, rows)

    def normalize_source_units(self, build_id: str) -> list[dict[str, Any]]:
        """Public migration helper for builds created before source units existed."""
        return self.load_source_units(build_id)

    def load_active_source_units(self, build_id: str) -> list[dict[str, Any]]:
        return [unit for unit in self.load_source_units(build_id) if unit.get("active")]

    def save_source_units(self, build_id: str, units: list[dict[str, Any]]) -> None:
        """Persist canonical source-unit rows; vectors remain a derived projection."""
        self.get_build(build_id)
        path = self.build_source_units_path(build_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self._set_source_units_projection_state(build_id, dirty=True)
            fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
            tmp = Path(tmp_name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    for unit in units:
                        handle.write(json.dumps(unit, ensure_ascii=False) + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                _atomic_replace(tmp, path)
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    def _set_records_projection_state(self, build_id: str, *, dirty: bool) -> None:
        build_path = self.build_path(build_id)
        build = _json_read(build_path)
        if not isinstance(build, dict):
            raise KeyError(build_id)
        state = dict(build.get("records_projection") or {})
        revision = int(state.get("revision") or 0) + (1 if dirty else 0)
        build["records_projection"] = {
            "revision": revision,
            "dirty": dirty,
            "updated_at": iso_now(),
        }
        _json_write(build_path, build)

    def records_projection_dirty(self, build_id: str) -> bool:
        build = self.get_build(build_id)
        return bool((build.get("records_projection") or {}).get("dirty"))

    @contextmanager
    def _records_db(self, build_id: str) -> Iterator[sqlite3.Connection]:
        """Open the SQLite adapter and translate native contention at its boundary."""

        path = self.build_records_db_path(build_id)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path, timeout=30)
        try:
            # Corpus Builder performs frequent short canonical writes while review,
            # enrichment checkpoints, and derived projections can hold coherent read
            # snapshots. WAL lets those readers coexist with the single SQLite writer
            # instead of turning an ordinary enrichment checkpoint into a 30-second
            # lock failure. Keep an explicit busy timeout as protection against true
            # writer/writer contention across repository instances or processes.
            connection.execute("PRAGMA busy_timeout=30000")
            stat = path.stat()
            identity = (stat.st_dev, stat.st_ino, int(connection.execute("PRAGMA schema_version").fetchone()[0]))
            if self._initialized_record_databases.get(build_id) != identity:
                with self._lock:
                    stat = path.stat()
                    identity = (stat.st_dev, stat.st_ino, int(connection.execute("PRAGMA schema_version").fetchone()[0]))
                    if self._initialized_record_databases.get(build_id) != identity:
                        self._initialize_records_db(connection)
                    identity = (stat.st_dev, stat.st_ino, int(connection.execute("PRAGMA schema_version").fetchone()[0]))
                    self._initialized_record_databases[build_id] = identity
                    if len(self._initialized_record_databases) > 64:
                        del self._initialized_record_databases[next(iter(self._initialized_record_databases))]
            with connection:
                yield connection
        except sqlite3.OperationalError as exc:
            if _is_sqlite_lock_error(exc):
                raise PersistenceBusyError("Canonical Record storage is temporarily busy.") from exc
            raise
        finally:
            connection.close()

    def _initialize_records_db(self, connection: sqlite3.Connection) -> None:
        # Journal mode is persistent on the database file. Set it only at the
        # coordinated initialization boundary rather than on every warm read.
        # Existing build databases are initialized again after an API restart,
        # so they migrate to WAL without a separate schema migration.
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS corpus_records (
                record_id TEXT PRIMARY KEY,
                ordinal INTEGER NOT NULL,
                payload TEXT NOT NULL
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_corpus_records_ordinal "
            "ON corpus_records (ordinal)"
        )
        corpus_queue_projection.initialize(connection)
        corpus_document_context.initialize(connection)
        metadata_exemplar_journal.initialize(connection)
        connection.commit()

    @contextmanager
    def _review_read_db(self, build_id: str) -> Iterator[tuple[sqlite3.Connection, MetadataSchema | None, bytes]]:
        self._read_build_snapshot(build_id)
        path = self.build_records_db_path(build_id)
        with self._record_bootstrap_guard:
            bootstrap_in_progress = build_id in self._record_bootstrapping
        if not path.exists() or bootstrap_in_progress:
            with self._lock:
                self._bootstrap_records_db(build_id)
        for _attempt in range(3):
            with self._records_db(build_id) as connection:
                schema = self._record_schema(build_id, build_snapshot=self._read_build_snapshot(build_id))
                signature = self._schema_signature(schema)
                identity = self._review_projection_schema_identity(schema)
                connection.execute("BEGIN")
                meta = connection.execute(
                    "SELECT contract,schema_identity FROM review_projection_meta WHERE id=1"
                ).fetchone()
                document = connection.execute(
                    "SELECT contract FROM document_context_state WHERE id=1"
                ).fetchone()
                dirty = connection.execute("SELECT 1 FROM review_projection_dirty LIMIT 1").fetchone()
                if (
                    meta == (corpus_queue_projection.CONTRACT, identity)
                    and document == (corpus_document_context.CONTRACT,)
                    and dirty is None
                ):
                    yield connection, schema, signature
                    return
                connection.rollback()
                with self._lock:
                    connection.execute("BEGIN IMMEDIATE")
                    self._ensure_review_projection(connection, build_id)
                    connection.commit()
        raise RuntimeError("Review projection changed repeatedly during read preparation.")

    def _bootstrap_records_db(self, build_id: str) -> None:
        with self._record_bootstrap_guard:
            self._record_bootstrapping.add(build_id)
        try:
            if self.build_records_db_path(build_id).exists():
                return
            records_path = self.build_records_path(build_id)
            records: list[dict[str, Any]] = []
            if records_path.exists():
                with records_path.open("r", encoding="utf-8") as handle:
                    records = [
                        _migrate_status_vocabulary(json.loads(line))
                        for line in handle
                        if line.strip()
                    ]
            with self._records_db(build_id) as connection:
                connection.executemany(
                    "INSERT OR REPLACE INTO corpus_records(record_id, ordinal, payload) VALUES (?, ?, ?)",
                    [
                        (
                            str(record.get("record_id") or ""),
                            ordinal,
                            json.dumps(record, ensure_ascii=False),
                        )
                        for ordinal, record in enumerate(records)
                        if record.get("record_id")
                    ],
                )
                self._ensure_review_projection(connection, build_id, rebuild=True)
                connection.commit()
        finally:
            with self._record_bootstrap_guard:
                self._record_bootstrapping.discard(build_id)

    def build_checkpoint_path(self, build_id: str, name: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name or "checkpoint"))
        return self.root / "builds" / build_id / "checkpoints" / f"{safe}.json"

    def save_checkpoint(self, build_id: str, name: str, payload: Any) -> None:
        # Order: repository then checkpoint. Never reacquire repository while
        # holding checkpoint admission. Canonical Record writers are unchanged.
        self.commit_checkpoint(build_id, name, lambda: payload)

    def commit_checkpoint(self, build_id: str, name: str, mutate: Callable[[], Any]) -> None:
        """Write a checkpoint whose payload is produced inside the same lock as the write.

        ``mutate`` runs under the per-build checkpoint lock that also guards the
        file write, so a caller that mutates shared in-memory state and serializes
        it does both atomically with respect to other committers. Boundary-decision
        workers use this: the decisions dict is shared by every chunk future of a
        pass, and without the pairing one worker's serialization could iterate the
        dict while another inserts a key ("dictionary changed size during
        iteration"), losing the first worker's committed-looking work.

        Lock order matches ``save_checkpoint``: repository, then checkpoint. The
        caller's mutation must not block on anything that needs those locks.
        """
        with self._lock:
            self._read_build_snapshot(build_id)
            lock = self._checkpoint_locks.setdefault(build_id, threading.RLock())
            lock.acquire()
        try:
            payload = mutate()
            _json_write(self.build_checkpoint_path(build_id, name), payload)
            if name == "document_intelligence":
                system_store.mark_semantic_map_dirty(build_id, reason="document_intelligence_checkpoint")
        finally:
            lock.release()

    def load_checkpoint(self, build_id: str, name: str, default: Any = None) -> Any:
        self.get_build(build_id)
        payload = _json_read(self.build_checkpoint_path(build_id, name), default)
        return _migrate_status_vocabulary(payload) if payload is not default else payload

    def llm_trace_journal_path(self, build_id: str) -> Path:
        return self.root / "builds" / build_id / "checkpoints" / "llm_trace.jsonl"

    def llm_trace_journal_exists(self, build_id: str) -> bool:
        return self.llm_trace_journal_path(build_id).exists()

    def append_llm_trace_event(self, build_id: str, event: dict[str, Any]) -> int:
        """Append one diagnostic trace event as a single JSON line; return the file's byte growth.

        The trace is build-local administrator diagnostics, not canonical scholarly state.
        Each event is one append to a file opened in append mode, serialized by the caller
        (the build lifecycle's manager lock), so no whole-file read-modify-write is needed
        per event. The line is flushed so subsequent readers see it; a power loss may lose
        the trace tail.

        A crash mid-append can leave the file ending in a partial line with no newline.
        Appending straight onto that tail would merge the damaged fragment with the new
        event into one physical line, and the reader would discard both. So before writing,
        the append checks the final byte (a one-byte read of the file end, so appends stay
        O(1)) and, when the tail is unterminated, first writes a single newline that
        terminates it. A tail that was a complete event missing only its newline is thereby
        preserved; a genuinely truncated tail — including one cut mid-UTF-8 sequence — stays
        malformed and the reader skips it. The returned byte count covers the repair byte,
        so callers' size accounting stays exact. Compaction, when the caps force one,
        rewrites the file atomically.
        """
        path = self.llm_trace_journal_path(build_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
        data = line.encode("utf-8")
        repaired = 0
        with path.open("ab+") as handle:
            size = handle.seek(0, os.SEEK_END)
            if size:
                handle.seek(size - 1)
                # A serialized JSON line contains no raw newline except its terminator
                # (the writer escapes control characters), so an unterminated tail is
                # always the single damaged final line — there is nothing earlier to
                # inspect or preserve beyond leaving those bytes untouched.
                if handle.read(1) != b"\n":
                    repaired = 1
                    handle.write(b"\n")
            handle.write(data)
            handle.flush()
        return len(data) + repaired

    def read_llm_trace_journal(self, build_id: str) -> list[dict[str, Any]]:
        """Read journal events in append order; a torn final line is ignored.

        The framing delimiter is the newline character and nothing else. ``str.splitlines``
        must not be used here: it also splits on U+2028, U+2029, and U+0085, which the
        writer emits literally inside JSON strings (``ensure_ascii=False``). DerridAI
        processes multilingual material, so those characters are realistic content;
        splitting on them would shred one valid event into unparseable fragments.
        """
        path = self.llm_trace_journal_path(build_id)
        if not path.exists():
            return []
        events: list[dict[str, Any]] = []
        text = path.read_text(encoding="utf-8", errors="replace")
        for line in text.split("\n"):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                # A crash mid-append can leave a partial final line. Everything before it
                # is intact; the diagnostic tail is expendable by contract.
                continue
            if isinstance(event, dict):
                events.append(event)
        return events

    def compact_llm_trace_journal(self, build_id: str, keep: list[dict[str, Any]]) -> None:
        """Atomically rewrite the journal, keeping exactly `keep` events in order."""
        path = self.llm_trace_journal_path(build_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                for event in keep:
                    handle.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            _atomic_replace(tmp, path)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


    def create_build(self, payload: dict[str, Any]) -> dict[str, Any]:
        build_id = f"build-{uuid.uuid4().hex[:16]}"
        now = iso_now()
        build = {
            "build_id": build_id,
            "status": "queued",
            "stage": "queued",
            "progress": 0.0,
            "created_at": now,
            "started_at": None,
            "finished_at": None,
            "record_count": 0,
            "needs_review_count": 0,
            "accepted_count": 0,
            "validation": None,
            "publication": None,
            "publication_status": "unpublished",
            "error": None,
            **payload,
        }
        # Pin the asset's block-map generation the build's locators are minted against.
        # A later repagination supersedes the map but preserves it, so these locators
        # stay resolvable through the pinned generation — or provably stale (R04).
        asset_id = str(payload.get("asset_id") or "")
        if asset_id and "block_map_generation" not in build:
            meta = _json_read(self.asset_meta_path(asset_id))
            if isinstance(meta, dict):
                build["block_map_generation"] = int(meta.get("block_map_generation") or 1)
        _json_write(self.build_path(build_id), build)
        return build

    _SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")

    def delete_build_files(self, build_id: str) -> None:
        """Remove a build's whole workspace (records, checkpoints, history). Publications are separate files."""
        if not self._SAFE_ID.match(build_id):
            raise KeyError(build_id)
        target = self.root / "builds" / build_id
        with self._lock:
            lock = self._checkpoint_locks.setdefault(build_id, threading.RLock())
            with lock:
                if not target.is_dir():
                    raise KeyError(build_id)
                shutil.rmtree(target)
                self._invalidate_review_records_cache(build_id)

    def delete_asset_files(self, asset_id: str) -> None:
        """Remove a source asset's metadata, extracted blocks and stored bytes."""
        with self._lock:
            if not self._SAFE_ID.match(asset_id) or not self.asset_meta_path(asset_id).exists():
                raise KeyError(asset_id)
            for path in (self.root / "assets").glob(f"{asset_id}.*"):
                if path.is_file():
                    path.unlink()

    def save_build(self, build: dict[str, Any]) -> None:
        build_id = str(build["build_id"])
        with self._lock:
            previous = _json_read(self.build_path(build_id), {})
            dependencies = ("schema", "asset_id", "source_document_id", "editorial_memory_reset_at", "manifest")
            changed = bool(previous) and any(previous.get(key) != build.get(key) for key in dependencies)
            if changed:
                self.invalidate_metadata_exemplars(build_id, schedule=False)
            _json_write(self.build_path(build_id), build)
        if changed:
            self._notify_metadata_projection(build_id)
        # Realtime clients learn that the durable build changed; they still read
        # the build itself through REST.
        note_corpus_build(_operation_from_build(build))

    def _record_schema(
        self, build_id: str, *, build_snapshot: dict[str, Any] | None = None,
    ) -> MetadataSchema | None:
        # Schema lookup needs one atomic JSON snapshot, not a writer reservation.
        build = build_snapshot if build_snapshot is not None else self._read_build_snapshot(build_id)
        raw_schema = build.get("schema") if isinstance(build, dict) else None
        if not isinstance(raw_schema, dict):
            return None
        try:
            return MetadataSchema.model_validate(raw_schema)
        except ValidationError:
            return None

    def get_build(self, build_id: str) -> dict[str, Any]:
        with self._lock:
            return self._read_build_snapshot(build_id)

    def _read_build_snapshot(self, build_id: str) -> dict[str, Any]:
        # Build summaries are atomically replaced; one read retains one complete snapshot.
        build = _json_read(self.build_path(build_id))
        if not isinstance(build, dict):
            raise KeyError(build_id)
        return _migrate_status_vocabulary(build)

    def list_builds(self, *, offset: int = 0, limit: int = 50, asset_id: str | None = None) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        for path in (self.root / "builds").glob("build-*/build.json"):
            with self._lock:
                build = _json_read(path)
            if isinstance(build, dict) and (not asset_id or build.get("asset_id") == asset_id):
                items.append(_migrate_status_vocabulary(build))
        items.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
        total = len(items)
        return {"items": items[offset:offset + limit], "total": total, "offset": offset, "limit": limit}

    def _invalidate_review_records_cache(self, build_id: str) -> None:
        with self._lock:
            self._review_records_cache.pop(str(build_id), None)

    def _records_snapshot_signature(self, build_id: str) -> tuple[int, int]:
        """Cheap cross-process identity for the interactive SQLite record store."""
        try:
            stat = self.build_records_db_path(build_id).stat()
        except OSError:
            return (0, 0)
        return (int(stat.st_mtime_ns), int(stat.st_size))

    @staticmethod
    def _schema_signature(schema: MetadataSchema | None) -> bytes:
        if schema is None:
            return b""
        try:
            names = "\x1f".join(sorted(str(name) for name in schema.field_names()))
        except AttributeError:
            names = ""
        return hashlib.blake2b(names.encode("utf-8"), digest_size=8).digest()

    @staticmethod
    def _payload_digest(payload: str) -> bytes:
        return hashlib.blake2b(payload.encode("utf-8"), digest_size=16).digest()

    def _remember_fixed_point(self, payload: str, signature: bytes) -> None:
        if len(self._migration_fixed_points) > 400_000:
            self._migration_fixed_points.clear()
        self._migration_fixed_points.add((self._payload_digest(payload), signature))

    def _decode_migrated(
        self, payload: str, schema: MetadataSchema | None, signature: bytes,
    ) -> dict[str, Any]:
        """Decode a stored payload, migrating only when it is not already known to be migrated."""
        record = json.loads(payload)
        if (self._payload_digest(payload), signature) in self._migration_fixed_points:
            return record
        migrated = migrate_record_assertions(_migrate_status_vocabulary(record), schema)
        # A stored form is a fixed point only when migration leaves it
        # unchanged. A payload that needed migration must never be returned
        # unmigrated on a later read: cold and warm reads of one payload have
        # to agree (finding R18). It is therefore re-migrated on every read —
        # migration is idempotent — and its (unmigrated) bytes, as well as the
        # migrated form's fresh timestamps, are deliberately not memoized.
        # The normal write path persists the migrated form, whose digest was
        # memoized at write time, so ordinary reads still skip migration.
        if json.dumps(migrated, ensure_ascii=False) == payload:
            self._remember_fixed_point(payload, signature)
        return migrated

    def _encode_migrated(
        self, record: dict[str, Any], schema: MetadataSchema | None, signature: bytes,
    ) -> tuple[dict[str, Any], str]:
        """Migrate a record for storage unless its serialized form is already a known fixed point."""
        if "queue_state_version" in record:
            record = dict(record)
            record.pop("queue_state_version")
        payload = json.dumps(record, ensure_ascii=False)
        if (self._payload_digest(payload), signature) in self._migration_fixed_points:
            return record, payload
        migrated = migrate_record_assertions(_migrate_status_vocabulary(record), schema)
        migrated_payload = json.dumps(migrated, ensure_ascii=False)
        self._remember_fixed_point(migrated_payload, signature)
        return migrated, migrated_payload

    def _bump_record_write_tokens(self, build_id: str, record_ids: Iterable[str]) -> None:
        """Count committed payload writes per Record. The caller holds _lock.

        Every committed write of a Record's payload raises its counter, whether
        the write touched content consumers of the payload read or not; the
        counter is a change signal, not a content summary.
        """
        tokens = self._record_write_tokens.setdefault(build_id, {})
        for record_id in record_ids:
            if record_id:
                tokens[record_id] = tokens.get(record_id, 0) + 1

    def record_write_tokens(self, build_id: str) -> dict[str, int]:
        """Snapshot of the per-Record payload-write counters, under the repository lock.

        A consumer that reuses per-Record derivations brackets its Rows load
        with two snapshots, taken BEFORE and AFTER the load: counters only
        move forward, so a Record equal in both was not written during the
        load and a derivation validated against the counter may be reused,
        while one that moved has ambiguous content and must be recomputed.
        Records absent from the snapshot read as zero and behave the same way.
        """
        with self._lock:
            return dict(self._record_write_tokens.get(build_id) or {})

    def invalidate_record_write_tokens(self) -> None:
        """Forget every per-Record write counter.

        Used when the corpus tree is replaced outside the repository's own
        write path — an administrative restore, for example. The counters
        then describe content that no longer exists, and keeping them would
        let cached derivations validated against them be reused for restored
        content. Clearing them only ever forces recomputation.
        """
        with self._lock:
            self._record_write_tokens.clear()

    def save_records(self, build_id: str, records: list[dict[str, Any]]) -> None:
        """Atomically persist the record store.

        The repository lock serializes writers in this process; the unique temp
        file prevents two writers from ever sharing/truncating the same staging
        file. This is critical while progressive review and metadata checkpoints
        are both active.
        """
        # Reject duplicate keys before anything is written: one Record key may
        # identify exactly one Record, and a wholesale write that carries the
        # same key twice would otherwise replace the JSONL file before the
        # database rejects the collision.
        seen_record_ids: set[str] = set()
        for record in records:
            record_id = str(record.get("record_id") or "")
            if record_id and record_id in seen_record_ids:
                raise ValueError(
                    f"Duplicate record_id {record_id!r} in the saved record set."
                )
            if record_id:
                seen_record_ids.add(record_id)
        schema = self._record_schema(build_id)
        signature = self._schema_signature(schema)
        encoded = [self._encode_migrated(record, schema, signature) for record in records]
        records = [record for record, _payload in encoded]
        payloads = [payload for _record, payload in encoded]
        path = self.build_records_path(build_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self._set_records_projection_state(build_id, dirty=True)
            fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
            tmp = Path(tmp_name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    for payload in payloads:
                        handle.write(payload + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                _atomic_replace(tmp, path)
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    # Safe: best-effort temp-file cleanup; see _json_write.
                    pass
            with self._records_db(build_id) as connection:
                if not connection.in_transaction:
                    connection.execute("BEGIN IMMEDIATE")
                metadata_exemplar_journal.invalidate(connection)
                connection.execute("DELETE FROM corpus_records")
                connection.executemany(
                    "INSERT INTO corpus_records(record_id, ordinal, payload) VALUES (?, ?, ?)",
                    [
                        (
                            str(record.get("record_id") or ""),
                            ordinal,
                            payload,
                        )
                        for ordinal, (record, payload) in enumerate(zip(records, payloads))
                        if record.get("record_id")
                    ],
                )
                self._ensure_review_projection(connection, build_id, rebuild=True)
                connection.commit()
            self._bump_record_write_tokens(
                build_id, (str(record.get("record_id") or "") for record in records)
            )
            self._set_records_projection_state(build_id, dirty=False)
            self._invalidate_review_records_cache(build_id)
        # Semantic maps are System Data. Invalidate by generation in O(1);
        # rebuilding is deferred until a map is actually requested.
        system_store.mark_semantic_map_dirty(build_id, reason="records_saved")
        self._notify_metadata_projection(build_id)

    def update_record(
        self, build_id: str, record: dict[str, Any], *, expected_queue_version: int | None = None,
    ) -> dict[str, Any]:
        """Persist one validated record without rebuilding the whole JSONL file.

        The SQLite index is authoritative for interactive reads. JSONL is a
        publication projection and is marked dirty until an explicit projection
        refresh completes, so a process crash cannot make divergence invisible.
        Return the committed payload with its transaction's operational version;
        later notifications or writes cannot certify this payload as newer state.
        """
        if "queue_state_version" in record:
            record = dict(record)
            record.pop("queue_state_version")
        record = migrate_record_assertions(
            _migrate_status_vocabulary(record),
            self._record_schema(build_id),
        )
        record_id = str(record.get("record_id") or "")
        if not record_id:
            raise ValueError("A record ID is required.")
        payload = json.dumps(record, ensure_ascii=False)
        with self._lock:
            self._bootstrap_records_db(build_id)
            with self._records_db(build_id) as connection:
                connection.execute("BEGIN IMMEDIATE")
                self._ensure_review_projection(connection, build_id)
                row = connection.execute(
                    "SELECT ordinal, payload FROM corpus_records WHERE record_id = ?",
                    (record_id,),
                ).fetchone()
                if row is None:
                    raise KeyError(record_id)
                # A stored Record key belongs to one source document. An update
                # claiming a different document is a divergent upsert: another
                # Record's identity, not an edit. Refuse it before any mutation.
                incoming_scope = str(record.get("source_document_id") or "").strip()
                stored_scope = ""
                try:
                    stored_payload = json.loads(str(row[1]))
                except (TypeError, ValueError):
                    stored_payload = {}
                if isinstance(stored_payload, dict):
                    stored_scope = str(stored_payload.get("source_document_id") or "").strip()
                if incoming_scope and stored_scope and incoming_scope != stored_scope:
                    raise ValueError(
                        f"Record {record_id} is stored under source document "
                        f"{stored_scope!r}; the update claims {incoming_scope!r}. "
                        "Divergent upserts are rejected so one document cannot "
                        "replace another's Record."
                    )
                if expected_queue_version is not None:
                    version = connection.execute(
                        "SELECT state_version FROM review_queue_rows WHERE record_id=?", (record_id,),
                    ).fetchone()
                    if version is None or int(version[0]) != expected_queue_version:
                        raise RecordStateConflict("Record changed during preparation; retry the merge against current state.")
                self._set_records_projection_state(build_id, dirty=True)
                connection.execute(
                    "UPDATE corpus_records SET payload = ? WHERE record_id = ?",
                    (payload, record_id),
                )
                corpus_document_context.ensure(connection)
                corpus_queue_projection.update_rows(
                    connection,
                    [(int(row[0]), record)],
                    schema=self._record_schema(build_id),
                )
                version = connection.execute(
                    "SELECT state_version FROM review_queue_rows WHERE record_id=?", (record_id,),
                ).fetchone()
                if version is None:
                    raise RuntimeError("Committed Record requires a matching review queue row.")
                state_version = int(version[0])
                connection.commit()
            self._bump_record_write_tokens(build_id, [record_id])
            self._remember_fixed_point(payload, self._schema_signature(self._record_schema(build_id)))
            self._invalidate_review_records_cache(build_id)
        # Committed single-record write (not a per-batch build write): readers may hold stale text.
        note_resource_changed("corpus_records")
        system_store.mark_semantic_map_dirty(build_id, reason=f"record_updated:{record_id}")
        self._notify_metadata_projection(build_id)
        return {**record, "queue_state_version": state_version}

    def _notify_metadata_projection(self, build_id: str) -> None:
        callback = self._metadata_projection_callback
        if callback is not None:
            callback(build_id)

    def reconcile_records(
        self, build_id: str, reconcile: Callable[[list[dict[str, Any]]], None], *,
        record_ids: list[str] | None = None, optimistic: bool = False,
        coordination_lock: AbstractContextManager[Any] | None = None,
        is_current: Callable[[], bool] | None = None,
        on_commit: Callable[[], None] | None = None,
    ) -> list[dict[str, Any]]:
        """Reconcile current rows, atomically committing only changed payloads.

        The callback must not call a provider or write other durable state. Optimistic
        callbacks run outside locks and may be retried. An optional reusable
        coordination lock guards capture/commit, including a current-state check
        and post-commit handoff; it is always acquired before the repository lock.
        """
        if optimistic:
            return self._reconcile_records_optimistic(
                build_id, reconcile, record_ids=record_ids, coordination_lock=coordination_lock,
                is_current=is_current, on_commit=on_commit,
            )
        if coordination_lock is not None or is_current is not None or on_commit is not None:
            raise ValueError("Coordination hooks require optimistic reconciliation.")
        schema = self._record_schema(build_id)
        signature = self._schema_signature(schema)
        changed: list[tuple[int, dict[str, Any], str]] = []
        with self._lock:
            self._bootstrap_records_db(build_id)
            with self._records_db(build_id) as connection:
                connection.execute("BEGIN IMMEDIATE")
                self._ensure_review_projection(connection, build_id)
                if record_ids is None:
                    rows = connection.execute(
                        "SELECT record_id, ordinal, payload FROM corpus_records ORDER BY ordinal"
                    ).fetchall()
                else:
                    rows = [
                        row for record_id in dict.fromkeys(record_ids)
                        if (row := connection.execute(
                            "SELECT record_id, ordinal, payload FROM corpus_records WHERE record_id=?",
                            (record_id,),
                        ).fetchone()) is not None
                    ]
                records = [self._decode_migrated(str(row[2]), schema, signature) for row in rows]
                before = json.loads(json.dumps(records))
                reconcile(records)
                if [record.get("record_id") for record in records] != [row[0] for row in rows]:
                    raise ValueError("Reconciliation cannot change Record identities or topology.")
                for row, original, record in zip(rows, before, records):
                    if record != original:
                        migrated, payload = self._encode_migrated(record, schema, signature)
                        changed.append((int(row[1]), migrated, payload))
                self._write_reconciled_rows(connection, build_id, changed)
                connection.commit()
            if changed:
                self._invalidate_review_records_cache(build_id)
        if changed:
            note_resource_changed("corpus_records")
            system_store.mark_semantic_map_dirty(build_id, reason="records_reconciled")
            self._notify_metadata_projection(build_id)
        return records

    def _write_reconciled_rows(
        self, connection: sqlite3.Connection, build_id: str,
        changed: list[tuple[int, dict[str, Any], str]],
    ) -> None:
        if not changed:
            return
        self._set_records_projection_state(build_id, dirty=True)
        connection.executemany(
            "UPDATE corpus_records SET payload=? WHERE record_id=?",
            [(payload, str(record["record_id"])) for _ordinal, record, payload in changed],
        )
        corpus_document_context.ensure(connection)
        corpus_queue_projection.update_rows(
            connection,
            [(ordinal, record) for ordinal, record, _payload in changed],
            schema=self._record_schema(build_id),
        )
        # Both callers hold _lock; a failed commit after this point only
        # over-invalidates cached derivations, which recomputes safely.
        self._bump_record_write_tokens(
            build_id, (str(record["record_id"]) for _ordinal, record, _payload in changed)
        )

    def _reconcile_records_optimistic(
        self, build_id: str, reconcile: Callable[[list[dict[str, Any]]], None], *,
        record_ids: list[str] | None,
        coordination_lock: AbstractContextManager[Any] | None,
        is_current: Callable[[], bool] | None,
        on_commit: Callable[[], None] | None,
    ) -> list[dict[str, Any]]:
        guard = coordination_lock if coordination_lock is not None else nullcontext()
        with guard, self._lock:
            self._bootstrap_records_db(build_id)
        for _attempt in range(3):
            with self._records_db(build_id) as connection:
                with guard, self._lock:
                    connection.execute("BEGIN IMMEDIATE")
                    self._ensure_review_projection(connection, build_id)
                    schema = self._record_schema(build_id)
                    signature = self._schema_signature(schema)
                    # data_version is comparable only on this same open connection.
                    # It detects external commits even if projection counters reset.
                    version = connection.execute("PRAGMA data_version").fetchone()[0]
                    if record_ids is None:
                        rows = connection.execute(
                            "SELECT record_id, ordinal, payload FROM corpus_records ORDER BY ordinal"
                        ).fetchall()
                    else:
                        rows = [
                            row for record_id in dict.fromkeys(record_ids)
                            if (row := connection.execute(
                                "SELECT record_id, ordinal, payload FROM corpus_records WHERE record_id=?",
                                (record_id,),
                            ).fetchone()) is not None
                        ]
                    connection.commit()
                records = [self._decode_migrated(str(row[2]), schema, signature) for row in rows]
                before = json.loads(json.dumps(records))
                reconcile(records)
                if [record.get("record_id") for record in records] != [row[0] for row in rows]:
                    raise ValueError("Reconciliation cannot change Record identities or topology.")
                changed = []
                for row, original, record in zip(rows, before, records):
                    if record != original:
                        migrated, payload = self._encode_migrated(record, schema, signature)
                        changed.append((int(row[1]), migrated, payload))
                with guard:
                    with self._lock:
                        connection.execute("BEGIN IMMEDIATE")
                        if (
                            connection.execute("PRAGMA data_version").fetchone()[0] != version
                            or self._record_schema(build_id) != schema
                            or (is_current is not None and not is_current())
                        ):
                            connection.rollback()
                            continue
                        self._write_reconciled_rows(connection, build_id, changed)
                        connection.commit()
                        if changed:
                            self._invalidate_review_records_cache(build_id)
                    try:
                        if on_commit is not None:
                            on_commit()
                    finally:
                        if changed:
                            note_resource_changed("corpus_records")
                            system_store.mark_semantic_map_dirty(build_id, reason="records_reconciled")
                            self._notify_metadata_projection(build_id)
            return records
        raise RecordStateConflict("Records changed during validation; retry against the current corpus.")

    def document_context(
        self, build_id: str, records: list[dict[str, Any]] | None = None,
    ) -> str | None:
        """Read the current annotation epoch; optionally verify a captured scope."""
        with self._review_read_db(build_id) as (connection, _schema, _signature):
            row = connection.execute("SELECT epoch FROM document_context_state WHERE id=1").fetchone()
            if row is None or not row[0]:
                raise RuntimeError("Document context snapshot requires an initialized annotation epoch.")
            if records is not None and not corpus_document_context.matches(connection, records):
                return None
            return str(row[0])

    def invalidate_metadata_exemplars(self, build_id: str, *, schedule: bool = True) -> None:
        self._bootstrap_records_db(build_id)
        with self._lock, self._records_db(build_id) as connection:
            metadata_exemplar_journal.invalidate(connection)
        if schedule:
            self._notify_metadata_projection(build_id)

    def metadata_exemplar_dirty(self, build_id: str, *, limit: int = 100) -> list[dict[str, str]]:
        with self._record_store_read_db(build_id) as connection:
            return metadata_exemplar_journal.dirty(connection, limit)

    def metadata_exemplar_dirty_count(self, build_id: str) -> int:
        with self._record_store_read_db(build_id) as connection:
            return int(connection.execute("SELECT COUNT(*) FROM metadata_exemplar_dirty").fetchone()[0])

    def complete_metadata_exemplar_dirty(self, build_id: str, items: list[dict[str, Any]]) -> int:
        with self._lock, self._records_db(build_id) as connection:
            return metadata_exemplar_journal.complete(connection, items)

    def metadata_exemplar_state(self, build_id: str) -> tuple[str, str]:
        with self._record_store_read_db(build_id) as connection:
            row = connection.execute("SELECT epoch,context FROM metadata_exemplar_state WHERE singleton=1").fetchone()
            if row is None:
                raise RuntimeError("Metadata exemplar journal requires an initialized state row.")
            return str(row[0]), str(row[1])

    @contextmanager
    def _record_store_read_db(self, build_id: str) -> Iterator[sqlite3.Connection]:
        """Read raw canonical/journal rows without repairing derived projections."""
        self._read_build_snapshot(build_id)
        path = self.build_records_db_path(build_id)
        with self._record_bootstrap_guard:
            bootstrap_in_progress = build_id in self._record_bootstrapping
        if not path.exists() or bootstrap_in_progress:
            # The file becomes visible as soon as sqlite3.connect opens it, before
            # the JSONL rows are inserted. A reader arriving in that interval must
            # join the repository bootstrap critical section instead of observing
            # an empty-but-valid database.
            with self._lock:
                self._bootstrap_records_db(build_id)
        with self._records_db(build_id) as connection:
            connection.execute("BEGIN")
            yield connection

    def save_metadata_exemplar_state(self, build_id: str, epoch: str, context: str) -> None:
        with self._lock, self._records_db(build_id) as connection:
            connection.execute(
                "UPDATE metadata_exemplar_state SET epoch=?,context=? WHERE singleton=1",
                (epoch, context),
            )

    def refresh_records_projection(self, build_id: str) -> None:
        """Rebuild the JSONL publication projection from the transactional index."""
        with self._lock:
            self._bootstrap_records_db(build_id)
            self._set_records_projection_state(build_id, dirty=True)
            with self._records_db(build_id) as connection:
                connection.execute("BEGIN")
                rows = connection.execute(
                    "SELECT payload FROM corpus_records ORDER BY ordinal"
                ).fetchall()
                connection.commit()
            path = self.build_records_path(build_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
            tmp = Path(tmp_name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    for (payload,) in rows:
                        handle.write(payload + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                _atomic_replace(tmp, path)
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
            with self._records_db(build_id) as connection:
                # A different connection cannot compare SQLite data_version
                # values. Compare the captured payloads under a writer reservation.
                connection.execute("BEGIN IMMEDIATE")
                current_rows = connection.execute(
                    "SELECT payload FROM corpus_records ORDER BY ordinal"
                ).fetchall()
                if current_rows != rows:
                    raise RecordStateConflict("Records changed while refreshing JSONL; retry the projection refresh.")
                self._set_records_projection_state(build_id, dirty=False)

    def get_records(
        self, build_id: str, record_ids: list[str] | tuple[str, ...], *,
        include_queue_version: bool = False,
    ) -> list[dict[str, Any] | None]:
        """Read selected interactive records with indexed SQLite lookups.

        Review opens/prefetches only a handful of records. Reading those rows directly
        avoids the historical O(corpus-size) deserialize/migration cost on every click.
        Missing ids remain None and input order (including duplicates) is preserved.
        """
        requested = [str(record_id) for record_id in record_ids]
        if not requested:
            self._read_build_snapshot(build_id)
            return []
        unique_ids = list(dict.fromkeys(requested))
        found: dict[str, str] = {}
        versions: dict[str, int] = {}
        with self._review_read_db(build_id) as (connection, schema, signature):
            # Fixed-shape indexed queries preserve order and duplicate semantics.
            for record_id in unique_ids:
                row = connection.execute(
                    """SELECT c.payload,q.state_version FROM corpus_records c
                           LEFT JOIN review_queue_rows q ON q.record_id=c.record_id
                           WHERE c.record_id=?"""
                    if include_queue_version else "SELECT payload FROM corpus_records WHERE record_id = ?",
                    (record_id,),
                ).fetchone()
                if row is not None:
                    found[record_id] = str(row[0])
                    if include_queue_version:
                        if row[1] is None:
                            raise RuntimeError("Canonical record has no review projection version.")
                        versions[record_id] = int(row[1])
        decoded: dict[str, dict[str, Any]] = {
            record_id: self._decode_migrated(payload, schema, signature)
            for record_id, payload in found.items()
        }
        for record_id, version in versions.items():
            decoded[record_id]["queue_state_version"] = version
        return [decoded.get(record_id) for record_id in requested]

    def get_record(self, build_id: str, record_id: str, *, include_queue_version: bool = False) -> dict[str, Any]:
        """Read one interactive record without parsing the complete corpus."""
        record = self.get_records(build_id, [str(record_id)], include_queue_version=include_queue_version)[0]
        if record is None:
            raise KeyError(record_id)
        return record

    def record_context(
        self, build_id: str, record_id: str, *, before: int = 6, after: int = 6, max_chars: int = 24000,
    ) -> dict[str, Any]:
        """Text of the records around one record, in document order, for reading in context.

        Only what a reader needs is returned (identity, text, pages, state): never metadata or
        review internals. ``max_chars`` bounds the total text so a request stays small.
        """
        before, after = max(0, min(30, int(before))), max(0, min(30, int(after)))
        with self._record_store_read_db(build_id) as connection:
            row = connection.execute(
                "SELECT ordinal FROM corpus_records WHERE record_id = ?", (str(record_id),)
            ).fetchone()
            if row is None:
                raise KeyError(record_id)
            ordinal = int(row[0])
            previous = connection.execute(
                "SELECT payload FROM corpus_records WHERE ordinal < ? ORDER BY ordinal DESC LIMIT ?",
                (ordinal, before),
            ).fetchall()
            following = connection.execute(
                "SELECT payload FROM corpus_records WHERE ordinal > ? ORDER BY ordinal ASC LIMIT ?",
                (ordinal, after),
            ).fetchall()
        total_budget = max(0, int(max_chars))
        before_budget = total_budget // 2 if previous and following else total_budget
        after_budget = total_budget - before_budget if previous else total_budget
        truncated = False

        def slim(payload: str, budget: int, *, preceding: bool) -> tuple[dict[str, Any] | None, int]:
            nonlocal truncated
            record = json.loads(payload)
            text = str(record.get("text") or "")
            if budget <= 0:
                truncated = True
                return None, budget
            length = min(len(text), budget)
            start = len(text) - length if preceding else 0
            truncated = truncated or length < len(text)
            return {
                "record_id": record.get("record_id"),
                "record_revision": record.get("record_revision"),
                "source_document_id": record.get("source_document_id"),
                "text": text[start:start + length],
                "text_length": len(text),
                "text_truncated": length < len(text),
                "record_character_start": start,
                "record_character_end": start + length,
                "page_start": record.get("page_start"),
                "page_end": record.get("page_end"),
                "review_disposition": record.get("review_disposition"),
            }, budget - length

        # Reserve both sides and keep the text closest to the selected Record.
        near_before, near_after = [], []
        for payload, in previous:
            item, before_budget = slim(payload, before_budget, preceding=True)
            if item:
                near_before.append(item)
        for payload, in following:
            item, after_budget = slim(payload, after_budget, preceding=False)
            if item:
                near_after.append(item)
        return {
            "record_id": record_id,
            "before": list(reversed(near_before)),  # document order, farthest first
            "after": near_after,
            "truncated": truncated,
        }

    def load_records(self, build_id: str) -> list[dict[str, Any]]:
        with self._record_store_read_db(build_id) as connection:
            schema = self._record_schema(build_id)
            rows = connection.execute(
                "SELECT payload FROM corpus_records ORDER BY ordinal"
            ).fetchall()
        signature = self._schema_signature(schema)
        records = [self._decode_migrated(payload, schema, signature) for (payload,) in rows]
        for record in records:
            if any(
                isinstance(status, dict) and status.get("recheck")
                for status in (record.get("metadata_field_status") or {}).values()
            ):
                _scrub_canonical_transport(record)
        return records

    def select_review_queue(
        self, records: list[dict[str, Any]], filters: QueueFilter, *, offset: int, limit: int,
    ) -> QueueSelection:
        """Share bounded selections across transports for repository-owned snapshots.

        Caller-owned lists remain uncached: their contents may change in place.
        Evicted snapshots also use the pure selector without retaining new cache entries.
        """
        with self._lock:
            owned = any(snapshot is records for _signature, snapshot in self._review_records_cache.values())
        return select_queue(
            records, filters, offset=offset, limit=limit,
            cache=self._queue_selection_cache if owned else None,
        )

    def _ensure_review_projection(
        self, connection: sqlite3.Connection, build_id: str, *, rebuild: bool = False,
    ) -> None:
        corpus_document_context.ensure(connection)
        schema = self._record_schema(build_id)
        signature = self._schema_signature(schema)
        identity = self._review_projection_schema_identity(schema)
        corpus_queue_projection.ensure(
            connection,
            identity,
            lambda payload: self._decode_migrated(payload, schema, signature),
            schema=schema,
            rebuild=rebuild,
        )

    @staticmethod
    def _review_projection_schema_identity(schema: MetadataSchema | None) -> str:
        return hashlib.sha256(
            json.dumps(schema.model_dump(mode="json") if schema else None, sort_keys=True).encode()
        ).hexdigest()

    def projected_review_page(
        self, build_id: str, filters: QueueFilter, *, offset: int = 0, limit: int = 50,
        cursor: str | None = None, direction: str = "forward", include_facets: bool = False,
    ) -> dict[str, Any]:
        with self._review_read_db(build_id) as (connection, schema, signature):
            selected, page = corpus_queue_projection.select(
                connection, build_id, filters, offset=offset, limit=limit, cursor=cursor, direction=direction,
            )
            payloads = []
            for record_id, ordinal, version in selected:
                payload = connection.execute("SELECT payload FROM corpus_records WHERE record_id=?", (record_id,)).fetchone()
                if payload is None:
                    raise RuntimeError("Review projection references a missing canonical record.")
                payloads.append((payload[0], ordinal, version))
            if include_facets:
                page["metadata_values"] = corpus_queue_projection.facets(connection)
        items = []
        for payload, ordinal, version in payloads:
            record = corpus_queue_projection._transport_record(self._decode_migrated(payload, schema, signature))
            record["topology_index"] = int(ordinal)
            record["topology_count"] = page["topology_count"]
            record["queue_state_version"] = int(version)
            _decorate_review_state(record)
            _present_for_reviewer(record)
            items.append(record)
        page["items"] = items
        return page

    def review_metadata_facets(self, build_id: str, fields: list[str] | None = None) -> dict[str, list[str]]:
        with self._review_read_db(build_id) as (connection, _schema, _signature):
            return corpus_queue_projection.facets(connection, fields)

    def review_build_aggregates(self, build_id: str, *, automation_running: bool) -> dict[str, Any]:
        with self._review_read_db(build_id) as (connection, _schema, _signature):
            return corpus_queue_projection.build_aggregates(connection, automation_running)

    def rebuild_review_queue(self, build_id: str) -> dict[str, Any]:
        self.get_build(build_id)
        with self._lock:
            self._bootstrap_records_db(build_id)
            with self._records_db(build_id) as connection:
                connection.execute("BEGIN IMMEDIATE")
                self._ensure_review_projection(connection, build_id, rebuild=True)
                _, page = corpus_queue_projection.select(
                    connection, build_id, QueueFilter(), offset=0, limit=0, cursor=None, direction="forward",
                )
                return page

    def review_queue_summary(self, build_id: str, record_id: str, review_queue: str | None = None) -> tuple[dict[str, int], dict[str, Any] | None]:
        with self._review_read_db(build_id) as (connection, schema, signature):
            _, page = corpus_queue_projection.select(
                connection, build_id, QueueFilter(), offset=0, limit=0, cursor=None, direction="forward",
            )
            next_id = corpus_queue_projection.next_pending(connection, record_id, review_queue)
            if next_id is None:
                return page["queue_counts"], None
            payload = connection.execute("SELECT payload FROM corpus_records WHERE record_id=?", (next_id,)).fetchone()
            if payload is None:
                raise RuntimeError("Selected review queue Record is missing from its canonical snapshot.")
        record = corpus_queue_projection._transport_record(self._decode_migrated(payload[0], schema, signature))
        _decorate_review_state(record)
        _present_for_reviewer(record)
        return page["queue_counts"], record

    def page_records(self, build_id: str, *, offset: int = 0, limit: int = 50, needs_review: bool | None = None, disposition: str | None = None, metadata_incomplete: bool | None = None, source_problem: bool | None = None, review_queue: str | None = None, query: str = "", cursor: str | None = None, direction: str = "forward") -> dict[str, Any]:
        """REST's composite review page: full presented Records, queue counts and observed values.

        Reads the transactional index so review pagination sees interactive
        updates immediately. Structural edits intentionally use load_records().
        """
        filters = QueueFilter(
            needs_review=needs_review, disposition=disposition, metadata_incomplete=metadata_incomplete,
            source_problem=source_problem, review_queue=review_queue, query=query,
        )
        return self.projected_review_page(
            build_id, filters, offset=offset, limit=limit, cursor=cursor, direction=direction, include_facets=True,
        )

    def review_records(self, build_id: str) -> list[dict[str, Any]] | None:
        """Read-only parsed snapshot for review paging, cached across HTTP requests.

        Queue selections may reuse this immutable snapshot across page navigation.
        Record writes replace the snapshot, invalidating selections by identity.
        """
        self.get_build(build_id)
        if not self.build_records_path(build_id).exists() and not self.build_records_db_path(build_id).exists():
            return None
        with self._lock:
            self._bootstrap_records_db(build_id)
            signature = self._records_snapshot_signature(build_id)
            cached = self._review_records_cache.get(str(build_id))
            if cached is not None and cached[0] == signature:
                # Refresh insertion order to approximate a tiny LRU without another dependency.
                self._review_records_cache.pop(str(build_id), None)
                self._review_records_cache[str(build_id)] = cached
                return cached[1]
        records = self.load_records(build_id)
        with self._lock:
            signature_after = self._records_snapshot_signature(build_id)
            if signature_after == signature:
                self._review_records_cache[str(build_id)] = (signature_after, records)
                while len(self._review_records_cache) > self._review_records_cache_capacity:
                    self._review_records_cache.pop(next(iter(self._review_records_cache)))
        return records

    def publication_path(self, publication_id: str) -> Path:
        """Return the immutable compressed publication path.

        The ``.jsonl.zst`` archive is the only publication format (owner
        ruling D19: current format only, no compatibility layer). A legacy
        plaintext ``.jsonl`` snapshot left on disk is preserved but never
        read; requesting a legacy-only publication fails clearly instead of
        silently returning a path the compressed reader cannot decompress.
        """
        compressed = self.root / "publications" / f"{publication_id}.jsonl.zst"
        legacy = self.root / "publications" / f"{publication_id}.jsonl"
        if not compressed.exists() and legacy.exists():
            raise ValueError(
                f"Publication {publication_id} exists only as a legacy "
                "plaintext .jsonl snapshot, which DerridAI no longer reads. "
                "Rebuild or republish the corpus to produce a .jsonl.zst "
                "archive."
            )
        return compressed

    def publication_integrity_path(self, publication_id: str) -> Path:
        """Return the SHA-512 sidecar path for a publication artifact."""
        return self.publication_path(publication_id).with_name(
            f"{self.publication_path(publication_id).name}.sha512"
        )
