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

The store write contract lives here too. ``store_record_write_errors``
validates one full Record (cELF core identity, source binding, strict types,
and the locked core vocabularies), and the patch seam refuses identity
patches, validates the merged Record, and keeps selected assertions in step
with edited values — all before any mutation. Rejections raise
``StoreRecordWriteError`` (or ``StaleRecordRevisionError``), which the store
routes translate into precise, content-free client errors.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from .chroma_codecs import (
    _INTERNAL_SYNC_FINGERPRINT_KEY,
    _JSON_PREFIX,
    decode_metadata,
    encode_metadata,
)
from .chroma_realtime import _notes_collection_change
from .config import settings
from .corpus.corpus_metadata import DISCOURSE_ROLES, REGION_TYPES, STANCE_VALUES
from .field_assertions import (
    HUMAN_ACTOR_TYPE,
    create_human_assertion,
    current_assertion_by_name,
    project_record_assertions,
)
from .llm import ARRAY_FIELDS, BOOLEAN_FIELDS, NUMBER_FIELDS, STRING_FIELDS
from .record_revision import declared_record_revision_or_none

# Record keys the server manages. Audit history and assertion state are
# derived server-side; underscore-prefixed keys are internal storage
# bookkeeping. None of them may be written from a client payload.
STORE_WRITE_MANAGED_KEYS = frozenset({
    "updates",
    "field_assertions",
    "current_field_assertions",
})

# Patch keys carrying a Record's identity or source provenance. Changing them
# through a generic patch would rebind or re-origin the Record without going
# through the segmentation and restructure paths that allocate them.
STORE_PATCH_IMMUTABLE_KEYS = frozenset({
    "record_id",
    "record_revision",
    "source_document_id",
    "source_asset_id",
    "source_unit_ids",
    "source_block_ids",
    "source_spans",
})

# The locked core fields whose vocabularies every schema shares. Profile
# schemas may refine guidance around these values, but the store boundary
# enforces the shared vocabulary so a controlled field cannot carry an
# arbitrary string.
_STORE_FIELD_VOCABULARIES: tuple[tuple[str, list[str]], ...] = (
    ("region_type", REGION_TYPES),
    ("discourse_role", DISCOURSE_ROLES),
    ("stance", STANCE_VALUES),
)


class StoreRecordWriteError(ValueError):
    """A store write was rejected before any mutation.

    ``errors`` are precise and client-safe: they name fields and
    requirements, never submitted Record content or source text.
    """

    def __init__(self, errors: Iterable[str]) -> None:
        self.errors = [str(item) for item in errors if str(item).strip()]
        super().__init__("; ".join(self.errors))


class StaleRecordRevisionError(StoreRecordWriteError):
    """The edit pinned a Record revision the stored Record no longer has."""


def store_managed_key_errors(keys: Iterable[str]) -> list[str]:
    """Refuse client writes to server-managed Record keys."""
    return [
        f"'{key}' is server-managed (audit history, assertion state, or internal "
        "storage bookkeeping) and cannot be submitted."
        for key in sorted(
            {
                str(item)
                for item in keys
                if str(item).startswith("_") or str(item) in STORE_WRITE_MANAGED_KEYS
            }
        )
    ]


def store_patch_immutable_key_errors(changes: dict[str, Any]) -> list[str]:
    """Refuse patches that would change a Record's identity or source provenance."""
    return [
        f"'{key}' identifies the Record or its source provenance and cannot be "
        "changed by a patch."
        for key in sorted(str(item) for item in changes if str(item) in STORE_PATCH_IMMUTABLE_KEYS)
    ]


def store_record_write_errors(record: dict[str, Any]) -> list[str]:
    """Validate one full Record against the store write contract.

    Covers the cELF core invariants (CORE-ID-003/004: Record identity, source
    binding, non-empty text, and SourceSpans that all identify the Record's
    own SourceDocument), strict JSON types for DerridAI's declared field
    types, and the locked core vocabularies. Messages name fields and
    requirements; they never echo submitted content.
    """
    errors: list[str] = []
    record_id = record.get("record_id")
    if not isinstance(record_id, str) or not record_id.strip():
        errors.append("record_id is required and must be a non-empty string.")
    source_document_id = record.get("source_document_id")
    if not isinstance(source_document_id, str) or not source_document_id.strip():
        errors.append("source_document_id is required and must be a non-empty string.")
    text = record.get("text")
    if not isinstance(text, str) or not text.strip():
        errors.append("text is required and must be a non-empty string.")
    revision = record.get("record_revision")
    if revision is not None and (
        isinstance(revision, bool) or not isinstance(revision, int) or revision < 1
    ):
        errors.append("record_revision must be an integer of at least 1 when present.")
    spans = record.get("source_spans")
    if not isinstance(spans, list) or not spans:
        errors.append("source_spans is required and must list at least one SourceSpan.")
    else:
        for index, span in enumerate(spans):
            if not isinstance(span, dict):
                errors.append(f"source_spans[{index}] must be an object.")
                continue
            span_document = str(span.get("source_document_id") or "").strip()
            if not span_document:
                errors.append(f"source_spans[{index}].source_document_id is required.")
            elif source_document_id and span_document != str(source_document_id).strip():
                errors.append(
                    f"source_spans[{index}].source_document_id must match the "
                    "Record's source_document_id."
                )
    errors.extend(_store_field_type_errors(record))
    errors.extend(_store_field_vocabulary_errors(record))
    return errors


