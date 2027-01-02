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

"""Query and retrieval seam of the vector store.

Why: search, candidate selection, record retrieval, and inventory statistics
form the store's read path. Keeping that path separate from collection
administration and writes means it can be reviewed on its own.

How: QueryMixin carries the query methods verbatim; they reach shared state
through ``self`` and never import chroma_store.
"""

from __future__ import annotations

import copy
import heapq
import json
import math
import re
import time
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from .chroma_codecs import (
    _first_embedding_batch,
    compact_record_payload,
    decode_metadata,
)
from .config import settings
from .retrieval_selection import cosine_similarity, distance_to_relevance


class QueryMixin:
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
        _RECORD_FINGERPRINT_KEY: str
        _record_size_cache: dict[tuple[str, int, int], dict[str, int]]
        _research_filter_cache: dict[tuple[tuple[str, int], ...], tuple[float, dict[str, Any]]]
        _research_scope_cache: dict[tuple[int, tuple[str, ...]], list[dict[str, Any]]]
        embeddings: Any

        def _collection(self, name: str): ...
        def _distance_metric(self, collection) -> str | None: ...
        def _embedding_spec(self, collection) -> tuple[str, str | None]: ...
        def semantic_embedding_spec(self, collection) -> tuple[str, str | None]: ...


    def search(
        self,
        store: str,
        query: str,
        n_results: int,
        where: dict[str, Any] | None,
    ) -> list[dict[str, Any]]:
        col = self._collection(store)
        if col.count() == 0:
            return []
        provider, model = self.semantic_embedding_spec(col)
        vector = self.embeddings.embed_query(
            query,
            provider=provider,
            model=model,
        )
        payload = col.query(
            query_embeddings=[vector],
            n_results=min(n_results, col.count()),
            where=where,
            include=["documents", "metadatas", "distances"],
        )

        ids = (payload.get("ids") or [[]])[0]
        documents = (payload.get("documents") or [[]])[0]
        metadatas = (payload.get("metadatas") or [[]])[0]
        distances = (payload.get("distances") or [[]])[0]

        out = []
        for index, chroma_id in enumerate(ids):
            meta = decode_metadata(
                metadatas[index] if index < len(metadatas) else {}
            )
            document_field = meta.pop("_document_field", "text")
            logical_id = meta.pop("_record_id", None)
            record = dict(meta)
            if logical_id is not None and "record_id" not in record:
                record["record_id"] = logical_id
            record[document_field] = (
                documents[index] if index < len(documents) else ""
            )
            record["_chroma_id"] = chroma_id
            record = compact_record_payload(record, include_updates=False)
            out.append({
                "id": chroma_id,
                "distance": (
                    distances[index] if index < len(distances) else None
                ),
                "record": record,
            })
        return out


    def filter_search(
        self,
        store: str,
        n_results: int,
        where: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Return filter matches without decoding an unbounded native result set."""

        col = self._collection(store)
        where = where or {}
        contains_filters: dict[str, str] = {}
        native_where: dict[str, Any] = {}
        for field, value in where.items():
            if isinstance(value, dict) and "$contains" in value:
                contains_filters[field] = str(
                    value.get("$contains") or ""
                ).casefold()
            else:
                native_where[field] = value

        args: dict[str, Any] = {"include": ["documents", "metadatas"]}
        if native_where:
            args["where"] = native_where
        if not contains_filters:
            args["limit"] = n_results
            exact_rows = self._decode_result(col.get(**args))
            return [
                {
                    "id": row.get("_chroma_id") or row.get("record_id"),
                    "distance": None,
                    "record": row,
                }
                for row in exact_rows[:n_results]
            ]

        def matches(record: dict[str, Any]) -> bool:
            for field, needle in contains_filters.items():
                value = record.get(field)
                if isinstance(value, (list, tuple, set)):
                    values = [str(item).casefold() for item in value]
                    if needle not in values and not any(
                        needle in item for item in values
                    ):
                        return False
                elif isinstance(value, dict):
                    if needle not in " ".join(
                        f"{key} {item}"
                        for key, item in value.items()
                    ).casefold():
                        return False
                elif needle not in str(value or "").casefold():
                    return False
            return True

        # Contains filters target decoded metadata that Chroma may persist through
        # DerridAI's JSON metadata codec. Chroma cannot perform these comparisons
        # natively, but the API only needs the first n results in source order.
        # Scan bounded pages and stop as soon as that result window is full.
        rows: list[dict[str, Any]] = []
        scan_offset = 0
        page_size = 512
        while len(rows) < n_results:
            payload = col.get(
                **args,
                limit=page_size,
                offset=scan_offset,
            )
            ids = list(payload.get("ids") or [])
            if not ids:
                break
            for row in self._decode_result(payload):
                if matches(row):
                    rows.append(row)
                    if len(rows) >= n_results:
                        break
            scan_offset += len(ids)
            if len(ids) < page_size:
                break

        return [
            {
                "id": row.get("_chroma_id") or row.get("record_id"),
                "distance": None,
                "record": row,
            }
            for row in rows
        ]


    def keyword_search(
        self,
        store: str,
        query: str,
        n_results: int,
        where: dict[str, Any] | None = None,
        where_document: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Case-insensitive record-text search with metadata filtering.

        Chroma's ``$contains`` document filter is case-sensitive on some
        versions/backends. Researcher "Record search" is expected to behave
        like ordinary text search, so use the native filter as a fast path and
        transparently fall back to a bounded case-folded scan when necessary.
        """
        col = self._collection(store)
        needle = str(query or "").strip()
        args: dict[str, Any] = {"include": ["documents", "metadatas"], "limit": n_results}
        if where:
            args["where"] = where
        if where_document:
            args["where_document"] = where_document
        if not needle:
            rows = self._decode_result(col.get(**args))
            return [{"id": row.get("_chroma_id") or row.get("record_id"), "distance": None, "record": row} for row in rows]

        fast_args = dict(args)
        query_document_filter = {"$contains": needle}
        fast_args["where_document"] = (
            {"$and": [where_document, query_document_filter]}
            if where_document
            else query_document_filter
        )
        try:
            rows = self._decode_result(col.get(**fast_args))
        except Exception as exc:
            if not self._is_query_capability_error(exc):
                raise
            rows = []
        if rows:
            return [{"id": row.get("_chroma_id") or row.get("record_id"), "distance": None, "record": row} for row in rows[:n_results]]

        scan_args: dict[str, Any] = {"include": ["documents", "metadatas"]}
        if where:
            scan_args["where"] = where
        if where_document:
            scan_args["where_document"] = where_document
        # Preserve case-insensitive search semantics without ever materializing
        # the collection at once. Continue paging until enough matches are found
        # or the filtered collection is exhausted; the bound is peak page size,
        # not an arbitrary total-candidate cutoff that can hide valid matches.
        page_size = 512
        folded = needle.casefold()
        fallback_rows: list[dict[str, Any]] = []
        scan_offset = 0
        while len(fallback_rows) < n_results:
            try:
                payload = col.get(
                    **scan_args,
                    limit=page_size,
                    offset=scan_offset,
                )
            except Exception as exc:
                if self._is_query_capability_error(exc):
                    raise RuntimeError(
                        "The vector-store backend cannot perform the bounded "
                        "keyword-search fallback required for memory safety."
                    ) from exc
                raise
            ids = list(payload.get("ids") or [])
            if not ids:
                break
            documents = list(payload.get("documents") or [])
            for index, row in enumerate(self._decode_result(payload)):
                # Match the stored document text exactly like the native
                # $contains fast path. The document field name comes from each
                # record's collection contract, so never key on a fixed
                # "text" field: a custom document_field collection would
                # otherwise miss every fallback match.
                document_text = documents[index] if index < len(documents) else ""
                if folded in str(document_text or "").casefold():
                    fallback_rows.append(row)
                    if len(fallback_rows) >= n_results:
                        break
            scan_offset += len(ids)
            if len(ids) < page_size:
                break
        return [
            {
                "id": row.get("_chroma_id") or row.get("record_id"),
                "distance": None,
                "record": row,
            }
            for row in fallback_rows
        ]


    def lexical_search(
        self,
        store: str,
        query: str,
        n_results: int,
        where: dict[str, Any] | None = None,
        where_document: dict[str, Any] | None = None,
        *,
        candidate_pool_size: int | None = None,
    ) -> list[dict[str, Any]]:
        """Bounded BM25-style lexical ranking without materializing the corpus.

        Chroma does not expose a sparse/BM25 index in the local collection API.
        The previous implementation fetched and decoded as many as 20,000 full
        Records at once, then retained every document string and token list until
        ranking completed. Repeated Research runs therefore drove the API process
        to a new allocator high-water mark even after Python released the objects.

        This implementation pages through document text only. Metadata filters
        are still applied by Chroma, but large cELF metadata payloads (especially
        FieldAssertions and audit/provenance JSON) are never transferred for the
        lexical candidate scan. Only compact term-frequency statistics plus
        Chroma ids are retained, and complete Records are fetched for final top-N
        results after ranking. candidate_pool_size preserves a deeper scoring
        window without forcing every candidate in that window to become a fully
        hydrated Record.
        """

        query = str(query or "").strip()
        if not query:
            return self.keyword_search(
                store,
                query,
                n_results,
                where,
                where_document,
            )

        query_tokens = self._lexical_tokens(query)
        if not query_tokens:
            return self.keyword_search(
                store,
                query,
                n_results,
                where,
                where_document,
            )

        col = self._collection(store)
        query_terms = list(dict.fromkeys(query_tokens))
        term_indexes = {term: index for index, term in enumerate(query_terms)}
        document_frequencies = [0] * len(query_terms)
        total_length = 0
        document_count = 0
        folded_phrase = query.casefold()

        candidate_depth = max(
            max(1, int(n_results)),
            max(1, int(candidate_pool_size or n_results)),
        )
        scan_limit = min(max(candidate_depth * 100, 2000), 20000)
        page_size = min(
            scan_limit,
            max(1, min(int(settings.api_batch_size), 512)),
        )
        scan_args: dict[str, Any] = {}
        if where:
            scan_args["where"] = where
        if where_document:
            scan_args["where_document"] = where_document

        # (chroma id, document length, per-query-term frequencies,
        #  exact-phrase match, original scan ordinal)
        compact_candidates: list[
            tuple[str, int, tuple[int, ...], bool, int]
        ] = []
        offset = 0
        ordinal = 0
        while offset < scan_limit:
            requested = min(page_size, scan_limit - offset)
            page = col.get(
                **scan_args,
                include=["documents"],
                limit=requested,
                offset=offset,
            )
            ids = list(page.get("ids") or [])
            if not ids:
                break
            documents = list(page.get("documents") or [])

            for index, chroma_id in enumerate(ids):
                searchable = (
                    documents[index]
                    if index < len(documents)
                    else ""
                )
                folded = searchable.casefold()
                tokens = self._lexical_tokens(searchable)
                frequencies = [0] * len(query_terms)
                for token in tokens:
                    term_index = term_indexes.get(token)
                    if term_index is not None:
                        frequencies[term_index] += 1

                length = len(tokens)
                if length:
                    for term_index, frequency in enumerate(frequencies):
                        if frequency:
                            document_frequencies[term_index] += 1
                    total_length += length
                    document_count += 1
                    compact_candidates.append(
                        (
                            str(chroma_id),
                            length,
                            tuple(frequencies),
                            bool(folded_phrase and folded_phrase in folded),
                            ordinal,
                        )
                    )
                ordinal += 1

            returned = len(ids)
            offset += returned
            if returned < requested:
                break

        if not compact_candidates:
            return []

        avg_length = max(1.0, total_length / max(1, document_count))
        k1 = 1.2
        b = 0.75
        top_limit = max(1, int(n_results))
        # Heap entries are ordered from worst to best. For equal scores, later
        # source order is worse so stable ranking matches the previous sort.
        heap: list[tuple[float, int, str]] = []
        for (
            chroma_id,
            length,
            frequencies,
            phrase_match,
            source_ordinal,
        ) in compact_candidates:
            if length <= 0:
                continue
            score = 0.0
            for term_index, tf in enumerate(frequencies):
                if not tf:
                    continue
                df = document_frequencies[term_index]
                idf = max(
                    0.0,
                    math.log(
                        1.0
                        + (document_count - df + 0.5)
                        / (df + 0.5)
                    ),
                )
                denominator = tf + k1 * (
                    1.0 - b + b * length / avg_length
                )
                score += idf * (tf * (k1 + 1.0)) / max(denominator, 1e-9)
            if phrase_match:
                score += 2.5
            if score <= 0:
                continue

            entry = (score, -source_ordinal, chroma_id)
            if len(heap) < top_limit:
                heapq.heappush(heap, entry)
            elif entry > heap[0]:
                heapq.heapreplace(heap, entry)

        if not heap:
            return []

        ranked = sorted(
            heap,
            key=lambda item: (-item[0], -item[1]),
        )
        top_ids = [item[2] for item in ranked]
        payload = col.get(
            ids=top_ids,
            include=["documents", "metadatas"],
        )
        records_by_id = {
            str(row.get("_chroma_id") or row.get("record_id")): row
            for row in self._decode_result(payload)
        }
        return [
            {
                "id": chroma_id,
                "distance": None,
                "lexical_score": score,
                "record": records_by_id[chroma_id],
            }
            for score, _negative_ordinal, chroma_id in ranked
            if chroma_id in records_by_id
        ]


    def semantic_candidates(
        self,
        store: str,
        query: str,
        n_results: int,
        where: dict[str, Any] | None = None,
        where_document: dict[str, Any] | None = None,
        *,
        include_embeddings: bool = True,
    ) -> list[dict[str, Any]]:
        col = self._collection(store)
        count = col.count()
        if count == 0:
            return []
        provider, model = self.semantic_embedding_spec(col)
        distance_metric = self._distance_metric(col)
        vector = self.embeddings.embed_query(
            query,
            provider=provider,
            model=model,
        )
        include = ["documents", "metadatas", "distances"]
        if include_embeddings:
            include.append("embeddings")
        query_args: dict[str, Any] = {
            "query_embeddings": [vector],
            "n_results": min(max(1, n_results), count),
            "include": include,
        }
        if where:
            query_args["where"] = where
        if where_document:
            query_args["where_document"] = where_document
        payload = col.query(**query_args)
        ids = (payload.get("ids") or [[]])[0]
        documents = (payload.get("documents") or [[]])[0]
        metadatas = (payload.get("metadatas") or [[]])[0]
        distances = (payload.get("distances") or [[]])[0]
        embeddings = _first_embedding_batch(payload)
        output: list[dict[str, Any]] = []
        for index, chroma_id in enumerate(ids):
            meta = decode_metadata(
                metadatas[index] if index < len(metadatas) else {}
            )
            document_field = meta.pop("_document_field", "text")
            logical_id = meta.pop("_record_id", None)
            meta.pop(self._RECORD_FINGERPRINT_KEY, None)
            record = dict(meta)
            if logical_id is not None and "record_id" not in record:
                record["record_id"] = logical_id
            record[document_field] = (
                documents[index] if index < len(documents) else ""
            )
            record["_chroma_id"] = chroma_id
            record = compact_record_payload(record, include_updates=False)
            embedding = (
                embeddings[index]
                if index < len(embeddings)
                else None
            )
            output.append({
                "id": chroma_id,
                "record": record,
                "distance": (
                    float(distances[index])
                    if index < len(distances) and distances[index] is not None
                    else None
                ),
                "embedding": embedding if include_embeddings else None,
                "collection": store,
                "distance_metric": distance_metric,
                "relevance": distance_to_relevance(
                    distances[index] if index < len(distances) else None,
                    distance_metric,
                ),
            })
        return output


    def mmr_candidates(
        self,
        store: str,
        query: str,
        fetch_k: int,
        where: dict[str, Any] | None = None,
        where_document: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Dense candidates with embeddings and metric-aware relevance, for MMR selection.

        Selection itself belongs to the store-search pipeline's ``select.mmr`` stage.
        """

        col = self._collection(store)
        count = col.count()
        if count == 0:
            return []

        provider, model = self.semantic_embedding_spec(col)
        distance_metric = self._distance_metric(col)
        query_vector = self.embeddings.embed_query(
            query,
            provider=provider,
            model=model,
        )
        query_args: dict[str, Any] = {
            "query_embeddings": [query_vector],
            "n_results": min(fetch_k, count),
            "include": ["documents", "metadatas", "distances", "embeddings"],
        }
        if where:
            query_args["where"] = where
        if where_document:
            query_args["where_document"] = where_document
        payload = col.query(**query_args)
        ids = (payload.get("ids") or [[]])[0]
        docs = (payload.get("documents") or [[]])[0]
        metas = (payload.get("metadatas") or [[]])[0]
        distances = (payload.get("distances") or [[]])[0]
        embeddings = _first_embedding_batch(payload)

        candidates: list[dict[str, Any]] = []
        for index, chroma_id in enumerate(ids):
            meta = decode_metadata(metas[index] if index < len(metas) else {})
            document_field = meta.pop("_document_field", "text")
            logical_id = meta.pop("_record_id", None)
            record = dict(meta)
            if logical_id is not None and "record_id" not in record:
                record["record_id"] = logical_id
            record[document_field] = docs[index] if index < len(docs) else ""
            record["_chroma_id"] = chroma_id
            record = compact_record_payload(record, include_updates=False)
            distance = distances[index] if index < len(distances) else None
            candidates.append(
                {
                    "id": chroma_id,
                    "distance": distance,
                    "distance_metric": distance_metric,
                    "relevance": distance_to_relevance(distance, distance_metric),
                    "record": record,
                    "embedding": embeddings[index] if index < len(embeddings) else None,
                }
            )

        return candidates


    def get_records(
        self,
        store: str,
        *,
        limit: int = 100,
        offset: int = 0,
        work: str | None = None,
        sort_field: str | None = None,
        sort_dir: str = "asc",
        filters: dict[str, str] | None = None,
        include_updates: bool = False,
    ) -> dict[str, Any]:
        """Return one Record page without a collection-sized decoded working set."""

        col = self._collection(store)
        filters = {
            str(key): str(value)
            for key, value in (filters or {}).items()
            if str(value).strip()
        }

        def count_where(where: dict[str, Any]) -> int:
            total = 0
            scan_offset = 0
            page_size = 1000
            while True:
                payload = col.get(
                    where=where,
                    include=[],
                    limit=page_size,
                    offset=scan_offset,
                )
                ids = list(payload.get("ids") or [])
                total += len(ids)
                if len(ids) < page_size:
                    break
                scan_offset += len(ids)
            return total

        # Plain work-only browsing can stay fully delegated to Chroma. Counting
        # a filtered Work still pages ids only instead of materializing all of
        # that Work's metadata.
        if not filters and not sort_field:
            where = {"work": work} if work else None
            kwargs: dict[str, Any] = {
                "limit": limit,
                "offset": offset,
                "include": ["documents", "metadatas"],
            }
            if where:
                kwargs["where"] = where
            payload = col.get(**kwargs)
            count = count_where(where) if where else col.count()
            return {
                "records": self._decode_result(
                    payload,
                    include_updates=include_updates,
                ),
                "count": count,
                "limit": limit,
                "offset": offset,
                "work": work,
                "sort_field": sort_field,
                "sort_dir": sort_dir,
                "filters": filters,
            }

        def searchable(value: Any) -> str:
            if value is None:
                return ""
            if isinstance(value, (list, tuple, set)):
                return " ".join(searchable(item) for item in value)
            if isinstance(value, dict):
                return " ".join(
                    f"{key} {searchable(item)}"
                    for key, item in value.items()
                )
            return str(value)

        reverse = str(sort_dir).lower() == "desc"

        def sort_value(record: dict[str, Any]) -> tuple[int, int, Any]:
            value = record.get(sort_field) if sort_field else None
            if value is None:
                return (1, 2, "")
            if isinstance(value, bool):
                return (0, 0, 1.0 if value else 0.0)
            if isinstance(value, (int, float)):
                return (0, 0, float(value))
            return (0, 1, searchable(value).casefold())

        scan_kwargs: dict[str, Any] = {
            "include": ["documents", "metadatas"],
        }
        if work:
            scan_kwargs["where"] = {"work": work}

        scan_offset = 0
        page_size = 512
        matched_count = 0
        page_records: list[dict[str, Any]] = []
        sorted_window: list[dict[str, Any]] = []
        window_end = max(0, int(offset)) + max(0, int(limit))

        while True:
            payload = col.get(
                **scan_kwargs,
                limit=page_size,
                offset=scan_offset,
            )
            ids = list(payload.get("ids") or [])
            if not ids:
                break

            records = self._decode_result(
                payload,
                include_updates=include_updates,
            )
            for field, query in filters.items():
                needle = query.casefold().strip()
                records = [
                    record
                    for record in records
                    if needle in searchable(record.get(field)).casefold()
                ]

            previous_count = matched_count
            matched_count += len(records)
            if sort_field:
                if window_end:
                    sorted_window.extend(records)
                    sorted_window.sort(key=sort_value, reverse=reverse)
                    if len(sorted_window) > window_end:
                        del sorted_window[window_end:]
            elif records and window_end > offset:
                local_start = max(0, int(offset) - previous_count)
                local_end = min(
                    len(records),
                    window_end - previous_count,
                )
                if local_start < local_end:
                    page_records.extend(records[local_start:local_end])

            scan_offset += len(ids)
            if len(ids) < page_size:
                break

        if sort_field:
            page_records = sorted_window[offset:offset + limit]

        return {
            "records": page_records,
            "count": matched_count,
            "limit": limit,
            "offset": offset,
            "work": work,
            "sort_field": sort_field,
            "sort_dir": sort_dir,
            "filters": filters,
        }


    def get_record(
        self,
        store: str,
        chroma_id: str,
        *,
        include_updates: bool = False,
    ) -> dict[str, Any] | None:
        col = self._collection(store)
        payload = col.get(
            ids=[chroma_id],
            include=["documents", "metadatas"],
        )
        records = self._decode_result(payload, include_updates=include_updates)
        return records[0] if records else None


    def document_records(
        self,
        store: str,
        source_document_id: str,
    ) -> list[dict[str, Any]]:
        """Load same-document Records with a bounded Chroma working page."""

        source_id = str(source_document_id or "").strip()
        if not source_id:
            return []
        col = self._collection(store)
        page_size = 512

        for field in ("source_document_id", "source_asset_id"):
            records: list[dict[str, Any]] = []
            offset = 0
            try:
                while True:
                    payload = col.get(
                        where={field: source_id},
                        include=["documents", "metadatas"],
                        limit=page_size,
                        offset=offset,
                    )
                    ids = list(payload.get("ids") or [])
                    if not ids:
                        break
                    records.extend(
                        self._decode_result(
                            payload,
                            include_updates=False,
                        )
                    )
                    offset += len(ids)
                    if len(ids) < page_size:
                        break
            except Exception as exc:
                if not self._is_query_capability_error(exc):
                    raise
                continue
            if records:
                return records
        return []


    def record_size_stats(
        self,
        store: str,
        *,
        sample_size: int = 256,
    ) -> dict[str, int]:
        """Return a bounded robust Record-size sample for Research auto-sizing.

        This intentionally reads only document text, never embeddings or complete
        metadata. Results are cached until any vector-collection mutation.
        """

        col = self._collection(store)
        count = int(col.count())
        if count <= 0:
            return {"count": 0, "sample_count": 0, "median_record_chars": 0}

        bounded_sample = min(count, max(1, int(sample_size)))
        key = (str(store), count, bounded_sample)
        cached = self._record_size_cache.get(key)
        if cached is not None:
            return dict(cached)

        payload = col.get(limit=bounded_sample, include=["documents"])
        lengths = sorted(
            len(" ".join(str(document or "").split()))
            for document in (payload.get("documents") or [])
            if str(document or "").strip()
        )
        if not lengths:
            stats = {
                "count": count,
                "sample_count": 0,
                "median_record_chars": 0,
            }
        else:
            midpoint = len(lengths) // 2
            if len(lengths) % 2:
                median = lengths[midpoint]
            else:
                median = int(round((lengths[midpoint - 1] + lengths[midpoint]) / 2))
            stats = {
                "count": count,
                "sample_count": len(lengths),
                "median_record_chars": median,
            }
        self._record_size_cache[key] = stats
        return dict(stats)


    def work_stats(self, store: str) -> list[dict[str, Any]]:
        """Aggregate Work metadata without a collection-sized temporary payload.

        Only one value per Work/field is needed to decide whether that field is
        uniform or mixed. Keep that compact state while scanning Chroma in
        bounded pages instead of retaining every document and every distinct
        metadata value at once.
        """

        col = self._collection(store)
        fields = (
            "document_author",
            "year",
            "publication_year",
            "publisher",
            "publication_place",
            "translator",
            "edition",
            "isbn",
            "document_language",
            "original_language",
            "canonical_work_id",
            "full_citation",
            "cover_url",
        )
        grouped: dict[str, dict[str, Any]] = {}
        offset = 0
        page_size = 512

        while True:
            payload = col.get(
                include=["metadatas", "documents"],
                limit=page_size,
                offset=offset,
            )
            ids = list(payload.get("ids") or [])
            metadatas = list(payload.get("metadatas") or [])
            documents = list(payload.get("documents") or [])
            if not ids:
                break

            for index, metadata in enumerate(metadatas):
                decoded = decode_metadata(metadata or {})
                value = decoded.get("work")
                if value is None or not str(value).strip():
                    continue
                key = str(value)
                item = grouped.setdefault(
                    key,
                    {
                        "work": key,
                        "count": 0,
                        "total_words": 0,
                        "_values": {},
                        "_mixed": set(),
                    },
                )
                item["count"] += 1
                document = documents[index] if index < len(documents) else ""
                item["total_words"] += len(str(document or "").split())

                values = item["_values"]
                mixed = item["_mixed"]
                for field in fields:
                    if field in mixed:
                        continue
                    field_value = decoded.get(field)
                    if field_value is None or not str(field_value).strip():
                        continue
                    try:
                        token = json.dumps(
                            field_value,
                            ensure_ascii=False,
                            sort_keys=True,
                        )
                    except TypeError:
                        token = json.dumps(str(field_value), ensure_ascii=False)
                    prior = values.get(field)
                    if prior is None:
                        values[field] = token
                    elif prior != token:
                        values.pop(field, None)
                        mixed.add(field)

            offset += len(ids)
            if len(ids) < page_size:
                break

        output: list[dict[str, Any]] = []
        for work in sorted(grouped, key=str.casefold):
            item = grouped[work]
            result = {
                "work": work,
                "count": item["count"],
                "total_words": int(item.get("total_words") or 0),
                "average_record_length": round(
                    (item.get("total_words") or 0) / item["count"]
                )
                if item["count"]
                else 0,
            }
            for field in fields:
                if field in item["_mixed"]:
                    result[f"{field}_mixed"] = True
                elif field in item["_values"]:
                    result[field] = json.loads(item["_values"][field])
            output.append(result)
        return output


    def list_works(self, store: str) -> list[str]:
        return [item["work"] for item in self.work_stats(store)]


    def research_filter_inventory(self, names: list[str]) -> dict[str, Any]:
        from .research.research_filter_catalog import indexed_filter_inventory

        collections = [self._collection(name) for name in dict.fromkeys(names)]
        key = tuple((str(getattr(col, "id", name)), col.count()) for name, col in zip(dict.fromkeys(names), collections))
        epoch = getattr(self, "_research_filter_epoch", 0)
        cache = getattr(self, "_research_filter_cache", None)
        if cache is None:
            cache = self._research_filter_cache = {}
        cached = cache.get(key)
        if cached and time.monotonic() - cached[0] < 30:
            return copy.deepcopy(cached[1])
        result = indexed_filter_inventory(collections)
        if epoch == getattr(self, "_research_filter_epoch", 0):
            if len(cache) >= 8:
                cache.clear()
            cache[key] = (time.monotonic(), result)
        return copy.deepcopy(result)


    def research_scope_inventory(self, names: Sequence[str]) -> list[dict[str, Any]]:
        """Return compact Work/author scope labels without loading source documents.

        Research scope inference runs on every ordinary Research request. Calling
        work_stats() there is pathological because that method intentionally loads
        every document to compute word counts. This inventory reads only Chroma
        metadata in bounded pages and caches the small result until a collection
        mutation invalidates it.
        """

        unique_names = [
            str(name).strip()
            for name in dict.fromkeys(names)
            if str(name).strip()
        ]
        if not unique_names:
            return []

        collections = [self._collection(name) for name in unique_names]
        epoch = int(getattr(self, "_research_filter_epoch", 0))
        key = (
            epoch,
            tuple(
                str(getattr(collection, "id", name))
                for name, collection in zip(unique_names, collections)
            ),
        )
        cache = getattr(self, "_research_scope_cache", None)
        if cache is None:
            cache = self._research_scope_cache = {}
        cached = cache.get(key)
        if cached is not None:
            return copy.deepcopy(cached)

        from .research.research_semantics import source_author, source_work_label

        works: dict[str, set[str]] = {}
        page_size = max(1, min(int(settings.api_batch_size), 1000))
        for collection in collections:
            offset = 0
            while True:
                payload = collection.get(
                    include=["metadatas"],
                    limit=page_size,
                    offset=offset,
                )
                metadatas = payload.get("metadatas") or []
                if not metadatas:
                    break
                for metadata in metadatas:
                    raw_metadata = metadata or {}
                    # Chroma returns the whole metadata object even when documents
                    # are excluded. Decode only the fields needed for scope routing;
                    # audit histories and unrelated JSON metadata can themselves be
                    # large enough to create avoidable per-run allocation spikes.
                    record = decode_metadata({
                        field: raw_metadata[field]
                        for field in (
                            "work",
                            "document_author",
                            "field_assertions",
                            "current_field_assertions",
                        )
                        if field in raw_metadata
                    })
                    work = source_work_label(record)
                    if not work:
                        continue
                    authors = works.setdefault(work, set())
                    author = source_author(record)
                    if author:
                        authors.add(author)
                offset += len(metadatas)
                if len(metadatas) < page_size:
                    break

        result = [
            {
                "scope_label": work,
                "source_authors": sorted(authors),
            }
            for work, authors in sorted(
                works.items(),
                key=lambda item: item[0].casefold(),
            )
        ]
        if len(cache) >= 8:
            cache.clear()
        cache[key] = result
        return copy.deepcopy(result)


    def existing_ids(self, store: str, ids: list[str]) -> list[str]:
        col = self._collection(store)
        if not ids:
            return []
        found: list[str] = []
        for start in range(0, len(ids), 500):
            batch = ids[start:start + 500]
            payload = col.get(ids=batch, include=["metadatas"])
            found.extend(str(value) for value in (payload.get("ids") or []))
        return found


    def collection_count(self, name: str) -> int:
        """Count one selected collection after Research routing is resolved."""

        return int(self._collection(name).count())


    def _decode_result(
        self,
        payload: dict[str, Any],
        *,
        include_updates: bool = False,
    ) -> list[dict[str, Any]]:
        ids = payload.get("ids") or []
        docs = payload.get("documents") or []
        metas = payload.get("metadatas") or []
        out: list[dict[str, Any]] = []

        for index, chroma_id in enumerate(ids):
            meta = decode_metadata(
                metas[index] if index < len(metas) else {}
            )
            document_field = meta.pop("_document_field", "text")
            logical_id = meta.pop("_record_id", None)
            record = dict(meta)
            if logical_id is not None and "record_id" not in record:
                record["record_id"] = logical_id
            record[document_field] = (
                docs[index] if index < len(docs) else ""
            )
            record["_chroma_id"] = chroma_id
            out.append(compact_record_payload(record, include_updates=include_updates))
        return out


    @staticmethod
    def _is_query_capability_error(exc: Exception) -> bool:
        """Return True only for query-shape/capability failures with a safe scan fallback."""
        if isinstance(exc, (TypeError, ValueError)):
            return True
        name = exc.__class__.__name__.casefold()
        message = str(exc).casefold()
        if name in {"invalidargumenterror", "invalidwhereerror"}:
            return True
        mentions_feature = any(token in message for token in ("where_document", "$contains", "limit"))
        mentions_capability = any(token in message for token in ("unsupported", "not supported", "invalid", "unexpected"))
        return mentions_feature and mentions_capability


    @staticmethod
    def _cosine(a: list[float] | None, b: list[float] | None) -> float:
        """Compatibility wrapper around the shared cosine implementation."""

        return cosine_similarity(a, b)


    @staticmethod
    def _lexical_tokens(value: Any) -> list[str]:
        return [
            token
            for token in re.findall(r"[\w’'\-]+", str(value or "").casefold(), flags=re.UNICODE)
            if token
        ]
