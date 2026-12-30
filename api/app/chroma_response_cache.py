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
"""

from __future__ import annotations

import hashlib
import heapq
import re
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from .chroma_codecs import compact_nested_record_payloads, encode_metadata
from .chroma_realtime import _notes_collection_change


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
    ) -> dict[str, Any]:
        """Read one Response Library page without hydrating the whole cache.

        Chroma does not expose an order-by-created-at query. Scan metadata in
        bounded pages, retain only the newest ``offset + limit`` identifiers,
        then hydrate just the requested page. The large answer/evidence payloads
        therefore never scale with total response-cache size.
        """

        bounded_limit = max(1, int(limit))
        bounded_offset = max(0, int(offset))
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
            "total": total,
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
            "evidence_summary": compact_evidence,
            "evidence": evidence,
            "evidence_count": len(evidence),
            "elapsed_seconds": result.get("elapsed_seconds"),
            "rag_request": compact_request,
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
        entry = {
            "graded_at": graded_at,
            "provider": provider,
            "model": model,
            "generation_provider": generation_provider or clean.get("provider"),
            "generation_model": generation_model or clean.get("model"),
            "same_model_as_generation": bool(
                model
                and (generation_model or clean.get("model"))
                and str(model) == str(generation_model or clean.get("model"))
            ),
            "result": grade,
        }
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