def _store_field_type_errors(record: dict[str, Any]) -> list[str]:
    """A string is not a Boolean, a number is not a string, and so on.

    The declared field types are the ones DerridAI already uses to audit
    proposed Record changes; the write path applies the same contract.
    """
    errors: list[str] = []
    for field in sorted(set(record) & BOOLEAN_FIELDS):
        value = record[field]
        if value is not None and not isinstance(value, bool):
            errors.append(
                f"'{field}' must be a JSON boolean (true or false), "
                f"not {type(value).__name__}."
            )
    for field in sorted(set(record) & NUMBER_FIELDS):
        value = record[field]
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, (int, float))
        ):
            errors.append(f"'{field}' must be a JSON number, not {type(value).__name__}.")
    for field in sorted(set(record) & STRING_FIELDS):
        value = record[field]
        if value is not None and not isinstance(value, str):
            errors.append(f"'{field}' must be a JSON string, not {type(value).__name__}.")
    for field in sorted(set(record) & ARRAY_FIELDS):
        value = record[field]
        if value is not None and not isinstance(value, list):
            errors.append(f"'{field}' must be a JSON list, not {type(value).__name__}.")
    return errors


def _store_field_vocabulary_errors(record: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    for field, allowed in _STORE_FIELD_VOCABULARIES:
        value = record.get(field)
        if value is None:
            continue
        if not isinstance(value, str) or value not in allowed:
            errors.append(f"'{field}' must be one of: {', '.join(allowed)}.")
    return errors


def _server_generated_audit_entries(
    existing: dict[str, Any],
    changes: dict[str, Any],
    actor: str,
) -> list[dict[str, Any]]:
    """Build the reviewer delta when an edit arrives without client audit entries.

    One entry per genuinely changed field, carrying the pre-edit value so the
    original state stays reconstructable (CORE-007) even when the client
    supplied nothing.
    """
    timestamp = datetime.now(UTC).isoformat()
    batch_id = f"server-{uuid.uuid4().hex}"
    entries: list[dict[str, Any]] = []
    for field, new_value in changes.items():
        old_value = existing.get(field)
        if old_value == new_value:
            continue
        entries.append({
            "field_name": str(field),
            "old_value": old_value,
            "new_value": new_value,
            "timestamp": timestamp,
            "source": "server",
            "batch_id": batch_id,
            "initiated_by": actor,
        })
    return entries


def _normalize_audit_entries(
    entries: list[dict[str, Any]] | None,
    actor: str | None,
) -> list[dict[str, Any]]:
    """Fill in missing actor and timestamp server-side; never rewrite a supplied actor.

    The route layer already refuses entries whose ``initiated_by`` disagrees
    with the authenticated administrator, so this pass only completes entries
    that arrived without attribution.
    """
    normalized: list[dict[str, Any]] = []
    for entry in entries or []:
        item = dict(entry)
        if actor and not item.get("initiated_by"):
            item["initiated_by"] = actor
        if not item.get("timestamp"):
            item["timestamp"] = datetime.now(UTC).isoformat()
        normalized.append(item)
    return normalized


def _supersede_diverged_assertions(
    merged: dict[str, Any],
    existing: dict[str, Any],
    changes: dict[str, Any],
) -> None:
    """Keep selected assertions in step with edited field values.

    A direct store edit that changes a field whose current assertion still
    describes the old value would silently diverge the projected Record from
    its canonical assertion account. Each such field is superseded with a
    human override, then the projection is re-materialized. A field without a
    selected assertion cannot diverge and is left untouched.

    Per D08 the assertion records the decision ROLE, never the editing
    administrator's identity: assertion containers are declared provenance
    that publications carry through, while the edit identity stays in the
    audit trail (internal store).
    """
    superseded = False
    for field, new_value in changes.items():
        old_value = existing.get(field)
        if old_value == new_value:
            continue
        prior = current_assertion_by_name(merged, str(field))
        if prior is None or prior.value == new_value:
            continue
        create_human_assertion(
            merged,
            str(field),
            new_value,
            supersedes=prior,
            override=True,
            actor=HUMAN_ACTOR_TYPE,
            reason="Reviewer override through the store record API.",
        )
        superseded = True
    if superseded:
        project_record_assertions(merged)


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
        def semantic_embedding_spec(self, collection) -> tuple[str, str | None]: ...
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
        provider, model = self.semantic_embedding_spec(col)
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

            # Preserve an existing encoded audit trail server-side when the
            # incoming operation intentionally omits ``updates``: the history
            # never round-trips through the browser/API. The explicit copy
            # keeps that deterministic whether the Chroma engine merges or
            # replaces metadata objects on upsert (current releases merge, so
            # omitted keys otherwise survive on their own).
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
        provider, model = self.semantic_embedding_spec(col)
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
        # The row's source-sync fingerprint is storage bookkeeping: reads strip
        # it from projected records, so a patch merge never carries it. Preserve
        # it across edits when the caller supplied none — the same way the
        # upsert path preserves existing audit history — because dropping it
        # here would flip drift detection to "modified" on every server-side
        # edit even though the browser source has not changed.
        if _INTERNAL_SYNC_FINGERPRINT_KEY not in clean_record:
            raw_existing = (existing.get("metadatas") or [{}])[0]
            stored_fingerprint = (
                raw_existing.get(_INTERNAL_SYNC_FINGERPRINT_KEY)
                if isinstance(raw_existing, dict)
                else None
            )
            if isinstance(stored_fingerprint, str) and stored_fingerprint.strip():
                metadata[_INTERNAL_SYNC_FINGERPRINT_KEY] = stored_fingerprint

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
        expected_record_revision: int | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        """Patch only changed record fields while preserving omitted data.

        The browser never needs to round-trip a complete record merely to edit
        one field. Audit history is appended server-side from small delta
        entries, avoiding the historical O(n) ``updates`` payload on every edit.

        Every rejection happens before any mutation: identity and provenance
        keys are immutable here, an expected revision that no longer matches
        is a conflict, the merged Record must satisfy the store write
        contract, and an edit whose selected assertion would silently diverge
        supersedes that assertion with a server-attributed human override.
        An edit with no client audit entries still records the reviewer delta.
        A committed content change advances ``record_revision``; a patch that
        changes nothing authoritative keeps it.
        """
        existing = self.get_record(store, chroma_id, include_updates=True)
        if existing is None:
            raise KeyError(f"Record {chroma_id!r} was not found.")
        # The store write contract makes record_revision optional ("must be an
        # integer of at least 1 when present"), so absence is a legal state
        # here, not a defect (owner ruling D26): a conflict check against an
        # expected revision still fails when the record declares none, and a
        # substantive patch never mints a first revision for it.
        current_revision = declared_record_revision_or_none(existing, operation="this store edit")
        if expected_record_revision is not None:
            if current_revision is None:
                raise StaleRecordRevisionError([
                    "This Record declares no revision; the edit expected "
                    f"revision {int(expected_record_revision)}. Reload the Record and retry."
                ])
            if int(expected_record_revision) != current_revision:
                raise StaleRecordRevisionError([
                    f"This Record is at revision {current_revision}; the edit expected "
                    f"revision {int(expected_record_revision)}. Reload the Record and retry."
                ])
        reserved = store_patch_immutable_key_errors(changes or {}) + store_managed_key_errors(
            (changes or {}).keys()
        )
        if reserved:
            raise StoreRecordWriteError(reserved)
        merged = {
            key: value
            for key, value in existing.items()
            if key != "_chroma_id" and not key.startswith("_chroma_")
        }
        merged.update(changes or {})
        contract_errors = store_record_write_errors(merged)
        if contract_errors:
            raise StoreRecordWriteError(contract_errors)
        _supersede_diverged_assertions(merged, existing, changes or {})
        # Revision discipline (cELF CORE-ID-006): a committed edit that changes
        # authoritative content — including an assertion supersede — advances
        # the revision so evidence pins bound to the previous state become
        # visibly stale. Audit history (`updates`) is provenance, not
        # authoritative state, and a true no-op patch changes nothing.
        def _substantive(row: dict[str, Any]) -> dict[str, Any]:
            return {
                key: value
                for key, value in row.items()
                if key != "updates" and not key.startswith("_chroma_")
            }

        if json.dumps(
            _substantive(existing), sort_keys=True, default=str
        ) != json.dumps(_substantive(merged), sort_keys=True, default=str):
            # Only a record that declares a revision has one to advance; an
            # absent revision stays absent rather than being minted here.
            if current_revision is not None:
                merged["record_revision"] = current_revision + 1
        entries = _normalize_audit_entries(audit_entries, actor)
        if not entries and actor:
            entries = _server_generated_audit_entries(existing, changes or {}, actor)
        if entries:
            history = list(merged.get("updates") or [])
            history.extend(entries)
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
