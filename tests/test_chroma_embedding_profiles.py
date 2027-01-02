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

from dataclasses import replace

import pytest
from app import chroma_embeddings
from app.chroma_embeddings import Embeddings
from app.system_store import system_store


def test_profile_embedding_uses_stored_ollama_endpoint_and_selected_model(monkeypatch):
    monkeypatch.setattr(
        system_store,
        "researcher_profile",
        lambda profile_id: {
            "id": profile_id,
            "type": "ollama",
            "base_url": "http://ollama.example:11434",
            "model": "profile-default",
        },
    )
    embeddings = Embeddings()
    calls = []

    def fake_ollama(texts, *, model, base_url=None):
        calls.append((texts, model, base_url))
        return [[0.1, 0.2] for _ in texts]

    monkeypatch.setattr(embeddings, "_ollama", fake_ollama)

    result = embeddings.embed_query(
        "test passage",
        provider="profile:Lab-Ollama",
        model="nomic-embed-text",
    )

    assert result == [0.1, 0.2]
    assert calls == [
        (
            ["test passage"],
            "nomic-embed-text",
            "http://ollama.example:11434",
        )
    ]


def test_profile_embedding_uses_stored_openai_compatible_configuration(monkeypatch):
    monkeypatch.setattr(
        system_store,
        "researcher_profile",
        lambda profile_id: {
            "id": profile_id,
            "type": "openai",
            "base_url": "https://example.invalid/v1",
            "api_key": "test-key",
            "model": "text-embedding-3-small",
        },
    )
    embeddings = Embeddings()
    calls = []

    def fake_openai(texts, *, model, base_url, api_key=""):
        calls.append((texts, model, base_url, api_key))
        return [[0.4, 0.5] for _ in texts]

    monkeypatch.setattr(embeddings, "_openai_compatible", fake_openai)

    result = embeddings.embed_query(
        "test passage",
        provider="profile:OpenAI-Lab",
    )

    assert result == [0.4, 0.5]
    assert calls == [
        (
            ["test passage"],
            "text-embedding-3-small",
            "https://example.invalid/v1",
            "test-key",
        )
    ]


def test_ollama_embedding_404_reports_modern_and_legacy_endpoint_failure(monkeypatch):
    calls: list[str] = []

    class MissingResponse:
        status_code = 404
        text = '{"error":"not found"}'

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, **kwargs):
            calls.append(url)
            return MissingResponse()

    monkeypatch.setattr(chroma_embeddings.httpx, "Client", FakeClient)
    embeddings = Embeddings()

    with pytest.raises(RuntimeError) as exc:
        embeddings._ollama(
            ["test passage"],
            model="missing-embedding-model",
            base_url="http://ollama.example:11434",
        )

    message = str(exc.value)
    assert "both /api/embed and the legacy /api/embeddings endpoint returned 404" in message
    assert "missing-embedding-model" in message
    assert calls == [
        "http://ollama.example:11434/api/embed",
        "http://ollama.example:11434/api/embeddings",
    ]


def test_ollama_embedding_batches_large_inputs_and_reports_error_detail(monkeypatch):
    batches: list[int] = []

    class Response:
        def __init__(self, count, status_code=200, text=""):
            self.status_code = status_code
            self.text = text
            self._count = count

        def json(self):
            return {"embeddings": [[0.5] for _ in range(self._count)]}

    fail = {"on": False}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None, **kwargs):
            batches.append(len(json["input"]))
            if fail["on"]:
                return Response(0, 400, '{"error":"cannot assign requested address"}')
            return Response(len(json["input"]))

    monkeypatch.setattr(chroma_embeddings.httpx, "Client", FakeClient)
    monkeypatch.setattr(chroma_embeddings, "settings", replace(chroma_embeddings.settings, ollama_embed_batch_size=4))
    embeddings = Embeddings()

    vectors = embeddings._ollama([f"unit {i}" for i in range(10)], model="bge-m3")

    assert len(vectors) == 10
    assert batches == [4, 4, 2]

    fail["on"] = True
    with pytest.raises(RuntimeError) as exc:
        embeddings._ollama(["unit"], model="bge-m3")
    assert "HTTP 400" in str(exc.value)
    assert "cannot assign requested address" in str(exc.value)


# --- R32/T32: pinned, incompatible and undeclared collection contracts ----------
#
# D10 quarantines a collection that declares no embedding contract: semantic
# use would otherwise silently adopt today's server default, and embedding
# models are not interchangeable even at the same dimension.


class _ContractCollection:
    def __init__(self, metadata=None, name="corpus"):
        self.name = name
        self.metadata = dict(metadata or {})


def _contract_store(default_spec):
    from app.chroma_store import ChromaStore

    store = object.__new__(ChromaStore)
    # Instance attribute shadows the persisted-default lookup so the test
    # controls "today's server default" directly.
    store.default_embedding_spec = lambda: default_spec
    return store


def test_pinned_contract_wins_over_a_changed_server_default():
    """A collection's declared contract is stable across default changes."""
    store = _contract_store(("ollama", "model-b"))
    collection = _ContractCollection(
        {
            "__derridai_embedding_provider": "ollama",
            "__derridai_embedding_model": "model-a",
            "__derridai_embedding_dimension": 384,
        }
    )
    assert store.semantic_embedding_spec(collection) == ("ollama", "model-a")
    assert store.declared_embedding_spec(collection) == ("ollama", "model-a")


