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

"""Response Library cache, kept separate from the corpus collections.

Why: cached RAG answers are operational state, not scholarly records.
They live in their own collection so corpus rebuilds, protection rules,
and language sync never touch them, while reviewers can still inspect
and grade what the assistant answered before.

How: ResponseCacheMixin provides the cache collection lifecycle, bounded
insertion with heap-based eviction, graded reads, and legacy summary
lookups. Its writes note the response_library resource so Research
inventory caches stay warm across them.

Two audit responsibilities live here too (cELF remediation R26/R27):

* Every retained grade carries its grading packet — the exact delivered
  excerpt, declared bounds, exclusion list, and grader identity — so a
  reviewer can recover what the grader actually saw.
* Every saved run carries a run composition linking the searched corpus
  snapshot (a content digest over every row), acquisition, retrieval
  routes, query derivations, evidence, generation, prompt versions,
  outputs, validation, and grading. The composition is research data
  under owner ruling D11 and is pinned against automatic retention.
"""

from __future__ import annotations

import hashlib
import heapq
import re
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx

from .chroma_codecs import compact_nested_record_payloads, encode_metadata
from .chroma_realtime import _notes_collection_change

# Grader/generation identity relation (cELF remediation R26). One vocabulary
# serves manual, automatic, and saved grades so the three paths cannot drift.
GRADE_IDENTITY_SAME = "same"
GRADE_IDENTITY_DIFFERENT = "different"
GRADE_IDENTITY_UNKNOWN = "unknown"

# Retained-audit contracts (owner ruling D23: one shared versioning
# convention; bump the version whenever the shape changes).
RUN_COMPOSITION_CONTRACT = "derridai-run-composition-v1"
CORPUS_SNAPSHOT_CONTRACT = "derridai-corpus-snapshot-v1"
CORPUS_SNAPSHOT_TRACE_CONTRACT = "derridai-run-snapshot-trace-v1"
GRADING_PACKET_CONTRACT = "derridai-grading-packet-v1"

# Snapshot scans stay bounded; large collections page through in chunks.
_SNAPSHOT_PAGE_SIZE = 512
# The composition cites at most this many evidence Records' build provenance;
# the full evidence payload lives in the same owner-scoped record.
_COMPOSITION_EVIDENCE_CITATIONS = 200


def grade_identity_relation(
    provider: str | None,
    model: str | None,
    generation_provider: str | None,
    generation_model: str | None,
) -> str:
    """Consistent grader-vs-generation identity semantics (cELF remediation R26).

    * ``"same"`` — grader and generation provider and model are all known and
      equal.
    * ``"different"`` — the models differ, or the model names match but both
      providers are known and differ. The same model name on two providers is
      not one identity, so it must not read as a self-grade.
    * ``"unknown"`` — a model identity is missing, or the models match but a
      provider identity is missing. Unknown stays distinct from different:
      the relationship cannot be established, and none is invented.
    """
    grader_model = str(model or "").strip()
    generation = str(generation_model or "").strip()
    if not grader_model or not generation:
        return GRADE_IDENTITY_UNKNOWN
    if grader_model != generation:
        return GRADE_IDENTITY_DIFFERENT
    grader_provider = str(provider or "").strip()
    generation_provider = str(generation_provider or "").strip()
    if not grader_provider or not generation_provider:
        return GRADE_IDENTITY_UNKNOWN
    return (
        GRADE_IDENTITY_SAME
        if grader_provider == generation_provider
        else GRADE_IDENTITY_DIFFERENT
    )


def _ollama_model_revision(base_url: str | None, model: str) -> str | None:
    """Best-effort Ollama content-digest lookup; None when not discoverable.

    Ollama's tags endpoint exposes a content digest per model name — the same
    discovery the embedding preflight uses — so a mutable tag such as
    ``:latest`` remains auditable. A failed or absent lookup never blocks the
    caller; it simply leaves the revision unresolved.
    """
    from .config import settings

    url = str(base_url or settings.ollama_base_url).rstrip("/")
    target = model.strip()
    target_base = target.removesuffix(":latest")
    try:
        with httpx.Client(timeout=5.0) as client:
            response = client.get(f"{url}/api/tags")
            response.raise_for_status()
            models = response.json().get("models") or []
    except Exception:
        return None
    for item in models if isinstance(models, list) else []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("model") or "").strip()
        if name == target or name.removesuffix(":latest") == target_base:
            return str(item.get("digest") or "").strip() or None
    return None


def resolve_model_identity(
    provider: str | None,
    model: str | None,
    *,
    base_url: str | None = None,
) -> dict[str, Any]:
    """Record model identity, with an immutable revision when available.

    Owner ruling D23: record an immutable model identity when one is
    available and the limitation when one is not. A discoverable Ollama
    content digest pins the exact weights behind a mutable tag; anything
    else is disclosed as name-only identity rather than guessed at.
    Credentials are never part of an identity record.
    """
    normalized_provider = str(provider or "").strip().casefold()
    normalized_model = str(model or "").strip()
    if not normalized_model:
        return {
            "status": "unknown",
            "revision": None,
            "limitation": (
                "Model identity could not be established: no model name was "
                "supplied or resolved."
            ),
        }
    if normalized_provider == "ollama":
        revision = _ollama_model_revision(base_url, normalized_model)
        if revision:
            return {"status": "immutable_revision", "revision": revision, "limitation": None}
        return {
            "status": "mutable_name",
            "revision": None,
            "limitation": (
                "Ollama did not report a content digest for this model; the "
                "model name is recorded but the underlying weights revision "
                "is not established."
            ),
        }
    return {
        "status": "mutable_name",
        "revision": None,
        "limitation": (
            "This provider exposes no immutable model revision; the requested "
            "model name is recorded and may map to different weights over time."
        ),
    }


