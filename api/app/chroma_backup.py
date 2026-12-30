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

"""Logical backup and restore, nuke, exports, and drift reporting.

Why: a corpus must survive machine moves and bad migrations. The logical
backup snapshots every collection as portable JSONL with embeddings
preserved; restore rebuilds collections from that snapshot; exports give
reviewers flat views of records and the publication site; drift reports
compare the store against its manifest.

How: BackupMixin carries these operations on ChromaStore. Destructive
paths (restore, nuke) are wrapped with _notes_collection_change, and
_backup_jsonable is a plain module-level helper with no store identity.
"""

from __future__ import annotations

import gc
import hashlib
import json
import logging
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .chroma_codecs import compact_record_payload, decode_metadata
from .chroma_realtime import _notes_collection_change
from .config import settings

logger = logging.getLogger(__name__)


def _backup_jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {
            str(key): _backup_jsonable(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_backup_jsonable(item) for item in value]
    if hasattr(value, "tolist"):
        return _backup_jsonable(value.tolist())
    return str(value)


class BackupMixin:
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
        _client: Any
        _path: Any

        @property
        def client(self): ...
        @property
        def mode(self) -> str: ...
        def _collection(self, name: str): ...
        def _http_display(self) -> str: ...
        def _manifest_spec(self, collection, *, collection_count: int | None=None, resolve_count: bool=True) -> dict[str, Any]: ...
        def _public_collection_name(self, collection) -> str: ...
        def _public_store(self, collection, *, include_count: bool=True) -> dict[str, Any]: ...
        def _storage_name(self, name: str) -> str: ...
        def get_records(self, store: str, *, limit: int=100, offset: int=0, work: str | None=None, sort_field: str | None=None, sort_dir: str='asc', filters: dict[str, str] | None=None, include_updates: bool=False) -> dict[str, Any]: ...


    def export_site_projection(
        self,
        store: str,
        works: Sequence[str],
    ) -> dict[str, Any]:
        """Export selected Works with their existing vectors for a static research site.

        This is a publication projection, not a new authoritative corpus. Records are
        decoded from the collection exactly as ordinary reads are, while embeddings
        remain a separate derived payload so callers cannot mistake them for scholarly
        Record metadata.
        """
        selected = {str(work).strip() for work in works if str(work).strip()}
        collection = self._collection(store)
        total = collection.count()
        output: list[dict[str, Any]] = []
        batch_size = min(1000, max(1, settings.api_batch_size * 4))
        for offset in range(0, total, batch_size):
            payload = collection.get(
                limit=min(batch_size, total - offset),
                offset=offset,
                include=["documents", "metadatas", "embeddings"],
            )
            ids = list(payload.get("ids") or [])
            documents = list(payload.get("documents") or [])
            metadatas = list(payload.get("metadatas") or [])
            raw_embeddings = payload.get("embeddings")
            if hasattr(raw_embeddings, "tolist"):
                raw_embeddings = raw_embeddings.tolist()
            embeddings = list(raw_embeddings or [])
            for index, chroma_id in enumerate(ids):
                metadata = decode_metadata(
                    metadatas[index] if index < len(metadatas) else {}
                )
                if selected and str(metadata.get("work") or "") not in selected:
                    continue
                document_field = metadata.pop("_document_field", "text")
                logical_id = metadata.pop("_record_id", None)
                record = dict(metadata)
                if logical_id is not None and "record_id" not in record:
                    record["record_id"] = logical_id
                record[document_field] = (
                    documents[index] if index < len(documents) else ""
                )
                record["_chroma_id"] = chroma_id
                output.append(
                    {
                        "record": compact_record_payload(record, include_updates=False),
                        "embedding": (
                            embeddings[index] if index < len(embeddings) else None
                        ),
                    }
                )
        return {"store": self._public_store(collection), "records": output}

    def export_records(
        self,
        store: str,
        *,
        work: str | None = None,
    ) -> list[dict[str, Any]]:
        total = self.get_records(
            store,
            limit=1,
            offset=0,
            work=work,
            include_updates=True,
        )["count"]
        output: list[dict[str, Any]] = []
        batch_size = min(1000, max(1, settings.api_batch_size * 4))
        for offset in range(0, total, batch_size):
            page = self.get_records(
                store,
                limit=batch_size,
                offset=offset,
                work=work,
                include_updates=True,
            )
            for record in page["records"]:
                clean = dict(record)
                clean.pop("_chroma_id", None)
                output.append(clean)
        return output

    def write_logical_backup(self, root: Path) -> list[dict[str, Any]]:
        """Write a portable, embedding-preserving Chroma snapshot under root."""
        chroma_root = root / "chroma"
        chroma_root.mkdir(parents=True, exist_ok=True)
        inventory: list[dict[str, Any]] = []
        collections = sorted(
            self.client.list_collections(),
            key=lambda item: (item.name if hasattr(item, "name") else str(item)).casefold(),
        )
        for index, item in enumerate(collections, start=1):
            name = item.name if hasattr(item, "name") else str(item)
            collection = self.client.get_collection(name=name)
            count = collection.count()
            file_name = f"collection-{index:05d}.jsonl"
            file_path = chroma_root / file_name
            raw_metadata = _backup_jsonable(dict(collection.metadata or {}))
            raw_configuration = _backup_jsonable(
                getattr(collection, "configuration", None)
            )
            with file_path.open("w", encoding="utf-8") as handle:
                for offset in range(0, count, 1000):
                    payload = collection.get(
                        limit=min(1000, count - offset),
                        offset=offset,
                        include=["documents", "metadatas", "embeddings"],
                    )
                    ids = list(payload.get("ids") or [])
                    docs = list(payload.get("documents") or [])
                    metas = list(payload.get("metadatas") or [])
                    embeddings = payload.get("embeddings")
                    if embeddings is None:
                        embeddings = [None] * len(ids)
                    else:
                        embeddings = _backup_jsonable(embeddings)
                    for row, chroma_id in enumerate(ids):
                        record = {
                            "id": str(chroma_id),
                            "document": docs[row] if row < len(docs) else None,
                            "metadata": metas[row] if row < len(metas) else None,
                            "embedding": embeddings[row] if row < len(embeddings) else None,
                        }
                        handle.write(json.dumps(
                            _backup_jsonable(record),
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ) + "\n")
            inventory.append({
                "name": self._public_collection_name(collection),
                "storage_name": name,
                "count": count,
                "metadata": raw_metadata,
                "configuration": raw_configuration,
                "file": f"chroma/{file_name}",
                "public": self._public_store(collection),
            })
        return inventory

    @staticmethod
    def _flush_logical_restore_batch(
        collection: Any,
        name: str,
        ids: list[str],
        docs: list[str | None],
        metas: list[dict[str, Any] | None],
        embeddings: list[list[float] | None],
    ) -> None:
        if not ids:
            return
        grouped: dict[tuple[bool, bool, bool], list[int]] = {}
        for row_index in range(len(ids)):
            key = (
                docs[row_index] is not None,
                metas[row_index] is not None,
                embeddings[row_index] is not None,
            )
            grouped.setdefault(key, []).append(row_index)
        for (has_doc, has_meta, has_embedding), indexes in grouped.items():
            kwargs: dict[str, Any] = {
                "ids": [ids[index] for index in indexes],
            }
            if has_doc:
                kwargs["documents"] = [docs[index] for index in indexes]
            if has_meta:
                kwargs["metadatas"] = [metas[index] for index in indexes]
            if has_embedding:
                kwargs["embeddings"] = [embeddings[index] for index in indexes]
            elif has_doc:
                raise ValueError(
                    f"Collection {name!r} backup row is missing its stored embedding; "
                    "restore refuses to silently re-embed it."
                )
            collection.add(**kwargs)
        ids.clear()
        docs.clear()
        metas.clear()
        embeddings.clear()

    @_notes_collection_change("response_library")
    def restore_logical_backup(
        self,
        root: Path,
        inventory: list[dict[str, Any]],
        *,
        replace: bool = True,
    ) -> dict[str, Any]:
        """Restore a logical Chroma snapshot, preserving stored embeddings exactly."""
        if replace:
            self.nuke()
        restored: list[dict[str, Any]] = []
        for entry in inventory:
            public_name = str(entry.get("name") or "").strip()
            name = str(entry.get("storage_name") or self._storage_name(public_name)).strip()
            relative_file = str(entry.get("file") or "").strip()
            if not name or not public_name or not relative_file:
                raise ValueError("Backup collection entry is missing name/file.")
            file_path = (root / relative_file).resolve()
            if not file_path.is_relative_to(root.resolve()) or not file_path.exists():
                raise ValueError(f"Backup collection payload is missing or unsafe: {relative_file}")
            metadata = entry.get("metadata")
            if metadata is not None and not isinstance(metadata, dict):
                raise ValueError(f"Collection metadata for {name!r} is invalid.")
            create_kwargs: dict[str, Any] = {
                "name": name,
                "metadata": metadata or None,
            }
            configuration = entry.get("configuration")
            if isinstance(configuration, dict) and configuration:
                create_kwargs["configuration"] = configuration
            try:
                collection = self.client.create_collection(**create_kwargs)
            except TypeError:
                # Chroma versions within the supported 1.x range do not all
                # expose collection configuration through the same constructor.
                create_kwargs.pop("configuration", None)
                collection = self.client.create_collection(**create_kwargs)
            ids: list[str] = []
            docs: list[str | None] = []
            metas: list[dict[str, Any] | None] = []
            embeddings: list[list[float] | None] = []

            with file_path.open("r", encoding="utf-8") as handle:
                for line_number, line in enumerate(handle, start=1):
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError as exc:
                        raise ValueError(
                            f"Invalid JSON in {relative_file} line {line_number}."
                        ) from exc
                    chroma_id = str(row.get("id") or "").strip()
                    if not chroma_id:
                        raise ValueError(
                            f"Missing Chroma ID in {relative_file} line {line_number}."
                        )
                    embedding = row.get("embedding")
                    if embedding is not None:
                        embedding = [float(value) for value in embedding]
                    ids.append(chroma_id)
                    docs.append(row.get("document"))
                    metas.append(row.get("metadata"))
                    embeddings.append(embedding)
                    if len(ids) >= 500:
                        self._flush_logical_restore_batch(
                            collection, name, ids, docs, metas, embeddings
                        )
                self._flush_logical_restore_batch(collection, name, ids, docs, metas, embeddings)
            actual = collection.count()
            expected = int(entry.get("count") or 0)
            if expected != actual:
                raise ValueError(
                    f"Collection {name!r} restored {actual} records; expected {expected}."
                )
            restored.append(self._public_store(collection))
        return {"collections": restored, "count": len(restored)}

    @_notes_collection_change("response_library")
    def nuke(self) -> dict[str, Any]:
        names: list[str] = []
        mode = self.mode
        try:
            names = [
                collection.name if hasattr(collection, "name") else str(collection)
                for collection in self.client.list_collections()
            ]
            for name in names:
                self.client.delete_collection(name=name)
        except Exception as exc:
            # Embedded NUKE still has a filesystem wipe as the authority.
            # An HTTP server has no local catalog to delete; fail visibly.
            if mode != "embedded":
                raise RuntimeError(
                    f"Could not reset the Chroma server: {exc}"
                ) from exc
        # Release chromadb's process-wide, path-keyed System before wiping
        # files. chromadb keeps SQLite handles alive in a shared system cache
        # until the client is explicitly closed; garbage collection never
        # releases it. Reopening a wiped path under that stale System makes
        # every later write fail with "attempt to write a readonly database"
        # until the process restarts — NUKE and full-restore runs must not
        # leave a live embedded server that way. Clients without close()
        # (test doubles) are skipped; a failed close is logged and the wipe
        # still proceeds, since the filesystem wipe is authoritative.
        try:
            close = getattr(self._client, "close", None)
            if callable(close):
                close()
        except Exception:
            logger.warning(
                "Could not close the Chroma client before the NUKE wipe",
                exc_info=True,
            )
        self._client = None
        gc.collect()

        if mode != "embedded":
            return {
                "deleted_collections": len(names),
                "removed_paths": 0,
                "mode": mode,
                "path": None,
                "url": self._http_display(),
            }

        root = Path(self._path)
        removed_paths = 0
        for child in list(root.iterdir()) if root.exists() else []:
            if child.name == ".gitkeep":
                continue
            try:
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()
                removed_paths += 1
            except OSError:
                # Collection deletion is the authoritative reset; stale files are
                # non-fatal and can be removed after the API container stops.
                pass
        root.mkdir(parents=True, exist_ok=True)
        return {
            "deleted_collections": len(names),
            "removed_paths": removed_paths,
            "mode": "embedded",
            "path": self._path,
            "url": None,
        }

    def drift_report(
        self,
        store: str,
        items: list[dict[str, str]],
    ) -> dict[str, Any]:
        """Compare a compact source fingerprint set with the indexed collection.

        The browser sends only stable storage ids plus content fingerprints. The
        server owns the comparison, including rows that disappeared from the
        source. Rows without fingerprints are classified as modified and rebuilt.
        """
        col = self._collection(store)
        requested: dict[str, str] = {}
        for item in items:
            item_id = str(item.get("id") or "").strip()
            fingerprint = str(item.get("fingerprint") or "").strip()
            if item_id and fingerprint:
                requested[item_id] = fingerprint
        if not requested:
            raise ValueError("At least one source id and fingerprint is required.")

        indexed: dict[str, str | None] = {}
        ids = list(requested)
        for start in range(0, len(ids), 500):
            payload = col.get(ids=ids[start:start + 500], include=["metadatas"])
            for chroma_id, metadata in zip(
                payload.get("ids") or [],
                payload.get("metadatas") or [],
            ):
                raw = (metadata or {}).get(self._RECORD_FINGERPRINT_KEY) if isinstance(metadata, dict) else None
                indexed[str(chroma_id)] = str(raw).strip() if raw else None

        added = [item_id for item_id in ids if item_id not in indexed]
        modified = [
            item_id for item_id in ids
            if item_id in indexed and indexed[item_id] != requested[item_id]
        ]
        unchanged = len(ids) - len(added) - len(modified)

        source_ids = set(ids)
        removed: list[str] = []
        # Chroma's get API is paged here so drift checks remain bounded in memory
        # to identifiers rather than full records or embeddings.
        total = col.count()
        for offset in range(0, total, 5000):
            payload = col.get(limit=min(5000, total - offset), offset=offset, include=[])
            for chroma_id in payload.get("ids") or []:
                value = str(chroma_id)
                if value not in source_ids:
                    removed.append(value)

        source_hasher = hashlib.sha256()
        for item_id in sorted(requested):
            source_hasher.update(item_id.encode("utf-8", errors="replace"))
            source_hasher.update(b"\0")
            source_hasher.update(requested[item_id].encode("utf-8", errors="replace"))
            source_hasher.update(b"\n")
        source_snapshot_hash = source_hasher.hexdigest()
        manifest = self._manifest_spec(col)
        stale_count = len(added) + len(modified) + len(removed)
        return {
            "store_name": store,
            "source_count": len(requested),
            "indexed_count": total,
            "added": len(added),
            "modified": len(modified),
            "removed": len(removed),
            "unchanged": unchanged,
            "stale": bool(stale_count),
            "stale_count": stale_count,
            "source_snapshot_hash": source_snapshot_hash,
            "manifest_snapshot_hash": manifest.get("source_snapshot_hash"),
            "samples": {
                "added": added[:100],
                "modified": modified[:100],
                "removed": removed[:100],
            },
        }