def test_declared_profile_contract_resolves_independent_of_the_default():
    store = _contract_store(("chroma", None))
    collection = _ContractCollection(
        {
            "__derridai_embedding_provider": "profile:lab",
            "__derridai_embedding_model": "m",
        }
    )
    assert store.semantic_embedding_spec(collection) == ("profile:lab", "m")


def test_undeclared_collection_is_quarantined_from_semantic_use():
    store = _contract_store(("ollama", "model-b"))
    collection = _ContractCollection({"hnsw:space": "cosine"}, name="legacy-corpus")
    with pytest.raises(ValueError) as exc:
        store.semantic_embedding_spec(collection)
    message = str(exc.value)
    # Visible and actionable: names the collection and the remedy.
    assert "legacy-corpus" in message
    assert "no declared embedding contract" in message
    assert "rebuild" in message
    # Bounded: the message does not echo server default configuration.
    assert "model-b" not in message


def test_recorded_dimension_alone_does_not_prove_compatibility():
    """The acceptance scenario: change the model without changing the dimension.

    A recorded dimension is not an embedding contract; the quarantine holds.
    """
    store = _contract_store(("ollama", "model-b"))
    collection = _ContractCollection({"__derridai_embedding_dimension": 384})
    with pytest.raises(ValueError):
        store.semantic_embedding_spec(collection)


def test_semantic_retrieval_refuses_an_undeclared_collection_before_embedding():
    """The quarantine is enforced at the retrieval seam, before any embedding spend."""
    from app.chroma_store import ChromaStore

    calls: list[tuple] = []

    class _Embeddings:
        def embed_query(self, query, *, provider=None, model=None):
            calls.append((provider, model))
            return [0.1, 0.2]

    class _Collection:
        name = "corpus"
        metadata: dict = {}

        def count(self):
            return 1

        def query(self, **kwargs):
            raise AssertionError("must not query an undeclared collection")

    store = object.__new__(ChromaStore)
    store.default_embedding_spec = lambda: ("ollama", "model-b")
    store.embeddings = _Embeddings()
    store._collection = lambda _name: _Collection()

    with pytest.raises(ValueError) as exc:
        store.semantic_candidates("corpus", "trace", 1)
    assert "no declared embedding contract" in str(exc.value)
    assert calls == []


def test_dimension_guard_rejects_a_batch_that_disagrees_with_the_contract():
    """An incompatible write is rejected visibly, never silently mixed in."""
    store = _contract_store(("ollama", "model-b"))

    class _Stamper(_ContractCollection):
        def modify(self, metadata=None):
            self.metadata.update(metadata or {})

    mismatched = _Stamper({"__derridai_embedding_dimension": 384})
    with pytest.raises(ValueError, match="dimension"):
        store._ensure_vector_dimension(mismatched, [[0.1] * 385])

    unstamped = _Stamper({})
    assert store._ensure_vector_dimension(unstamped, [[0.1] * 384]) == 384
    assert unstamped.metadata["__derridai_embedding_dimension"] == 384


def test_exemplar_index_rebuilds_an_undeclared_collection_instead_of_querying_it():
    """R32/D10: a derived collection that declares no contract is rebuilt.

    The lenient resolver would treat an undeclared collection as current
    (falling back to today's default) and silently query it with whatever the
    default is now. The derived exemplar collection cannot prove which model
    built it, so the safe remedy is a rebuild from the current verified
    configuration.
    """
    from app.metadata.metadata_exemplar_retrieval import ChromaMetadataExemplarIndex

    class _Collection:
        def __init__(self):
            # Schema current, embedding contract absent.
            self.metadata = {"derridai_exemplar_schema": 3}

        def modify(self, metadata=None):
            self.metadata.update(metadata or {})

    class _Client:
        def __init__(self):
            self.collection = _Collection()
            self.deleted: list[str] = []

        def get_collection(self, *, name):
            if self.collection is None:
                raise RuntimeError(f"Collection [{name}] does not exist")
            return self.collection

        def delete_collection(self, *, name):
            self.deleted.append(name)
            self.collection = None

    class _Store:
        def __init__(self):
            self.client = _Client()
            self.created: list[dict] = []

        @staticmethod
        def _is_missing_collection_error(exc):
            return "does not exist" in str(exc).casefold()

        @staticmethod
        def default_embedding_spec():
            return ("ollama", "model-a")

        def declared_embedding_spec(self, collection):
            metadata = dict(getattr(collection, "metadata", None) or {})
            provider = str(metadata.get("__derridai_embedding_provider") or "").strip()
            if not provider:
                return None
            return (provider, metadata.get("__derridai_embedding_model") or None)

        def create_store(self, name, **kwargs):
            self.created.append(kwargs)
            collection = _Collection()
            collection.metadata["__derridai_embedding_provider"] = kwargs["embedding_provider"]
            collection.metadata["__derridai_embedding_model"] = kwargs["embedding_model"]
            self.client.collection = collection
            return {"name": name}

    store = _Store()
    index = ChromaMetadataExemplarIndex(store, collection_name="test_metadata_exemplars")

    collection = index._ensure()

    assert store.client.deleted == ["test_metadata_exemplars"]
    assert len(store.created) == 1
    assert store.created[0]["embedding_provider"] == "ollama"
    assert store.created[0]["embedding_model"] == "model-a"
    assert collection.metadata["__derridai_embedding_provider"] == "ollama"
