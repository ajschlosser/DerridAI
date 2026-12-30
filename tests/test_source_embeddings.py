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

from __future__ import annotations

from types import SimpleNamespace

import app.source.source_embeddings as source_embeddings
import numpy as np
import pytest
from app.source.source_embeddings import (
    SourceEmbeddingProjection,
    embedding_identity,
    source_unit_identity,
)


class FakeEmbeddings:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def embed(self, texts, records, field, *, provider=None, model=None):
        self.calls.append(list(texts))
        return [[float(index + 1)] for index, _ in enumerate(texts)]


class FakeStore:
    def __init__(self) -> None:
        self.embeddings = FakeEmbeddings()


def block(block_id: str, text: str) -> dict[str, str]:
    return {"block_id": block_id, "text": text}


def test_source_unit_identity_is_stable_but_embedding_identity_tracks_content_and_contract():
    stable = source_unit_identity("doc-1", "block-1")
    assert stable == source_unit_identity("doc-1", "block-1")
    assert stable != source_unit_identity("doc-1", "block-2")

    original = embedding_identity("doc-1", "block-1", "Original text.", provider="ollama", model="m")
    changed_text = embedding_identity("doc-1", "block-1", "Changed text.", provider="ollama", model="m")
    changed_model = embedding_identity("doc-1", "block-1", "Original text.", provider="ollama", model="m2")
    assert original != changed_text
    assert original != changed_model


def test_projection_reuses_unchanged_vectors_and_invalidates_changed_content():
    store = FakeStore()
    projection = SourceEmbeddingProjection(store)
    source = [block("b1", "Repeated source text."), block("b2", "Repeated source text.")]

    first = projection.sync("doc-1", source, provider="ollama", model="m")
    second = projection.sync("doc-1", source, provider="ollama", model="m")

    assert first["embedded"] == 1
    assert second["embedded"] == 0
    assert second["reused"] == 2
    assert store.embeddings.calls == [["Repeated source text."]]

    changed = projection.sync(
        "doc-1",
        [block("b1", "A revised source text."), source[1]],
        provider="ollama",
        model="m",
    )
    assert changed["embedded"] == 1
    assert store.embeddings.calls == [["Repeated source text."], ["A revised source text."]]


def test_projection_embedding_contract_change_invalidates_cached_vectors():
    store = FakeStore()
    projection = SourceEmbeddingProjection(store)
    source = [block("b1", "Source text.")]

    projection.sync("doc-1", source, provider="ollama", model="m")
    result = projection.sync("doc-1", source, provider="ollama", model="new-model")

    assert result["embedded"] == 1
    assert len(store.embeddings.calls) == 2


def test_fallback_projection_preserves_previous_rows_when_embedding_refresh_fails():
    store = FakeStore()
    projection = SourceEmbeddingProjection(store)
    projection.sync(
        "doc-1",
        [block("old", "Previous source text.")],
        provider="ollama",
        model="m",
    )

    def fail_embedding(*args, **kwargs):
        raise RuntimeError("simulated embedding failure")

    store.embeddings.embed = fail_embedding

    with pytest.raises(RuntimeError, match="simulated embedding failure"):
        projection.sync(
            "doc-1",
            [block("new", "Replacement source text.")],
            provider="ollama",
            model="m",
        )

    assert set(
        projection.embeddings_for(
            "doc-1",
            ["old", "new"],
            provider="ollama",
            model="m",
        )
    ) == {"old"}


def test_complete_snapshot_prunes_removed_source_units():
    store = FakeStore()
    projection = SourceEmbeddingProjection(store)
    projection.sync(
        "doc-1",
        [block("b1", "Keep this."), block("b2", "Remove this.")],
        provider="ollama",
        model="m",
    )

    result = projection.sync(
        "doc-1",
        [block("b1", "Keep this.")],
        provider="ollama",
        model="m",
    )

    assert result["deleted"] == 1
    assert set(projection.embeddings_for("doc-1", ["b1", "b2"], provider="ollama", model="m")) == {"b1"}


class FakeChromaCollection:
    """Mimics real chromadb: `.get(include=["embeddings"])` returns a numpy array,
    whose truth value is ambiguous under `or []` for more than one row."""

    def __init__(self, rows: list[dict[str, object]]) -> None:
        self._rows = rows

    def get(self, *, where, include, ids=None):
        return {
            "ids": [row["id"] for row in self._rows],
            "metadatas": [row["metadata"] for row in self._rows],
            "embeddings": np.array([row["embedding"] for row in self._rows]),
        }


