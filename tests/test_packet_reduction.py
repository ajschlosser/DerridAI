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

"""Vector-store upsert payload reduction and audit-history handling.

Why: sending each record's full audit history on every update made requests huge. The client now
omits history and the server keeps, appends to, or replaces it. Compaction must not touch
unrelated "updates" keys elsewhere in a payload.
How: a fake in-memory collection and embeddings stand in for ChromaDB; the
real ChromaStore upsert_many logic runs on top of them.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

# chromadb is a runtime container dependency and is not installed in the
# lightweight source-validation environment used by this repository test.
# The packet helpers/upsert logic under test do not need a real client.

store_module = importlib.import_module("app.chroma_store")
ChromaStore = store_module.ChromaStore
_JSON_PREFIX = store_module._JSON_PREFIX
compact_record_payload = store_module.compact_record_payload
compact_nested_record_payloads = store_module.compact_nested_record_payloads


class FakeEmbeddings:
    """Returns a constant vector per document so no embedding model is needed."""
    def embed(self, docs, records, embedding_field, *, provider=None, model=None):
        return [[1.0, 0.0] for _ in docs]


class FakeCollection:
    """In-memory stand-in for a Chroma collection that remembers the last upsert."""
    def __init__(self, existing=None):
        self.existing = existing or {}
        self.last_upsert = None

    def count(self):
        return len(self.existing)

    def get(self, ids=None, include=None, **kwargs):
        ids = list(ids or [])
        found = [item for item in ids if item in self.existing]
        return {
            "ids": found,
            "metadatas": [self.existing[item] for item in found],
        }

    def upsert(self, *, ids, documents, metadatas, embeddings):
        self.last_upsert = {
            "ids": ids,
            "documents": documents,
            "metadatas": metadatas,
            "embeddings": embeddings,
        }
        for item_id, metadata in zip(ids, metadatas):
            self.existing[item_id] = metadata


class FakeStore(ChromaStore):
    """ChromaStore wired to the fake collection with a fixed "precomputed" embedding spec."""
    def __init__(self, collection):
        self.collection = collection
        self.embeddings = FakeEmbeddings()

    def _collection(self, name):
        return self.collection

    def _embedding_spec(self, collection):
        return "precomputed", "test"

    # The write path (chroma_writes.upsert_many) resolves the embedding
    # contract through semantic_embedding_spec, whose D10 quarantine rejects
    # a collection with no declared contract. Override that hook so the fake
    # keeps its fixed spec; the old _embedding_spec-only override predated
    # this path and let the quarantine fire on the fake.
    def semantic_embedding_spec(self, collection):
        return "precomputed", "test"


def encoded_updates(entries):
    """Encode an audit-history list the way ChromaStore stores it in metadata."""
    return _JSON_PREFIX + json.dumps(entries, ensure_ascii=False, separators=(",", ":"))


def decoded_updates(metadata):
    """Decode the stored audit-history metadata back into a list."""
    raw = metadata.get("updates", "")
    assert raw.startswith(_JSON_PREFIX)
    return json.loads(raw[len(_JSON_PREFIX):])


def test_compact_record_omits_history_but_keeps_count():
    """Compact records drop the "updates" list but keep _updates_count."""
    record = {"record_id": "r1", "text": "x", "updates": [{"field_name": "text"}] * 4}
    compact = compact_record_payload(record)
    assert "updates" not in compact
    assert compact["_updates_count"] == 4
    assert compact["text"] == "x"


def test_nested_rag_record_compaction_does_not_delete_unrelated_updates_key():
    """Only real record payloads lose "updates"; an unrelated "updates" key in a RAG payload stays."""
    payload = {
        "evidence": [{"record": {"record_id": "r1", "updates": [{"x": 1}]}}],
        "pipeline": {"updates": ["this is not record audit history"]},
    }
    compact = compact_nested_record_payloads(payload)
    assert "updates" not in compact["evidence"][0]["record"]
    assert compact["evidence"][0]["record"]["_updates_count"] == 1
    assert compact["pipeline"]["updates"] == ["this is not record audit history"]


def test_upsert_without_history_preserves_existing_history_server_side():
    """Upserting a record with no history leaves the stored history and count unchanged."""
    old = [{"field_name": "speaker", "new_value": "Derrida"}]
    collection = FakeCollection({
        "r1": {
            "record_id": "r1",
            "updates": encoded_updates(old),
            "_updates_count": 1,
        }
    })
    store = FakeStore(collection)
    store.upsert_many("test", [{"record_id": "r1", "text": "new text", "speaker": "Derrida"}])
    metadata = collection.last_upsert["metadatas"][0]
    assert decoded_updates(metadata) == old
    assert metadata["_updates_count"] == 1


def test_upsert_appends_only_audit_delta_server_side():
    """Sending only the new audit entries appends them to the stored history (count 1 -> 2)."""
    old = [{"field_name": "speaker", "new_value": "Derrida"}]
    delta = [{"field_name": "stance", "new_value": "questions"}]
    collection = FakeCollection({
        "r1": {
            "record_id": "r1",
            "updates": encoded_updates(old),
            "_updates_count": 1,
        }
    })
    store = FakeStore(collection)
    store.upsert_many(
        "test",
        [{"record_id": "r1", "text": "new text"}],
        audit_entries_by_id={"r1": delta},
    )
    metadata = collection.last_upsert["metadatas"][0]
    assert decoded_updates(metadata) == old + delta
    assert metadata["_updates_count"] == 2


def test_explicit_history_replacement_is_possible_without_record_round_trip():
    """An explicit empty replacement clears the history (count 0) without resending the record."""
    old = [{"field_name": "a"}, {"field_name": "b"}]
    collection = FakeCollection({
        "r1": {
            "record_id": "r1",
            "updates": encoded_updates(old),
            "_updates_count": 2,
        }
    })
    store = FakeStore(collection)
    store.upsert_many(
        "test",
        [{"record_id": "r1", "text": "new text"}],
        replace_updates_by_id={"r1": []},
    )
    metadata = collection.last_upsert["metadatas"][0]
    assert decoded_updates(metadata) == []
    assert metadata["_updates_count"] == 0