class ResponseCacheMixin:
    """Members referenced through ``self`` here belong to ``ChromaStore``
    (connection/administration/kernel code in chroma_store.py) or to a
    sibling seam mixin, not to this mixin itself.

    The stubs are wrapped in ``if TYPE_CHECKING:`` deliberately: an
    unguarded ``def`` stub would be a real empty method at runtime, and
    Python's MRO resolves left-to-right across
    ``ChromaStore(QueryMixin, WriteMixin, ResponseCacheMixin, BackupMixin)``,
    so a stub here for a name whose real implementation lives in a sibling
    mixin would silently shadow it -- the same trap that broke
    ``rerun_metadata_enrichment`` in the corpus-builder mixins (see the
    incident documented in corpus_build_lifecycle.py). ``TYPE_CHECKING``
    is always False at runtime, so these defs never execute and never
    become real attributes; mypy still evaluates them and gets the same
    signatures. Bare attribute annotations never create runtime attributes
    either way.
    """

    if TYPE_CHECKING:
        _RESPONSE_CACHE_PUBLIC: str
        _RESPONSE_CACHE_STORAGE: str

        @property
        def client(self): ...
        @staticmethod
        def _is_missing_collection_error(exc: Exception) -> bool: ...
        def _decode_result(self, payload: dict[str, Any], *, include_updates: bool=False) -> list[dict[str, Any]]: ...
        def _public_store(self, collection, *, include_count: bool=True) -> dict[str, Any]: ...
        def create_store(self, name: str, metadata: dict[str, Any] | None=None, *, description: str | None=None, embedding_provider: str | None=None, embedding_model: str | None=None, embedding_dimension: int | None=None, distance_metric: str='cosine', retrieval_mode: str='hybrid', text_field: str='text', filter_fields: list[str] | None=None, language_codes: Sequence[str] | None=None, collection_role: str | None=None, protected: bool=False) -> dict[str, Any]: ...
        def upsert_many(self, store: str, records: list[dict[str, Any]], *, document_field: str='text', id_field: str='record_id', embedding_field: str='embedding', id_prefix: str | None=None, audit_entries_by_id: dict[str, list[dict[str, Any]]] | None=None, replace_updates_by_id: dict[str, list[dict[str, Any]]] | None=None) -> dict[str, Any]: ...


    @staticmethod
    def _response_cache_embedding(
        text: str,
        dimensions: int = 64,
    ) -> list[float]:
        """Deterministic local cache vector; no embedding service required."""
        vector = [0.0] * dimensions
        tokens = re.findall(r"\w+", str(text or "").casefold())
        for token in tokens:
            digest = hashlib.blake2b(
                token.encode("utf-8"),
                digest_size=16,
            ).digest()
            bucket = int.from_bytes(
                digest[:4],
                "little",
            ) % dimensions
            sign = -1.0 if digest[4] & 1 else 1.0
            vector[bucket] += sign
        norm = sum(value * value for value in vector) ** 0.5
        if norm == 0:
            vector[0] = 1.0
            return vector
        return [value / norm for value in vector]

    def get_legacy_response_summaries(self, owner: str, *, limit: int = 200, offset: int = 0) -> dict[str, Any]:
        """Owner-scoped, bounded metadata scan; never decode answer/evidence payloads."""
        try:
            collection = self.client.get_collection(name=self._RESPONSE_CACHE_STORAGE)
        except Exception as exc:
            if self._is_missing_collection_error(exc):
                return {"records": [], "scanned": 0}
            raise
        payload = collection.get(where={"owner": owner}, include=["metadatas"], limit=limit, offset=offset)
        metadata = payload.get("metadatas") or []
        summaries = []
        for storage_id, item in zip(payload.get("ids") or [], metadata, strict=True):
            item = item or {}
            if item.get("owner") != owner or item.get("research_thread"):
                continue
            if not item.get("question") or not item.get("response_id"):
                continue
            summaries.append({
                "record_id": item.get("record_id") or storage_id,
                "question": item["question"], "run_id": item["response_id"],
                "created_at": item.get("created_at"), "instructions": item.get("instructions"),
            })
        return {"records": summaries, "scanned": len(metadata)}

    def _response_cache_collection(self) -> Any | None:
        """Open the response-cache collection without materializing its records."""

        try:
            return self.client.get_collection(name=self._RESPONSE_CACHE_STORAGE)
        except Exception as exc:
            if self._is_missing_collection_error(exc):
                return None
            raise RuntimeError(f"Could not open response-cache collection: {exc}") from exc

    def response_cache_count(self) -> int:
        """Return the saved-response count without reading response payloads."""

        collection = self._response_cache_collection()
        return int(collection.count()) if collection is not None else 0

    def iter_response_cache_records(
        self,
        *,
        page_size: int = 100,
    ) -> Iterator[dict[str, Any]]:
        """Yield saved responses in bounded Chroma pages.

        Maintenance jobs do not need the Response Library sort order. Streaming
        directly from Chroma prevents cache-wide grading from hydrating every
        answer, evidence packet, and metadata object at once.
        """

        collection = self._response_cache_collection()
        if collection is None:
            return
        bounded_page = max(1, min(1000, int(page_size)))
        offset = 0
        while True:
            payload = collection.get(
                include=["documents", "metadatas"],
                limit=bounded_page,
                offset=offset,
            )
            ids = list(payload.get("ids") or [])
            if not ids:
                break
            for record in self._decode_result(payload):
                yield compact_nested_record_payloads(record)
            offset += len(ids)
            if len(ids) < bounded_page:
                break

    def get_response_cache_records(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        query: str | None = None,
        owner: str | None = None,
    ) -> dict[str, Any]:
        """Read one Response Library page without hydrating the whole cache.

        Chroma does not expose an order-by-created-at query. Scan metadata in
        bounded pages, retain only the newest ``offset + limit`` identifiers,
        then hydrate just the requested page. The large answer/evidence payloads
        therefore never scale with total response-cache size.

        ``owner`` restricts the page to one researcher's saved responses (owner
        ruling D25: researchers see their own, administrators see everything).
        When set, the reported ``total`` is that owner's record count, not the
        library-wide count, and records without a recorded owner are excluded
        rather than guessed at. ``None`` means no owner restriction.
        """

        bounded_limit = max(1, int(limit))
        bounded_offset = max(0, int(offset))
        owner_filter = str(owner or "").strip()
        collection = self._response_cache_collection()
        if collection is None:
            return {
                "records": [],
                "count": 0,
                "total": 0,
                "limit": bounded_limit,
                "offset": bounded_offset,
                "query": query or "",
                "exists": False,
            }

        try:
            total = int(collection.count())
            needle = str(query or "").strip().casefold()
            keep_count = min(total, bounded_offset + bounded_limit)
            newest: list[tuple[str, str]] = []
            match_count = 0
            owner_total = 0
            scan_offset = 0
            scan_page = 512

            while scan_offset < total:
                batch_limit = min(scan_page, total - scan_offset)
                payload = collection.get(
                    include=["metadatas"],
                    limit=batch_limit,
                    offset=scan_offset,
                )
                ids = list(payload.get("ids") or [])
                metadatas = list(payload.get("metadatas") or [])
                if not ids:
                    break
                for index, chroma_id in enumerate(ids):
                    metadata = metadatas[index] if index < len(metadatas) else {}
                    metadata = metadata or {}
                    if owner_filter and str(metadata.get("owner") or "") != owner_filter:
                        continue
                    owner_total += 1
                    if needle and needle not in str(metadata.get("question") or "").casefold():
                        continue
                    match_count += 1
                    if keep_count <= 0:
                        continue
                    item = (
                        str(metadata.get("created_at") or metadata.get("updated_at") or ""),
                        str(chroma_id),
                    )
                    if len(newest) < keep_count:
                        heapq.heappush(newest, item)
                    elif item > newest[0]:
                        heapq.heapreplace(newest, item)
                scan_offset += len(ids)
                if len(ids) < batch_limit:
                    break

            selected_ids = [
                chroma_id
                for _created_at, chroma_id in sorted(newest, reverse=True)[
                    bounded_offset:bounded_offset + bounded_limit
                ]
            ]
            if selected_ids:
                payload = collection.get(
                    ids=selected_ids,
                    include=["documents", "metadatas"],
                )
                by_id = {
                    str(record.get("_chroma_id") or record.get("record_id") or ""): record
                    for record in self._decode_result(payload)
                }
                page = [
                    compact_nested_record_payloads(by_id[chroma_id])
                    for chroma_id in selected_ids
                    if chroma_id in by_id
                ]
            else:
                page = []
        except Exception as exc:
            raise RuntimeError(f"Could not read response-cache records: {exc}") from exc

        return {
            "records": page,
            "count": match_count,
            "total": owner_total if owner_filter else total,
            "limit": bounded_limit,
            "offset": bounded_offset,
            "query": query or "",
            "exists": True,
        }

    @_notes_collection_change("response_library")
    def ensure_response_cache(self) -> dict[str, Any]:
        try:
            collection = self.client.get_collection(name=self._RESPONSE_CACHE_STORAGE)
            return self._public_store(collection)
        except Exception as exc:
            if not self._is_missing_collection_error(exc):
                raise RuntimeError(f"Could not inspect response-cache collection: {exc}") from exc
            return self.create_store(
                self._RESPONSE_CACHE_PUBLIC,
                embedding_provider="precomputed",
                embedding_model="derridai-response-cache-hash-v1",
                embedding_dimension=64,
                distance_metric="cosine",
                language_codes=[],
                collection_role="general",
                metadata={
                    "derridai_system_collection": "response_cache",
                    "derridai_cache_embedding": "deterministic-hash-vector-v1",
                },
            )

    @_notes_collection_change("response_library")
    def cache_rag_response(
        self,
        *,
        job_id: str,
        request: dict[str, Any],
        result: dict[str, Any],
        created_at: str,
        owner: str | None = None,
    ) -> dict[str, Any]:
        self.ensure_response_cache()
        record_id = f"rag-response::{job_id}"
        evidence = compact_nested_record_payloads(result.get("evidence") or [])
        compact_request = compact_nested_record_payloads(request)
        compact_evidence = [
            {
                "evidence_id": item.get("evidence_id"),
                "record_id": (item.get("record") or {}).get("record_id"),
                "work": (item.get("record") or {}).get("work"),
                "inline_citation": item.get("inline_citation"),
                "collection": item.get("collection"),
                "rerank_score": item.get("rerank_score"),
            }
            for item in evidence
        ]
        # The run composition (cELF remediation R27) must never destroy an
        # otherwise successful save: an unexpected composition failure is
        # disclosed inside the record, not raised into the job.
        composition: dict[str, Any]
        try:
            composition = self.build_run_composition(
                job_id=job_id,
                owner=owner,
                request=request,
                result=result,
                created_at=created_at,
                response_record_id=record_id,
            )
        except Exception as exc:  # noqa: BLE001 - disclosure over silent loss
            composition = {
                "composition_schema": RUN_COMPOSITION_CONTRACT,
                "run_id": job_id,
                "owner": owner,
                "created_at": created_at,
                "build_error": f"{type(exc).__name__}: {exc}"[:500],
            }
        # The operational trace is a separate, bounded channel. Annotating the
        # result with the snapshot reference lets the pure trace adapter cite
        # the same snapshot without re-scanning collections (job wiring in
        # jobs/job_rag.py stays untouched).
        result["run_snapshot"] = {
            "contract": CORPUS_SNAPSHOT_TRACE_CONTRACT,
            "captured_at": created_at,
            "collections": [
                {
                    "name": item.get("name"),
                    "record_count": item.get("record_count"),
                    "content_digest": (item.get("content_digest") or {}).get("hex"),
                    "digest_status": item.get("digest_status"),
                }
                for item in composition.get("corpus_snapshot", {}).get("collections", [])
                if isinstance(item, dict)
            ],
            "composition_reference": (
                f"response-cache record {record_id} (run_composition)"
            ),
        }
        record = {
            "record_id": record_id,
            "response_id": job_id,
            "response_type": "rag",
            "owner": owner,
            "research_thread": result.get("research_thread"),
            "pipeline": result.get("pipeline"),
            "prompt_contract": result.get("prompt_contract"),
            "query_contract": result.get("query_contract"),
            "question": result.get("prompt") or request.get("prompt") or "",
            "instructions": request.get("instructions") or "",
            "text": result.get("answer") or "",
            "raw_answer": result.get("raw_answer") or "",
            "provider": result.get("provider") or request.get("provider"),
            "model": result.get("model") or request.get("model"),
            "source_collection": request.get("source_collection"),
            "collections": result.get("collections") or [],
            "query_metadata": result.get("query_metadata") or {},
            "retrieval": result.get("retrieval") or {},
            "pipeline_stages": result.get("stages") or [],
            "warnings": result.get("warnings") or [],
            # Flag-only evidence warnings (§15 item 4), stored with the run at
            # generation time. Absent on answers saved before the contract
            # exists: no flag is shown and nothing claims the answer was checked.
            "evidence_warnings": result.get("evidence_warnings"),
            "evidence_summary": compact_evidence,
            "evidence": evidence,
            "evidence_count": len(evidence),
            "elapsed_seconds": result.get("elapsed_seconds"),
            "rag_request": compact_request,
            "run_composition": composition,
            "created_at": created_at,
            "updated_at": created_at,
            "grade": None,
            # Response-cache vectors are local/deterministic. The cache remains
            # writable even when the corpus embedding service is offline.
            "embedding": self._response_cache_embedding(
                result.get("answer") or ""
            ),
        }
        payload = self.upsert_many(
            "_response_cache",
            [record],
            document_field="text",
            id_field="record_id",
        )
        return {
            "store": "_response_cache",
            "record_id": record_id,
            "count": payload.get("count"),
        }

    # -- Run composition (cELF remediation R27) --------------------------------

    def _collection_content_digest(self, collection: Any) -> dict[str, Any]:
        """A content digest over every row of one collection.

        Why a content digest: a mutable collection can keep its name and row
        count while an unselected row changes, so name-plus-count cannot
        identify a searched snapshot (R27). The digest covers each row's
        record identity and document text and is the only snapshot signal
        that every write path moves: the per-row source-sync fingerprint is
        preserved (not updated) by server-side edits, and ``record_revision``
        only advances through the patch path.

        Rows are sorted by record identity before hashing so the digest is
        independent of storage scan order. Bounded pages keep memory flat;
        cost is proportional to collection size and is disclosed per run.
        """
        hasher = hashlib.sha256()
        rows: list[tuple[str, str]] = []
        offset = 0
        while True:
            payload = collection.get(
                include=["documents", "metadatas"],
                limit=_SNAPSHOT_PAGE_SIZE,
                offset=offset,
            )
            ids = list(payload.get("ids") or [])
            if not ids:
                break
            documents = list(payload.get("documents") or [])
            metadatas = list(payload.get("metadatas") or [])
            for index, chroma_id in enumerate(ids):
                metadata = metadatas[index] if index < len(metadatas) else {}
                metadata = metadata if isinstance(metadata, dict) else {}
                record_id = str(metadata.get("_record_id") or chroma_id)
                document = documents[index] if index < len(documents) else ""
                rows.append((
                    record_id,
                    hashlib.sha256(str(document or "").encode("utf-8")).hexdigest(),
                ))
            offset += len(ids)
            if len(ids) < _SNAPSHOT_PAGE_SIZE:
                break
        rows.sort()
        for record_id, text_digest in rows:
            hasher.update(record_id.encode("utf-8"))
            hasher.update(b"\0")
            hasher.update(text_digest.encode("ascii"))
            hasher.update(b"\n")
        return {
            "algorithm": "sha256",
            "hex": hasher.hexdigest(),
            "scope": "collection_content",
            "representation": "sorted(record_id + NUL + sha256(document_text) + LF)",
            "row_count": len(rows),
        }

    def _collection_snapshot_reference(self, name: str) -> dict[str, Any]:
        """One searched collection's run-time snapshot reference.

        Any failure is disclosed (``digest_status="unavailable"`` plus the
        reason) instead of failing the saved run: an auditable gap beats a
        lost answer or a silently invented snapshot.
        """
        reference: dict[str, Any] = {"name": str(name)}
        collection = None
        try:
            collection = self.client.get_collection(name=str(name))
            reference["content_digest"] = self._collection_content_digest(collection)
            reference["digest_status"] = "computed"
            reference["digest_error"] = None
            reference["record_count"] = int(
                (reference["content_digest"] or {}).get("row_count") or 0
            )
        except Exception as exc:  # noqa: BLE001 - disclose, never invent
            reference["content_digest"] = None
            reference["digest_status"] = "unavailable"
            reference["digest_error"] = f"{type(exc).__name__}: {exc}"[:300]
            reference["record_count"] = None
            if collection is not None:
                # The scan failed but the collection is reachable: still
                # disclose the row count rather than losing it.
                try:
                    reference["record_count"] = int(collection.count())
                except Exception:  # noqa: BLE001, S110 - best-effort count, disclosed as None on failure
                    pass
        public: dict[str, Any] = {}
        if collection is not None:
            try:
                public = self._public_store(collection, include_count=False) or {}
            except Exception:  # noqa: BLE001 - acquisition metadata is enrichment
                public = {}
        reference["acquisition"] = {
            "build_id": public.get("build_id"),
            "build_created_at": public.get("build_created_at"),
            "last_synced_at": public.get("last_synced_at"),
            "status": public.get("status"),
            "source_kind": public.get("source_kind"),
            "source_label": public.get("source_label"),
            "source_record_count": public.get("source_record_count"),
            "source_snapshot_hash": public.get("source_snapshot_hash"),
            "app_version": public.get("app_version"),
            "embedding_provider": public.get("embedding_provider"),
            "embedding_model": public.get("embedding_model"),
            "embedding_revision": public.get("embedding_revision"),
        } if public else None
        return reference

    def _publication_identity(self, evidence: list[dict[str, Any]]) -> dict[str, Any]:
        """Best-effort R15 durable-identity citations for cited evidence.

        The corpus builder's durable provenance maps each published Record to
        the build that produced it, and each published build carries its
        stable corpus_id / publication_id / publication_version (R15; owner
        ruling D16). A disconnected consumer recovers the same identities from
        these citations. Records that predate provenance, or builds without a
        publication, are disclosed as unresolved rather than substituted.
        """
        outcome: dict[str, Any] = {
            "contract": "derridai-corpus-publication-identity-v1",
            "records": [],
            "publications": [],
            "status": "unresolved",
            "limitation": None,
        }
        record_ids: list[str] = []
        for item in evidence[:_COMPOSITION_EVIDENCE_CITATIONS]:
            record = item.get("record") if isinstance(item.get("record"), dict) else {}
            record_id = str(record.get("record_id") or "").strip()
            if record_id and record_id not in record_ids:
                record_ids.append(record_id)
        if not record_ids:
            outcome["limitation"] = "No evidence Records were cited, so no build provenance was checked."
            return outcome
        try:
            from .system_store import system_store

            get_build_id = system_store.get_record_build_id
        except Exception as exc:  # noqa: BLE001 - disclose, never invent
            outcome["limitation"] = f"Build provenance is not readable: {type(exc).__name__}: {exc}"[:300]
            return outcome
        build_ids: dict[str, str | None] = {}
        for record_id in record_ids:
            try:
                build_ids[record_id] = get_build_id(record_id)
            except Exception:  # noqa: BLE001 - one unreadable row must not hide the rest
                build_ids[record_id] = None
        outcome["records"] = [
            {"record_id": record_id, "corpus_build_id": build_ids.get(record_id)}
            for record_id in record_ids
        ]
        try:
            from .corpus.corpus_builder import pdf_corpus_repository
        except Exception as exc:  # noqa: BLE001 - disclose, never invent
            outcome["limitation"] = f"Corpus builds are not readable: {type(exc).__name__}: {exc}"[:300]
            return outcome
        publications: list[dict[str, Any]] = []
        seen_publications: set[str] = set()
        for build_id in dict.fromkeys(value for value in build_ids.values() if value):
            try:
                build = pdf_corpus_repository.get_build(build_id)
            except Exception:  # noqa: BLE001, S112 - an unreadable build stays disclosed as unresolved
                continue
            publication = build.get("publication") if isinstance(build, dict) else None
            if not isinstance(publication, dict):
                continue
            publication_id = str(publication.get("publication_id") or "")
            if not publication_id or publication_id in seen_publications:
                continue
            seen_publications.add(publication_id)
            publications.append({
                "corpus_id": publication.get("corpus_id"),
                "publication_id": publication_id,
                "publication_version": publication.get("publication_version"),
                "manifest_reference": f"{publication_id}.manifest.json",
            })
        outcome["publications"] = publications
        resolved_records = sum(
            1 for record_id in record_ids if build_ids.get(record_id)
        )
        if publications and resolved_records == len(record_ids):
            outcome["status"] = "resolved"
        elif publications:
            outcome["status"] = "partial"
            outcome["limitation"] = (
                f"{len(record_ids) - resolved_records} of {len(record_ids)} cited "
                "Records have no resolved corpus build provenance."
            )
        else:
            outcome["limitation"] = (
                "No cited Record resolved to a published corpus build; the run's "
                "content digests above remain the snapshot identity."
            )
        return outcome

    @staticmethod
    def _bounded(value: Any, *, limit: int = 100) -> Any:
        """Bound a list for the composition, disclosing when items were cut."""
        if not isinstance(value, list):
            return value
        items = value[:limit]
        if len(value) > limit:
            return {"items": items, "truncated": True, "total": len(value)}
        return items

    def build_run_composition(
        self,
        *,
        job_id: str,
        owner: str | None,
        request: dict[str, Any],
        result: dict[str, Any],
        created_at: str,
        response_record_id: str,
    ) -> dict[str, Any]:
        """Assemble the auditable composition of one saved Research run.

        Why: a saved run must identify the corpus it searched and every input
        that shaped its answer — acquisition and retrieval, query derivations,
        selection, evidence, generation, model configuration, prompt versions,
        outputs, validation, and grading (R27). The composition is retained
        with the response under owner ruling D11 (``keep``; user-initiated
        deletion only) and stays owner-scoped like the response record it
        lives in (D13 access restrictions still apply).

        Heavy payloads (full evidence text, full retrieval metadata) already
        live in this same owner-scoped record; the composition cites them by
        pointer and carries the identity-critical facts — digests, versions,
        identifiers, and disclosures — so it stays bounded and auditable.
        Advisory channels (thread history, response/claim memory) are
        recorded separately from source evidence: they may steer generation
        but are never documentary support.
        """
        request = request if isinstance(request, dict) else {}
        result = result if isinstance(result, dict) else {}
        retrieval = result.get("retrieval") if isinstance(result.get("retrieval"), dict) else {}
        query_metadata = (
            result.get("query_metadata")
            if isinstance(result.get("query_metadata"), dict)
            else {}
        )
        evidence = [item for item in (result.get("evidence") or []) if isinstance(item, dict)]
        collections = [str(name) for name in (result.get("collections") or []) if str(name or "")]
        if not collections and str(request.get("source_collection") or ""):
            collections = [str(request.get("source_collection"))]

        from .config import APP_VERSION

        snapshot_collections = [
            self._collection_snapshot_reference(name) for name in dict.fromkeys(collections)
        ]
        thread_audit = (
            result.get("research_thread")
            if isinstance(result.get("research_thread"), dict)
            else {}
        )
        contextualization = (
            thread_audit.get("contextualization")
            if isinstance(thread_audit.get("contextualization"), dict)
            else {}
        )
        memory = result.get("memory") if isinstance(result.get("memory"), dict) else {}
        pipeline_info = (
            result.get("pipeline") if isinstance(result.get("pipeline"), dict) else {}
        )
        generation_options = (
            request.get("generation") if isinstance(request.get("generation"), dict) else {}
        )
        answer = str(result.get("answer") or "")
        generation_model_identity = resolve_model_identity(
            str(result.get("provider") or request.get("provider") or ""),
            str(result.get("model") or request.get("model") or ""),
            base_url=request.get("base_url"),
        )
        stages = [item for item in (result.get("stages") or []) if isinstance(item, dict)]
        retrieval_stage = next(
            (item for item in stages if str(item.get("name") or "") == "retrieval"), {}
        )
        retrieval_detail = (
            retrieval_stage.get("detail")
            if isinstance(retrieval_stage.get("detail"), dict)
            else {}
        )

        return {
            "composition_schema": RUN_COMPOSITION_CONTRACT,
            "run_id": job_id,
            "owner": owner,
            "created_at": created_at,
            "corpus_snapshot": {
                "contract": CORPUS_SNAPSHOT_CONTRACT,
                "collections": snapshot_collections,
                "publication_identity": self._publication_identity(evidence),
                "semantics": (
                    "Each collection's content digest covers every row's record "
                    "identity and document text at run time, sorted deterministically. "
                    "A change to any row — selected or unselected — changes the "
                    "digest even when the collection name and count stay fixed."
                ),
            },
            "acquisition": {
                "source_collection": request.get("source_collection"),
                "selected_evidence_count": retrieval.get("selected_evidence_count"),
                "skip_retrieval": bool(retrieval.get("skip_retrieval")),
                "per_collection_metadata": "corpus_snapshot.collections[].acquisition",
            },
            "queries": {
                "contract": "derridai-run-queries-v1",
                "original": request.get("prompt") or result.get("prompt"),
                "derived_prompt_query": query_metadata.get("prompt_query"),
                "derived_prompt_query_fr": query_metadata.get("prompt_query_fr"),
                "query_contract": result.get("query_contract"),
                "thread_contextualization": {
                    "original_question": contextualization.get("original_question"),
                    "derived_query": contextualization.get("derived_query"),
                    "attempted": bool(contextualization.get("attempted")),
                    "fallback": bool(contextualization.get("fallback")),
                } if contextualization else None,
                "distinguishing": (
                    "The original question and any derived query are retained "
                    "separately; a derived query is a retrieval aid, never the "
                    "user's question."
                ),
            },
            "selection": {
                "search_types_requested": self._bounded(retrieval.get("requested_search_types")),
                "search_types_effective": self._bounded(retrieval.get("search_types")),
                "search_types_available": self._bounded(retrieval.get("available_search_types")),
                "k_requested": retrieval.get("k"),
                "k_effective": retrieval.get("effective_k"),
                "fetch_k": retrieval.get("fetch_k"),
                "reranker_requested": retrieval.get("requested_reranker"),
                "reranker_effective": retrieval.get("reranker"),
                "rerank_top_n": retrieval.get("rerank_top_n"),
                "routes": self._bounded(retrieval_detail.get("routes")),
                "filter_plan": retrieval.get("filter_plan"),
                "selected_evidence_dispositions": self._bounded(
                    retrieval.get("selected_evidence_dispositions")
                ),
                "raw_count": retrieval.get("raw_count"),
                "deduplicated_count": retrieval.get("deduplicated_count"),
                "reranked_count": retrieval.get("reranked_count"),
                "payload_reference": (
                    "record.retrieval and record.pipeline_stages in this same "
                    "owner-scoped record"
                ),
            },
            "evidence": {
                "count": len(evidence),
                "packet_digest": self._evidence_packet_digest(evidence),
                "items": self._bounded([
                    {
                        "evidence_id": item.get("evidence_id"),
                        "record_id": (item.get("record") or {}).get("record_id"),
                        "work": (item.get("record") or {}).get("work"),
                        "collection": item.get("collection"),
                        "inline_citation": item.get("inline_citation"),
                        "rerank_score": item.get("rerank_score"),
                        "char_count": len(str((item.get("record") or {}).get("text") or "")),
                    }
                    for item in evidence
                ], limit=_COMPOSITION_EVIDENCE_CITATIONS),
                "payload_reference": "record.evidence in this same owner-scoped record",
                "model_input": (
                    "Generation consumed this evidence packet under "
                    "evidence_record_char_limit="
                    f"{retrieval.get('evidence_record_char_limit')} and "
                    f"evidence_total_char_limit={retrieval.get('evidence_total_char_limit')}."
                ),
            },
            "generation": {
                "provider": result.get("provider") or request.get("provider"),
                "model": result.get("model") or request.get("model"),
                "model_identity": generation_model_identity,
                "service_identity": {
                    "provider": result.get("provider") or request.get("provider"),
                    "base_url": request.get("base_url"),
                    "app_version": APP_VERSION,
                    "credentials_recorded": False,
                },
                "model_configuration": generation_options,
            },
            "prompt_version": {
                "generation_contract": result.get("prompt_contract"),
                "query_contract": result.get("query_contract"),
                "pipeline": {
                    "pipeline_id": pipeline_info.get("pipeline_id"),
                    "pipeline_version": pipeline_info.get("pipeline_version"),
                    "pipeline_hash": pipeline_info.get("pipeline_hash"),
                },
                "payload_reference": "record.pipeline (resolved pipeline snapshot)",
            },
            "outputs": {
                "answer_chars": len(answer),
                "answer_sha256": hashlib.sha256(answer.encode("utf-8")).hexdigest(),
                "payload_reference": "record.text and record.raw_answer",
            },
            "validation": {
                "evidence_sufficiency": retrieval.get("evidence_sufficiency"),
                "claim_provenance": self._bounded(
                    result.get("claim_provenance")
                    if isinstance(result.get("claim_provenance"), dict)
                    else None
                ),
                "warnings": self._bounded(result.get("warnings")),
            },
            "grading": {
                "channel": f"grades history on response-cache record {response_record_id}",
                "packet_contract": GRADING_PACKET_CONTRACT,
                "note": (
                    "Each retained grade carries its own grading packet (the exact "
                    "delivered excerpt, declared bounds, exclusions, and grader "
                    "identity). Grading runs after this run is saved."
                ),
            },
            "advisory_channels": {
                "statement": (
                    "Thread history, response memory, and claim memory are advisory "
                    "steering channels. They are recorded separately from source "
                    "evidence and never become documentary support."
                ),
                "thread_context": {
                    "thread_id": thread_audit.get("thread_id"),
                    "turn_id": thread_audit.get("turn_id"),
                    "attempt": thread_audit.get("attempt"),
                    "context_consumed": thread_audit.get("context_consumed"),
                    "context_selection": {
                        key: (thread_audit.get("context_selection") or {}).get(key)
                        for key in ("strategy", "selected_turn_ids", "character_count")
                    } if isinstance(thread_audit.get("context_selection"), dict) else None,
                } if thread_audit else None,
                "memory": self._bounded(memory),
            },
            "protected_dependencies": {
                "corpus_snapshot": (
                    "corpus_snapshot.content_digest pins the exact searched rows; "
                    "publication_identity cites the R15 durable identities where resolvable."
                ),
                "evidence_records": (
                    "evidence.items pins each cited Record identity; the full text "
                    "payload lives in record.evidence under the same owner scope."
                ),
                "pipeline_definition": (
                    "prompt_version.pipeline pins the immutable resolved pipeline "
                    "version and hash."
                ),
            },
            "reproducibility": {
                "deterministic_generation": False,
                "statement": (
                    "This composition identifies the inputs and configuration of the "
                    "run. Model generation is stochastic: no byte-identical replay is "
                    "implied or guaranteed."
                ),
                "model_revision_limitations": (
                    []
                    if generation_model_identity.get("status") == "immutable_revision"
                    else [
                        generation_model_identity.get("limitation")
                        or "The generation model revision was not established."
                    ]
                ),
            },
        }

    @staticmethod
    def _evidence_packet_digest(evidence: list[dict[str, Any]]) -> dict[str, Any]:
        """A digest over the exact evidence packet the run generated from.

        Sorted (evidence_id, record_id, sha256(text)) rows make the digest
        independent of packet order; it identifies the model input without
        copying source text into the composition summary.
        """
        rows: list[tuple[str, str, str]] = []
        for item in evidence:
            record = item.get("record") if isinstance(item.get("record"), dict) else {}
            text = str(record.get("text") or "")
            rows.append((
                str(item.get("evidence_id") or ""),
                str(record.get("record_id") or ""),
                hashlib.sha256(text.encode("utf-8")).hexdigest(),
            ))
        rows.sort()
        hasher = hashlib.sha256()
        for evidence_id, record_id, text_digest in rows:
            hasher.update(evidence_id.encode("utf-8"))
            hasher.update(b"\0")
            hasher.update(record_id.encode("utf-8"))
            hasher.update(b"\0")
            hasher.update(text_digest.encode("ascii"))
            hasher.update(b"\n")
        return {
            "algorithm": "sha256",
            "hex": hasher.hexdigest(),
            "scope": "evidence_packet",
            "representation": "sorted(evidence_id + NUL + record_id + NUL + sha256(text) + LF)",
            "row_count": len(rows),
        }

    @_notes_collection_change("response_library")
    def update_response_cache_grade(
        self,
        response_record_id: str,
        grade: dict[str, Any],
        *,
        provider: str | None = None,
        model: str | None = None,
        generation_provider: str | None = None,
        generation_model: str | None = None,
        packet: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            collection = self.client.get_collection(name=self._RESPONSE_CACHE_STORAGE)
            payload = collection.get(
                ids=[response_record_id],
                include=["documents", "metadatas"],
            )
            decoded = self._decode_result(payload)
        except Exception as exc:
            raise ValueError("Cached RAG response was not found.") from exc
        if not decoded:
            raise ValueError("Cached RAG response was not found.")
        record = dict(decoded[0])
        clean = dict(record)
        chroma_id = str(clean.pop("_chroma_id", response_record_id))
        graded_at = datetime.now(UTC).isoformat()
        # One identity vocabulary for manual, automatic, and saved grades
        # (cELF remediation R26): same_model_as_generation stays the boolean
        # projection of the shared relation so existing readers keep working,
        # while the relation itself distinguishes unknown from different.
        # Callers may omit the generation identity; the saved response's own
        # provider/model is the fallback, exactly as before.
        effective_generation_provider = generation_provider or clean.get("provider")
        effective_generation_model = generation_model or clean.get("model")
        relation = grade_identity_relation(
            provider,
            model,
            effective_generation_provider,
            effective_generation_model,
        )
        entry: dict[str, Any] = {
            "graded_at": graded_at,
            "provider": provider,
            "model": model,
            "generation_provider": effective_generation_provider,
            "generation_model": effective_generation_model,
            "identity_relation": relation,
            "same_model_as_generation": relation == GRADE_IDENTITY_SAME,
            "result": grade,
        }
        if packet is not None:
            # The retained grading packet is the primary provenance record
            # (R26); the self-grading warning alone cannot substitute for it.
            entry["packet"] = packet
        history = list(clean.get("grades") or [])
        history.append(entry)
        clean["grades"] = history[-50:]
        clean["grade"] = grade
        clean["latest_grade"] = entry
        clean["updated_at"] = graded_at
        metadata = encode_metadata(
            clean,
            document_field="text",
            embedding_field="embedding",
        )
        metadata["_record_id"] = str(clean.get("record_id") or response_record_id)
        metadata["_document_field"] = "text"
        # Grade updates only change metadata. Supplying ``documents`` here makes
        # Chroma invoke the collection embedding function; the response cache uses
        # deterministic 64-D precomputed vectors, while Chroma's default embedding
        # function is 384-D. Metadata-only updates preserve the existing cache
        # vector and avoid dimension mismatch failures during RAG grading.
        collection.update(
            ids=[chroma_id],
            metadatas=[metadata],
        )
        return clean