def test_embeddings_for_handles_numpy_embeddings_array_from_real_chroma():
    store = FakeStore()
    projection = SourceEmbeddingProjection(store)
    projection._collection = lambda provider, model: FakeChromaCollection([
        {"id": "e1", "metadata": {"source_unit_id": "b1"}, "embedding": [1.0, 2.0]},
        {"id": "e2", "metadata": {"source_unit_id": "b2"}, "embedding": [3.0, 4.0]},
    ])

    vectors = projection.embeddings_for("doc-1", ["b1", "b2"], provider="ollama", model="m")

    assert vectors == {"b1": [1.0, 2.0], "b2": [3.0, 4.0]}


class BatchLimitedClient:
    def __init__(self, max_batch_size: int) -> None:
        self._max_batch_size = max_batch_size

    def get_max_batch_size(self) -> int:
        return self._max_batch_size


class BatchLimitedCollection:
    def __init__(self, max_batch_size: int) -> None:
        self.max_batch_size = max_batch_size
        self.rows: dict[str, dict[str, object]] = {}
        self.upsert_batch_sizes: list[int] = []
        self.delete_batch_sizes: list[int] = []
        self.fail_upserts = False
        self.get_requests: list[dict[str, object]] = []
        self.returned_rows = 0

    def get(self, *, where, include, ids=None):
        self.get_requests.append({"ids": ids, "include": include})
        document_id = str(where.get("source_document_id") or "")
        matching = [
            (storage_id, row)
            for storage_id, row in self.rows.items()
            if str((row.get("metadata") or {}).get("source_document_id") or "") == document_id
            and (ids is None or storage_id in ids)
        ]
        self.returned_rows += len(matching)
        return {
            "ids": [storage_id for storage_id, _ in matching],
            "metadatas": [row["metadata"] for _, row in matching],
            "embeddings": [row["embedding"] for _, row in matching],
        }

    def upsert(self, *, ids, documents, metadatas, embeddings):
        if len(ids) > self.max_batch_size:
            raise ValueError(
                f"Batch size of {len(ids)} is greater than max batch size of {self.max_batch_size}"
            )
        if self.fail_upserts:
            raise RuntimeError("simulated upsert failure")
        self.upsert_batch_sizes.append(len(ids))
        for storage_id, document, metadata, embedding in zip(
            ids, documents, metadatas, embeddings
        ):
            self.rows[str(storage_id)] = {
                "document": document,
                "metadata": dict(metadata),
                "embedding": list(embedding),
            }

    def delete(self, *, ids):
        if len(ids) > self.max_batch_size:
            raise ValueError(
                f"Batch size of {len(ids)} is greater than max batch size of {self.max_batch_size}"
            )
        self.delete_batch_sizes.append(len(ids))
        for storage_id in ids:
            self.rows.pop(str(storage_id), None)


class BatchLimitedStore(FakeStore):
    def __init__(self, max_batch_size: int) -> None:
        super().__init__()
        self.collection = BatchLimitedCollection(max_batch_size)
        self.client = BatchLimitedClient(max_batch_size)


def batch_limited_projection(store: BatchLimitedStore) -> SourceEmbeddingProjection:
    projection = SourceEmbeddingProjection(store)
    projection._collection = lambda provider, model: store.collection
    return projection


@pytest.mark.parametrize("size", [1000, 10000])
def test_partial_source_cache_reads_only_requested_units(size):
    store = BatchLimitedStore(max_batch_size=3)
    projection = batch_limited_projection(store)
    source = [block(f"b{index}", f"Source text {index}.") for index in range(size)]
    projection.sync("doc-1", source, provider="ollama", model="m")
    expected = {
        f"b{index}": store.collection.rows[source_unit_identity("doc-1", f"b{index}")]["embedding"]
        for index in range(5)
    }
    store.collection.get_requests.clear()
    store.collection.returned_rows = 0
    store.embeddings.calls.clear()

    result = projection.sync("doc-1", source[:5], provider="ollama", model="m", prune=False)
    vectors = projection.embeddings_for(
        "doc-1", [*expected, "b0", "missing"], provider="ollama", model="m",
    )

    assert vectors == expected
    assert result["reused"] == 5
    assert result["embedded"] == result["deleted"] == 0
    assert store.embeddings.calls == []
    assert store.collection.returned_rows == 10
    assert len(store.collection.get_requests) == 4
    assert all(0 < len(request["ids"]) <= 3 for request in store.collection.get_requests)
    assert len(store.collection.rows) == size


def test_empty_source_vector_selection_does_not_open_collection():
    projection = SourceEmbeddingProjection(FakeStore())

    def unexpected_collection(*args):
        pytest.fail("Empty selection must not open or rebuild the collection.")

    projection._collection = unexpected_collection
    assert projection.embeddings_for("doc-1", ["", " "]) == {}


