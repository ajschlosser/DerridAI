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

"""Record mutations and language synchronization for the vector store.

Why: every upsert, edit, patch, and delete changes scholarly state. Each
mutation must keep the per-work language children in sync and tell
realtime clients that the collection listing may be stale, because
corpus-derived caches and search indexes otherwise describe the old state.

How: WriteMixin carries these mutations on ChromaStore. The mutating
methods are wrapped with _notes_collection_change so the cache-clearing
and notification rule lives in one place; kernel access stays on self.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from .chroma_codecs import _JSON_PREFIX, decode_metadata, encode_metadata
from .chroma_realtime import _notes_collection_change
from .config import settings


class WriteMixin:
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
        UNTITLED_WORK: str
        embeddings: Any

        @classmethod
        def _record_language_codes(cls, value: Any) -> set[str]: ...
        @staticmethod
        def _storage_id_for_record(record: dict[str, Any], *, id_field: str, id_prefix: str | None) -> str: ...
        def _collection(self, name: str): ...
        def _embedding_spec(self, collection) -> tuple[str, str | None]: ...
        def _ensure_vector_dimension(self, collection, vectors: list[list[float]]) -> int | None: ...
        def _language_children(self, source_name: str) -> list[dict[str, Any]]: ...
        def _language_spec(self, collection) -> tuple[list[str], str, str | None]: ...
        def get_record(self, store: str, chroma_id: str, *, include_updates: bool=False) -> dict[str, Any] | None: ...


    @_notes_collection_change()
    def upsert_many(
        self,
        store: str,
        records: list[dict[str, Any]],
        *,
        document_field: str = "text",
        id_field: str = "record_id",
        embedding_field: str = "embedding",
        id_prefix: str | None = None,
        audit_entries_by_id: dict[str, list[dict[str, Any]]] | None = None,
        replace_updates_by_id: dict[str, list[dict[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        col = self._collection(store)
        provider, model = self._embedding_spec(col)
        audit_entries_by_id = audit_entries_by_id or {}
        replace_updates_by_id = replace_updates_by_id or {}
        if not records:
            return {"upserted": 0, "count": col.count()}

        total = 0
        for start in range(0, len(records), settings.api_batch_size):
            batch = records[start:start + settings.api_batch_size]
            ids: list[str] = []
            docs: list[str] = []
            logical_ids: list[str] = []

            for row, record in enumerate(batch, start=start + 1):
                raw_id = record.get(id_field)
                if raw_id is None or str(raw_id).strip() == "":
                    raise ValueError(f"Record {row} is missing '{id_field}'.")

                logical_id = str(record.get("record_id") or raw_id)
                storage_id = str(raw_id)
                chroma_id = f"{id_prefix}::{storage_id}" if id_prefix else storage_id
                ids.append(chroma_id)
                docs.append(str(record.get(document_field) or ""))
                logical_ids.append(logical_id)

            # Chroma metadata upserts replace the whole metadata object. Preserve
            # an existing encoded audit trail server-side when the incoming
            # operation intentionally omits ``updates``. This avoids round-
            # tripping the history through the browser/API while retaining it.
            existing_updates: dict[str, Any] = {}
            existing_updates_count: dict[str, int] = {}
            existing_update_histories: dict[str, list[dict[str, Any]]] = {}
            if ids:
                existing_payload = col.get(ids=ids, include=["metadatas"])
                for existing_id, metadata in zip(
                    existing_payload.get("ids") or [],
                    existing_payload.get("metadatas") or [],
                ):
                    if not isinstance(metadata, dict):
                        continue
                    key = str(existing_id)
                    if "updates" in metadata:
                        existing_updates[key] = metadata["updates"]
                    raw_count = metadata.get("_updates_count")
                    if isinstance(raw_count, (int, float)):
                        existing_updates_count[key] = int(raw_count)
                    if key in audit_entries_by_id:
                        decoded = decode_metadata(metadata).get("updates")
                        if isinstance(decoded, list):
                            existing_update_histories[key] = list(decoded)

            metas: list[dict[str, Any]] = []
            for record, chroma_id, logical_id in zip(batch, ids, logical_ids):
                metadata = encode_metadata(
                    record,
                    document_field=document_field,
                    embedding_field=embedding_field,
                )
                if chroma_id in replace_updates_by_id:
                    replacement = list(replace_updates_by_id.get(chroma_id) or [])
                    metadata["updates"] = _JSON_PREFIX + json.dumps(
                        replacement, ensure_ascii=False, separators=(",", ":")
                    )
                    metadata["_updates_count"] = len(replacement)
                elif chroma_id in audit_entries_by_id:
                    history = list(existing_update_histories.get(chroma_id) or [])
                    history.extend(audit_entries_by_id.get(chroma_id) or [])
                    metadata["updates"] = _JSON_PREFIX + json.dumps(
                        history, ensure_ascii=False, separators=(",", ":")
                    )
                    metadata["_updates_count"] = len(history)
                elif "updates" not in record and chroma_id in existing_updates:
                    metadata["updates"] = existing_updates[chroma_id]
                    if chroma_id in existing_updates_count:
                        metadata["_updates_count"] = existing_updates_count[chroma_id]
                metadata["_record_id"] = logical_id
                metadata["_document_field"] = document_field
                metas.append(metadata)

            vectors = self.embeddings.embed(
                docs,
                batch,
                embedding_field,
                provider=provider,
                model=model,
            )
            self._ensure_vector_dimension(col, vectors)
            col.upsert(
                ids=ids,
                documents=docs,
                metadatas=metas,
                embeddings=vectors,
            )
            total += len(batch)

        return {"upserted": total, "count": col.count()}

    @_notes_collection_change()
    def sync_language_children(
        self,
        source_name: str,
        records: list[dict[str, Any]],
        *,
        id_field: str = "record_id",
        id_prefix: str | None = None,
    ) -> dict[str, Any]:
        source = self._collection(source_name)
        _, source_role, _ = self._language_spec(source)
        if source_role != "primary":
            return {"source": source_name, "mirrored": {}, "record_routes": {}}

        children = self._language_children(source_name)
        if not children or not records:
            return {"source": source_name, "mirrored": {}, "record_routes": {}}

        ids = [
            self._storage_id_for_record(
                record,
                id_field=id_field,
                id_prefix=id_prefix,
            )
            for record in records
        ]
        payload = source.get(
            ids=ids,
            include=["documents", "metadatas", "embeddings"],
        )
        returned_ids = payload.get("ids") or []
        documents = payload.get("documents") or []
        metadatas = payload.get("metadatas") or []
        embeddings = payload.get("embeddings")
        embeddings_list = (
            embeddings.tolist()
            if hasattr(embeddings, "tolist")
            else embeddings
        ) or []

        source_rows: dict[str, dict[str, Any]] = {}
        for index, chroma_id in enumerate(returned_ids):
            source_rows[str(chroma_id)] = {
                "document": documents[index] if index < len(documents) else "",
                "metadata": metadatas[index] if index < len(metadatas) else {},
                "embedding": embeddings_list[index] if index < len(embeddings_list) else None,
            }

        record_by_id = {
            self._storage_id_for_record(record, id_field=id_field, id_prefix=id_prefix): record
            for record in records
        }
        record_routes: dict[str, list[str]] = {chroma_id: [] for chroma_id in ids}
        mirrored: dict[str, int] = {}

        for child in children:
            child_name = child["name"]
            child_codes = set(child.get("language_codes") or [])
            child_col = self._collection(child_name)
            matching_ids: list[str] = []

            for chroma_id in ids:
                record = record_by_id[chroma_id]
                language_value = record.get("document_language")
                if language_value is None:
                    language_value = record.get("document_languages")
                codes = self._record_language_codes(language_value)
                if codes & child_codes:
                    matching_ids.append(chroma_id)
                    record_routes[chroma_id].append(child_name)

            # Delete the current record versions from the child first. This keeps
            # language stores synchronized when a record's language metadata changes.
            child_col.delete(ids=ids)

            if matching_ids:
                child_col.upsert(
                    ids=matching_ids,
                    documents=[source_rows[chroma_id]["document"] for chroma_id in matching_ids],
                    metadatas=[source_rows[chroma_id]["metadata"] for chroma_id in matching_ids],
                    embeddings=[source_rows[chroma_id]["embedding"] for chroma_id in matching_ids],
                )
            mirrored[child_name] = len(matching_ids)

        return {
            "source": source_name,
            "mirrored": mirrored,
            "record_routes": record_routes,
        }

    def upsert_with_language_sync(
        self,
        store: str,
        records: list[dict[str, Any]],
        *,
        document_field: str = "text",
        id_field: str = "record_id",
        embedding_field: str = "embedding",
        id_prefix: str | None = None,
        mirror_languages: bool = True,
        audit_entries_by_id: dict[str, list[dict[str, Any]]] | None = None,
        replace_updates_by_id: dict[str, list[dict[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        result = self.upsert_many(
            store,
            records,
            document_field=document_field,
            id_field=id_field,
            embedding_field=embedding_field,
            id_prefix=id_prefix,
            audit_entries_by_id=audit_entries_by_id,
            replace_updates_by_id=replace_updates_by_id,
        )
        language_sync = (
            self.sync_language_children(
                store,
                records,
                id_field=id_field,
                id_prefix=id_prefix,
            )
            if mirror_languages
            else {"source": store, "mirrored": {}, "record_routes": {}}
        )
        return {**result, "language_sync": language_sync}

    @_notes_collection_change("corpus_records")
    def update_existing(
        self,
        store: str,
        chroma_id: str,
        record: dict[str, Any],
        *,
        document_field: str = "text",
        embedding_field: str = "embedding",
    ) -> dict[str, Any]:
        col = self._collection(store)
        provider, model = self._embedding_spec(col)
        existing = col.get(
            ids=[chroma_id],
            include=["documents", "metadatas", "embeddings"],
        )
        if not existing.get("ids"):
            raise KeyError(f"Record {chroma_id!r} was not found.")

        clean_record = {
            key: value
            for key, value in record.items()
            if key != "_chroma_id" and not key.startswith("_chroma_")
        }
        document = str(clean_record.get(document_field) or "")
        logical_id = clean_record.get("record_id")
        if logical_id is None:
            old_meta = decode_metadata((existing.get("metadatas") or [{}])[0])
            logical_id = old_meta.get("_record_id") or chroma_id

        metadata = encode_metadata(
            clean_record,
            document_field=document_field,
            embedding_field=embedding_field,
        )
        metadata["_record_id"] = str(logical_id)
        metadata["_document_field"] = document_field

        if provider == "precomputed" and not clean_record.get(embedding_field):
            existing_vectors = existing.get("embeddings")
            if existing_vectors is None or len(existing_vectors) == 0:
                raise ValueError(
                    "The existing record has no stored embedding and no "
                    f"'{embedding_field}' was supplied."
                )
            vector = [float(x) for x in existing_vectors[0]]
        else:
            vector = self.embeddings.embed(
                [document],
                [clean_record],
                embedding_field,
                provider=provider,
                model=model,
            )[0]

        col.upsert(
            ids=[chroma_id],
            documents=[document],
            metadatas=[metadata],
            embeddings=[vector],
        )
        return {
            "updated": chroma_id,
            "count": col.count(),
            "record": self.get_record(store, chroma_id, include_updates=False),
        }

    @_notes_collection_change("corpus_records")
    def patch_existing(
        self,
        store: str,
        chroma_id: str,
        changes: dict[str, Any],
        *,
        audit_entries: list[dict[str, Any]] | None = None,
        document_field: str = "text",
        embedding_field: str = "embedding",
    ) -> dict[str, Any]:
        """Patch only changed record fields while preserving omitted data.

        The browser never needs to round-trip a complete record merely to edit
        one field. Audit history is appended server-side from small delta
        entries, avoiding the historical O(n) ``updates`` payload on every edit.
        """
        existing = self.get_record(store, chroma_id, include_updates=True)
        if existing is None:
            raise KeyError(f"Record {chroma_id!r} was not found.")
        merged = {
            key: value
            for key, value in existing.items()
            if key != "_chroma_id" and not key.startswith("_chroma_")
        }
        merged.update(changes or {})
        if audit_entries:
            history = list(merged.get("updates") or [])
            history.extend(audit_entries)
            merged["updates"] = history
        return self.update_existing(
            store,
            chroma_id,
            merged,
            document_field=document_field,
            embedding_field=embedding_field,
        )

    @_notes_collection_change("corpus_records")
    def delete_record(self, store: str, chroma_id: str) -> None:
        self._collection(store).delete(ids=[chroma_id])

    @_notes_collection_change("corpus_records")
    def delete_record_with_language_sync(self, store: str, chroma_id: str) -> dict[str, Any]:
        collection = self._collection(store)
        _, role, _ = self._language_spec(collection)
        self.delete_record(store, chroma_id)
        mirrored: list[str] = []
        if role == "primary":
            for child in self._language_children(store):
                self._collection(child["name"]).delete(ids=[chroma_id])
                mirrored.append(child["name"])
        return {"deleted": chroma_id, "mirrored_deletes": mirrored}

    @_notes_collection_change("corpus_records")
    def delete_work_with_language_sync(self, store: str, work: str) -> dict[str, Any]:
        """Delete every record whose decoded ``work`` metadata equals ``work``.

        Primary collections mirror the deletion into generated language children.
        Returning counts makes destructive UI feedback deterministic and allows the
        caller to distinguish an already-absent work from a successful removal.
        """
        collection = self._collection(store)
        _, role, _ = self._language_spec(collection)
        untitled = str(work) == self.UNTITLED_WORK

        def work_ids(target: Any) -> list[str]:
            if not untitled:
                payload = target.get(where={"work": str(work)}, include=["metadatas"])
                return [str(value) for value in (payload.get("ids") or [])]
            # The UI groups records that have no ``work`` under one placeholder name, and Chroma
            # cannot filter on an absent key, so scan for records whose work is missing or blank.
            payload = target.get(include=["metadatas"])
            found = []
            for chroma_id, meta in zip(payload.get("ids") or [], payload.get("metadatas") or []):
                decoded = decode_metadata(meta or {})
                if not str(decoded.get("work") or "").strip() or decoded.get("work") == self.UNTITLED_WORK:
                    found.append(str(chroma_id))
            return found

        ids = work_ids(collection)
        if ids:
            collection.delete(ids=ids)

        mirrored: dict[str, int] = {}
        if role == "primary":
            for child in self._language_children(store):
                child_collection = self._collection(child["name"])
                child_ids = work_ids(child_collection)
                if child_ids:
                    child_collection.delete(ids=child_ids)
                mirrored[child["name"]] = len(child_ids)
        return {
            "work": str(work),
            "deleted": len(ids),
            "mirrored_deletes": mirrored,
        }