def test_partial_sync_changes_only_selected_document_units():
    store = BatchLimitedStore(max_batch_size=3)
    projection = batch_limited_projection(store)
    for document in ("doc-1", "doc-2"):
        projection.sync(
            document, [block("b1", "Original."), block("b2", "Keep.")],
            provider="ollama", model="m",
        )
    unchanged = {
        key: row for key, row in store.collection.rows.items()
        if key != source_unit_identity("doc-1", "b1")
    }
    store.embeddings.calls.clear()
    result = projection.sync(
        "doc-1", [block("b1", "Changed.")], provider="ollama", model="m", prune=False,
    )
    assert result["embedded"] == result["upserted"] == 1
    assert result["deleted"] == 0
    assert store.embeddings.calls == [["Changed."]]
    assert all(store.collection.rows[key] == row for key, row in unchanged.items())
    store.collection.get_requests.clear()
    assert projection.embeddings_for("missing-document", ["b1"], provider="ollama", model="m") == {}
    assert projection.sync("doc-1", [], provider="ollama", model="m", prune=False)["deleted"] == 0
    assert len(store.collection.get_requests) == 1
    assert len(store.collection.rows) == 4


def test_fallback_source_cache_keeps_same_unit_ids_in_separate_documents():
    projection = SourceEmbeddingProjection(FakeStore())
    for document in ("doc-1", "doc-2"):
        projection.sync(document, [block("b1", document)], provider="ollama", model="m")
    for document in ("doc-1", "doc-2"):
        result = projection.sync(
            document, [block("b1", document)], provider="ollama", model="m", prune=False,
        )
        assert result["reused"] == 1
        assert projection.embeddings_for(document, ["b1"], provider="ollama", model="m")
    projection.sync("doc-1", [], provider="ollama", model="m")
    assert projection.embeddings_for("doc-1", ["b1"], provider="ollama", model="m") == {}
    assert projection.embeddings_for("doc-2", ["b1"], provider="ollama", model="m")


def test_projection_batches_embeddings_upserts_and_deletes_to_backend_limit(monkeypatch):
    monkeypatch.setattr(
        source_embeddings,
        "settings",
        SimpleNamespace(api_batch_size=10),
    )
    store = BatchLimitedStore(max_batch_size=3)
    projection = batch_limited_projection(store)
    source = [block(f"b{index}", f"Source text {index}.") for index in range(7)]

    first = projection.sync("doc-1", source, provider="ollama", model="m")

    assert [len(call) for call in store.embeddings.calls] == [3, 3, 1]
    assert store.collection.upsert_batch_sizes == [3, 3, 1]
    assert first["batch_size"] == 3
    assert first["embedding_batches"] == 3
    assert first["upsert_batches"] == 3
    assert first["delete_batches"] == 0
    assert first["batches"] == 6
    assert len(store.collection.rows) == 7

    second = projection.sync(
        "doc-1",
        source[:1],
        provider="ollama",
        model="m",
    )

    assert second["embedded"] == 0
    assert second["upserted"] == 0
    assert second["deleted"] == 6
    assert second["delete_batches"] == 2
    assert store.collection.delete_batch_sizes == [3, 3]
    assert len(store.collection.rows) == 1


def test_projection_does_not_prune_previous_rows_before_replacement_upserts_succeed(monkeypatch):
    monkeypatch.setattr(
        source_embeddings,
        "settings",
        SimpleNamespace(api_batch_size=10),
    )
    store = BatchLimitedStore(max_batch_size=2)
    projection = batch_limited_projection(store)
    projection.sync(
        "doc-1",
        [block("old", "Previous source text.")],
        provider="ollama",
        model="m",
    )
    old_storage_id = source_unit_identity("doc-1", "old")
    store.collection.delete_batch_sizes.clear()
    store.collection.fail_upserts = True

    with pytest.raises(RuntimeError, match="simulated upsert failure"):
        projection.sync(
            "doc-1",
            [block("new", "Replacement source text.")],
            provider="ollama",
            model="m",
        )

    assert old_storage_id in store.collection.rows
    assert store.collection.delete_batch_sizes == []


def test_sync_stops_between_embedding_batches_when_cancelled():
    store = FakeStore()
    projection = SourceEmbeddingProjection(store)
    projection._batch_size = lambda: 2
    source = [block(f"b{i}", f"Distinct source text number {i}.") for i in range(5)]

    def cancelled():
        return len(store.embeddings.calls) >= 1

    with pytest.raises(InterruptedError):
        projection.sync("doc-1", source, provider="ollama", model="m", cancelled=cancelled)
    # The first batch was embedded; the probe then stopped the sync before the second batch.
    assert len(store.embeddings.calls) == 1
