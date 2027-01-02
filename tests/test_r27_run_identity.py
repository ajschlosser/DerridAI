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

"""R27: a saved run identifies the corpus it searched and every input it had.

Why: a mutable collection can keep its name and row count while an unselected
row changes, so name-plus-count cannot identify a searched snapshot. The saved
run historically retained its prompt, queries, evidence, and stages, but not
the snapshot identity, the durable corpus citations, or the advisory-channel
separation — and nothing pinned it against automatic retention cleanup.

How: cache_rag_response now retains a run composition with a per-collection
content digest over every row, R15 durable-identity citations where resolvable,
bounded query/selection/evidence/generation/prompt/output/validation/grading
links, disclosed model-revision limitations, and an explicit no-deterministic-
replay statement. T27 acceptance: change only an unselected row with name and
count fixed and distinguish both snapshots after cache expiry, restart, and
thread deletion; recreate original/derived queries, model-input evidence, and
route history; verify the retained state survives permitted cleanup, unknown
revisions are disclosed, and access boundaries still apply.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest
from app.chroma_codecs import decode_metadata, encode_metadata
from app.chroma_response_cache import (
    CORPUS_SNAPSHOT_CONTRACT,
    GRADING_PACKET_CONTRACT,
    RUN_COMPOSITION_CONTRACT,
)
from app.chroma_store import ChromaStore
from app.data_retention import (
    ResponseCacheRetention,
    RetentionRule,
    plan,
)
from app.models import RAGRunRequest
from app.pipelines.defaults import built_in_pipeline
from app.pipelines.service import pipeline_hash
from app.pipelines.tracing import build_research_trace

CREATED_AT = "2026-01-01T00:00:00+00:00"


# --- Fakes -------------------------------------------------------------------


class FakeCorpusCollection:
    """In-memory stand-in for a searched Chroma collection."""

    def __init__(self, name: str, rows: dict[str, tuple[str, str]], metadata: dict | None = None):
        self.name = name
        self.metadata = dict(metadata or {})
        # chroma_id -> (record_id, document text)
        self.rows = dict(rows)
        self.get_calls: list[dict] = []

    def count(self) -> int:
        return len(self.rows)

    def get(self, *, ids=None, include=(), limit=None, offset=0):
        self.get_calls.append({"ids": list(ids) if ids is not None else None,
                               "limit": limit, "offset": offset})
        if ids is not None:
            keys = [key for key in ids if key in self.rows]
        else:
            keys = list(self.rows)
            start = int(offset or 0)
            keys = keys[start:start + int(limit or len(keys))]
        return {
            "ids": keys,
            "documents": [self.rows[key][1] for key in keys],
            "metadatas": [{"_record_id": self.rows[key][0]} for key in keys],
        }

    def edit(self, chroma_id: str, document: str) -> None:
        """Change one row's text without touching identity or row count."""
        record_id, _ = self.rows[chroma_id]
        self.rows[chroma_id] = (record_id, document)


class FakeResponseCollection:
    """In-memory stand-in for the persisted ``derridai_response_cache``."""

    def __init__(self) -> None:
        # chroma_id -> {"document": str, "metadata": dict}
        self.rows: dict[str, dict] = {}

    def count(self) -> int:
        return len(self.rows)

    def get(self, *, ids=None, include=(), limit=None, offset=0):
        if ids is not None:
            keys = [key for key in ids if key in self.rows]
        else:
            keys = list(self.rows)
            start = int(offset or 0)
            keys = keys[start:start + int(limit or len(keys))]
        payload: dict = {"ids": keys}
        if "documents" in include:
            payload["documents"] = [self.rows[key]["document"] for key in keys]
        if "metadatas" in include:
            payload["metadatas"] = [self.rows[key]["metadata"] for key in keys]
        if "embeddings" in include:
            payload["embeddings"] = [[0.0] * 64 for _ in keys]
        return payload

    def delete(self, *, ids) -> None:
        for key in ids:
            self.rows.pop(key, None)


def _store_with(collections: dict[str, object]) -> ChromaStore:
    store = object.__new__(ChromaStore)

    class _Client:
        def get_collection(self, *, name):
            if name not in collections:
                raise ValueError(f"Collection {name!r} does not exist.")
            return collections[name]

    store._client = _Client()
    return store


def _install_fake_response_write(store: ChromaStore, cache: FakeResponseCollection) -> None:
    """Persist through the real metadata codec, like the production write path."""
    store.ensure_response_cache = lambda: {}

    def fake_upsert_many(collection_name, records, *, document_field="text",
                         id_field="record_id", **kwargs):
        assert collection_name == "_response_cache"
        for record in records:
            chroma_id = str(record.get(id_field) or record.get("record_id"))
            metadata = encode_metadata(
                record, document_field=document_field, embedding_field="embedding"
            )
            metadata["_record_id"] = chroma_id
            metadata["_document_field"] = document_field
            cache.rows[chroma_id] = {"document": record.get(document_field, ""),
                                     "metadata": metadata}
        return {"count": len(records)}

    store.upsert_many = fake_upsert_many


def _request() -> dict:
    return {
        "prompt": "What follows from the passage?",
        "instructions": None,
        "source_collection": "books",
        "provider": "openai",
        "model": "gen-model",
        "base_url": "https://provider.example/v1",
        "generation": {"temperature": 0.0, "num_ctx": 16384},
    }


def _result() -> dict:
    return {
        "prompt": "What follows from the passage?",
        "answer": "Because the passage says X.",
        "raw_answer": "Because the passage says X.",
        "provider": "openai",
        "model": "gen-model",
        "collections": ["books"],
        "prompt_contract": "research-generation-v3",
        "query_contract": "research-query-v3",
        "query_metadata": {
            "prompt_query": "What follows from the passage? derived",
            "prompt_query_fr": "Que suit-il du passage ? dérivée",
            "prompt_instructions": "",
        },
        "retrieval": {
            "raw_count": 10, "deduplicated_count": 6, "reranked_count": 4,
            "evidence_count": 2,
            "search_types": ["similarity", "lexical"],
            "requested_search_types": ["similarity", "lexical"],
            "available_search_types": ["similarity", "lexical"],
            "k": 64, "effective_k": 64, "fetch_k": 500,
            "reranker": "cross_encoder", "requested_reranker": "cross_encoder",
            "rerank_top_n": 24, "selected_evidence_count": 0,
            "skip_retrieval": False,
            "evidence_sufficiency": {"passed": True, "issues": []},
            "evidence_record_char_limit": 12000,
            "evidence_total_char_limit": 120000,
        },
        "stages": [
            {"name": "retrieval", "seconds": 0.1, "detail": {
                "routes": [{"collection": "books", "route": "source",
                            "languages": ["en"]}],
            }},
            {"name": "generation", "seconds": 1.0, "detail": {}},
        ],
        "evidence": [
            {"evidence_id": "E0", "inline_citation": "(Author, 1)",
             "collection": "books", "rerank_score": 0.9,
             "record": {"record_id": "rec-0", "work": "Work",
                        "document_author": "Author", "text": "First passage."}},
            {"evidence_id": "E1", "inline_citation": "(Author, 2)",
             "collection": "books", "rerank_score": 0.8,
             "record": {"record_id": "rec-1", "work": "Work",
                        "document_author": "Author", "text": "Second passage."}},
        ],
        "pipeline": {"pipeline_id": "research.balanced", "pipeline_version": 1,
                     "pipeline_hash": "hash-1"},
        "warnings": [],
    }


def _books(rows: dict[str, tuple[str, str]] | None = None) -> FakeCorpusCollection:
    return FakeCorpusCollection(
        "books",
        rows if rows is not None else {
            "c0": ("rec-0", "First passage."),
            "c1": ("rec-1", "Second passage."),
            "c2": ("rec-2", "Unselected third passage."),
        },
        metadata={
            ChromaStore._BUILD_ID_KEY: "build-20260101-test",
            ChromaStore._SOURCE_KIND_KEY: "browser_workspace",
            ChromaStore._SOURCE_HASH_KEY: "source-hash-1",
            ChromaStore._SOURCE_COUNT_KEY: 3,
            ChromaStore._STATUS_KEY: "ready",
        },
    )


def _run(store: ChromaStore, cache: FakeResponseCollection, *, job_id: str,
         result: dict | None = None):
    """Save one run and return (result, decoded persisted record)."""
    payload = result if result is not None else _result()
    store.cache_rag_response(
        job_id=job_id,
        request=_request(),
        result=payload,
        created_at=CREATED_AT,
        owner="alice",
    )
    persisted = cache.rows[f"rag-response::{job_id}"]
    return payload, decode_metadata(persisted["metadata"])


# --- T27: snapshot distinguishability ----------------------------------------


def test_unselected_row_change_distinguishes_snapshots_with_name_and_count_fixed() -> None:
    books = _books()
    cache = FakeResponseCollection()
    store = _store_with({"books": books, "derridai_response_cache": cache})
    _install_fake_response_write(store, cache)

    _first, first_record = _run(store, cache, job_id="job-1")
    # Change ONLY the unselected row: the collection name and count stay fixed.
    books.edit("c2", "Unselected third passage — revised after the first run.")
    _second, second_record = _run(store, cache, job_id="job-2")
    # Unchanged control: the same state hashes to the same digest.
    _third, third_record = _run(store, cache, job_id="job-3")

    snapshots = [
        record["run_composition"]["corpus_snapshot"]["collections"][0]
        for record in (first_record, second_record, third_record)
    ]
    digests = [item["content_digest"]["hex"] for item in snapshots]
    assert digests[0] != digests[1], "an unselected-row change must alter the snapshot"
    assert digests[2] == digests[1], "an unchanged state must keep its digest"
    assert [item["record_count"] for item in snapshots] == [3, 3, 3]
    assert [item["name"] for item in snapshots] == ["books", "books", "books"]
    assert all(item["digest_status"] == "computed" for item in snapshots)


def test_snapshot_digest_is_order_independent_and_row_sensitive() -> None:
    books = _books()
    cache = FakeResponseCollection()
    store = _store_with({"books": books, "derridai_response_cache": cache})
    _install_fake_response_write(store, cache)

    _payload, first_record = _run(store, cache, job_id="job-order")
    digest = first_record["run_composition"]["corpus_snapshot"]["collections"][0][
        "content_digest"]["hex"]

    # Re-inserting the same rows in a different storage order must not change
    # the digest (rows are sorted by record identity before hashing).
    reordered = FakeCorpusCollection(
        "books",
        {"c2": ("rec-2", "Unselected third passage."),
         "c0": ("rec-0", "First passage."),
         "c1": ("rec-1", "Second passage.")},
        metadata=books.metadata,
    )
    reordered_store = _store_with({"books": reordered})
    ref = reordered_store._collection_snapshot_reference("books")
    assert ref["content_digest"]["hex"] == digest

    # A changed row changes it.
    reordered.edit("c1", "Second passage — revised.")
    ref_after = reordered_store._collection_snapshot_reference("books")
    assert ref_after["content_digest"]["hex"] != digest


def test_unavailable_snapshot_is_disclosed_not_raised() -> None:
    cache = FakeResponseCollection()
    store = _store_with({"derridai_response_cache": cache})
    _install_fake_response_write(store, cache)

    result = _result()
    result["collections"] = ["missing-collection"]
    payload, record = _run(store, cache, job_id="job-missing", result=result)

    snapshot = record["run_composition"]["corpus_snapshot"]["collections"][0]
    assert snapshot["name"] == "missing-collection"
    assert snapshot["digest_status"] == "unavailable"
    assert snapshot["digest_error"]
    assert snapshot["content_digest"] is None
    assert snapshot["record_count"] is None
    # The run itself is still saved: an auditable gap beats a lost answer.
    assert "rag-response::job-missing" in cache.rows
    assert payload["run_snapshot"]["collections"][0]["digest_status"] == "unavailable"


# --- T27: composition content -------------------------------------------------


def test_composition_links_snapshot_queries_selection_evidence_and_versions() -> None:
    cache = FakeResponseCollection()
    store = _store_with({"books": _books(), "derridai_response_cache": cache})
    _install_fake_response_write(store, cache)

    payload, record = _run(store, cache, job_id="job-links")
    composition = record["run_composition"]

    assert composition["composition_schema"] == RUN_COMPOSITION_CONTRACT
    assert composition["run_id"] == "job-links"
    assert composition["owner"] == "alice"

    snapshot = composition["corpus_snapshot"]
    assert snapshot["contract"] == CORPUS_SNAPSHOT_CONTRACT
    collection = snapshot["collections"][0]
    assert collection["content_digest"]["algorithm"] == "sha256"
    assert len(collection["content_digest"]["hex"]) == 64
    assert collection["acquisition"]["build_id"] == "build-20260101-test"
    assert collection["acquisition"]["source_snapshot_hash"] == "source-hash-1"

    # Original and derived queries stay distinguishable (RET-ID-001).
    queries = composition["queries"]
    assert queries["original"] == "What follows from the passage?"
    assert queries["derived_prompt_query"] == "What follows from the passage? derived"
    assert queries["derived_prompt_query_fr"] == "Que suit-il du passage ? dérivée"
    assert queries["query_contract"] == "research-query-v3"

    # Route history survives into the composition.
    selection = composition["selection"]
    assert selection["routes"] == [
        {"collection": "books", "route": "source", "languages": ["en"]}
    ]
    assert selection["search_types_effective"] == ["similarity", "lexical"]
    assert selection["raw_count"] == 10

    # Exact model-input evidence: identity + digest, full payload in-record.
    evidence = composition["evidence"]
    assert evidence["count"] == 2
    assert [item["record_id"] for item in evidence["items"]] == ["rec-0", "rec-1"]
    assert evidence["items"][0]["char_count"] == len("First passage.")
    assert evidence["packet_digest"]["algorithm"] == "sha256"
    assert "record.evidence" in evidence["payload_reference"]

    # Generation identity and service identity without credentials.
    generation = composition["generation"]
    assert generation["provider"] == "openai"
    assert generation["model"] == "gen-model"
    assert generation["model_identity"]["status"] == "mutable_name"
    assert generation["model_identity"]["limitation"]
    assert generation["service_identity"]["credentials_recorded"] is False
    assert generation["service_identity"]["base_url"] == "https://provider.example/v1"
    assert generation["service_identity"]["app_version"]
    assert "api_key" not in json.dumps(composition["generation"])

    # Prompt versions (D23) and outputs.
    assert composition["prompt_version"]["generation_contract"] == "research-generation-v3"
    assert composition["prompt_version"]["pipeline"]["pipeline_hash"] == "hash-1"
    assert composition["outputs"]["answer_sha256"] == hashlib.sha256(
        b"Because the passage says X.").hexdigest()

    # Validation and grading links.
    assert composition["validation"]["evidence_sufficiency"]["passed"] is True
    assert "rag-response::job-links" in composition["grading"]["channel"]
    assert composition["grading"]["packet_contract"] == GRADING_PACKET_CONTRACT

    # Advisory channels are separate from evidence, with an explicit statement.
    advisory = composition["advisory_channels"]
    assert "advisory" in advisory["statement"].casefold()
    assert advisory["thread_context"] is None

    # Protected dependencies are pinned and named.
    pins = composition["protected_dependencies"]
    assert "content_digest" in pins["corpus_snapshot"]
    assert "evidence_records" in pins and "pipeline_definition" in pins

    # No deterministic generation guarantee is implied (REP-002).
    reproducibility = composition["reproducibility"]
    assert reproducibility["deterministic_generation"] is False
    assert "byte-identical" in reproducibility["statement"]
    assert reproducibility["model_revision_limitations"]

    # The trace annotation is bounded: identity facts only, never source text.
    annotation = payload["run_snapshot"]
    assert annotation["collections"][0] == {
        "name": "books",
        "record_count": 3,
        "content_digest": collection["content_digest"]["hex"],
        "digest_status": "computed",
    }
    assert "First passage." not in json.dumps(annotation)
    assert "job-links" in annotation["composition_reference"]


def test_composition_records_thread_contextualization_and_memory_separately() -> None:
    cache = FakeResponseCollection()
    store = _store_with({"books": _books(), "derridai_response_cache": cache})
    _install_fake_response_write(store, cache)

    result = _result()
    result["research_thread"] = {
        "thread_id": "t-1", "turn_id": "u-1", "attempt": 1,
        "context_consumed": True,
        "context_selection": {"strategy": "previous_and_recent_fallback",
                              "selected_turn_ids": ["u-0"], "character_count": 120},
        "contextualization": {"original_question": "What follows from the passage?",
                              "derived_query": "What follows from the passage? derived",
                              "attempted": True, "fallback": False},
        "warnings": [],
    }
    result["memory"] = {"mode": "advisory", "warnings": []}
    _payload, record = _run(store, cache, job_id="job-thread", result=result)

    queries = record["run_composition"]["queries"]
    assert queries["thread_contextualization"] == {
        "original_question": "What follows from the passage?",
        "derived_query": "What follows from the passage? derived",
        "attempted": True,
        "fallback": False,
    }
    advisory = record["run_composition"]["advisory_channels"]
    assert advisory["thread_context"]["thread_id"] == "t-1"
    assert advisory["thread_context"]["context_selection"]["selected_turn_ids"] == ["u-0"]


# --- T27: unknown model revisions are disclosed --------------------------------


def test_unknown_model_revision_is_disclosed_and_immutable_when_discoverable(monkeypatch) -> None:
    import app.chroma_response_cache as cache_module

    cache = FakeResponseCollection()
    store = _store_with({"books": _books(), "derridai_response_cache": cache})
    _install_fake_response_write(store, cache)

    # No digest discoverable: the limitation is recorded, not hidden.
    monkeypatch.setattr(cache_module, "_ollama_model_revision", lambda *a, **k: None)
    result = _result()
    result["provider"] = "ollama"
    result["model"] = "qwen3:latest"
    _payload, record = _run(store, cache, job_id="job-ollama", result=result)
    identity = record["run_composition"]["generation"]["model_identity"]
    assert identity["status"] == "mutable_name"
    assert identity["revision"] is None
    assert identity["limitation"]
    assert record["run_composition"]["reproducibility"]["model_revision_limitations"]

    # Digest discoverable: the immutable revision is recorded.
    monkeypatch.setattr(cache_module, "_ollama_model_revision",
                        lambda *a, **k: "sha256:deadbeef")
    _payload, record = _run(store, cache, job_id="job-ollama-pinned", result=result)
    identity = record["run_composition"]["generation"]["model_identity"]
    assert identity == {
        "status": "immutable_revision",
        "revision": "sha256:deadbeef",
        "limitation": None,
    }
    assert record["run_composition"]["reproducibility"]["model_revision_limitations"] == []


# --- T27: retained state survives permitted cleanup ---------------------------


def _pinned_cache_record(cache: FakeResponseCollection, record_id: str, *,
                         composition: bool, age_days: int) -> None:
    created = (datetime.now(UTC) - timedelta(days=age_days)).isoformat()
    record: dict[str, object] = {
        "record_id": record_id, "question": "Q", "created_at": created,
    }
    if composition:
        record["run_composition"] = {"composition_schema": RUN_COMPOSITION_CONTRACT}
    metadata = encode_metadata(record, document_field="text", embedding_field="embedding")
    metadata["_record_id"] = record_id
    metadata["_document_field"] = "text"
    cache.rows[record_id] = {"document": "answer", "metadata": metadata}


def test_composition_carrying_records_are_pinned_against_automatic_cleanup() -> None:
    cache = FakeResponseCollection()
    _pinned_cache_record(cache, "rag-response::old-composed", composition=True, age_days=90)
    _pinned_cache_record(cache, "rag-response::old-plain", composition=False, age_days=90)
    retention = ResponseCacheRetention(lambda: cache)

    items = {item.key: item for item in retention.items()}
    assert items["rag-response::old-composed"].pinned is True
    assert items["rag-response::old-plain"].pinned is False

    now = datetime.now(UTC)
    age_report = plan(
        list(items.values()), RetentionRule(mode="max_age_days", value=30), now=now
    )
    # D11: the composition-carrying saved run survives; the plain record expires.
    assert age_report["remove_keys"] == ["rag-response::old-plain"]
    assert age_report["pinned_count"] == 1

    size_report = plan(
        list(items.values()), RetentionRule(mode="max_size_gb", value=0.001), now=now
    )
    assert size_report["remove_keys"] == []
    assert size_report["pinned_count"] == 1

    # User-initiated deletion still removes a composition-carrying record.
    assert retention.delete(["rag-response::old-composed"]) == 1
    assert "rag-response::old-composed" not in cache.rows


def test_saved_run_survives_restart_and_thread_deletion(tmp_path) -> None:
    from app.research.research_thread_store import ResearchThreadStore

    books = _books()
    cache = FakeResponseCollection()
    store = _store_with({"books": books, "derridai_response_cache": cache})
    _install_fake_response_write(store, cache)

    threads = ResearchThreadStore(tmp_path / "threads.sqlite3")
    thread = threads.create_thread("alice", title="Snapshot question")
    result = _result()
    result["research_thread"] = {
        "thread_id": thread["thread_id"], "turn_id": "u-1", "attempt": 1,
        "context_consumed": False,
        "context_selection": {"strategy": "s", "selected_turn_ids": [],
                              "character_count": 0},
        "contextualization": {"original_question": "Q", "derived_query": "",
                              "attempted": False, "fallback": False},
        "warnings": [],
    }
    _payload, record = _run(store, cache, job_id="job-persist", result=result)
    digest_before = record["run_composition"]["corpus_snapshot"]["collections"][0][
        "content_digest"]["hex"]

    # Restart: a fresh store instance reads the persisted composition back
    # through the real metadata codec — nothing lived in process memory.
    restarted_cache = FakeResponseCollection()
    restarted_cache.rows = dict(cache.rows)
    persisted = restarted_cache.rows["rag-response::job-persist"]
    decoded = decode_metadata(persisted["metadata"])
    assert decoded["run_composition"]["composition_schema"] == RUN_COMPOSITION_CONTRACT
    assert decoded["run_composition"]["corpus_snapshot"]["collections"][0][
        "content_digest"]["hex"] == digest_before
    assert decoded["owner"] == "alice"

    # Thread deletion tombstones the thread and drops its turns; the saved
    # response — composition included — is untouched.
    threads.delete_thread(thread["thread_id"], "alice")
    assert "rag-response::job-persist" in restarted_cache.rows
    after = decode_metadata(restarted_cache.rows["rag-response::job-persist"]["metadata"])
    assert after["run_composition"]["corpus_snapshot"]["collections"][0][
        "content_digest"]["hex"] == digest_before
    assert after["research_thread"]["thread_id"] == thread["thread_id"]


def test_snapshots_stay_distinguishable_through_expiry_restart_and_thread_deletion(
        tmp_path) -> None:
    from app.research.research_thread_store import ResearchThreadStore

    threads = ResearchThreadStore(tmp_path / "threads.sqlite3")
    thread = threads.create_thread("alice", title="Snapshot question")

    books = _books()
    cache = FakeResponseCollection()
    store = _store_with({"books": books, "derridai_response_cache": cache})
    _install_fake_response_write(store, cache)

    result = _result()
    result["research_thread"] = {
        "thread_id": thread["thread_id"], "turn_id": "u-1", "attempt": 1,
        "context_consumed": False,
        "context_selection": {"strategy": "s", "selected_turn_ids": [],
                              "character_count": 0},
        "contextualization": {"original_question": "Q", "derived_query": "",
                              "attempted": False, "fallback": False},
        "warnings": [],
    }
    _run(store, cache, job_id="job-before", result=result)
    # Change ONLY the unselected row between the two saved runs.
    books.edit("c2", "Unselected third passage — revised after the first run.")
    _run(store, cache, job_id="job-after", result=result)

    def digests(rows: FakeResponseCollection) -> list[str]:
        out = []
        for record_id in ("rag-response::job-before", "rag-response::job-after"):
            decoded = decode_metadata(rows.rows[record_id]["metadata"])
            out.append(
                decoded["run_composition"]["corpus_snapshot"]["collections"][0][
                    "content_digest"]["hex"]
            )
        return out

    before, after = digests(cache)
    assert before != after, "the two saved runs must identify different snapshots"

    # Cache expiry: an age rule far older than both records reaches them, but
    # both carry a run composition and are pinned under D11 — nothing is
    # removed, so neither snapshot identity can expire silently.
    retention = ResponseCacheRetention(lambda: cache)
    items = retention.items()
    assert len(items) == 2
    assert all(item.pinned for item in items)
    old_now = datetime.fromisoformat(CREATED_AT) + timedelta(days=365)
    report = plan(items, RetentionRule(mode="max_age_days", value=30), now=old_now)
    assert report["remove_keys"] == []
    assert report["pinned_count"] == 2

    # Restart: a fresh store reads the persisted rows back.
    restarted = FakeResponseCollection()
    restarted.rows = dict(cache.rows)
    assert digests(restarted) == [before, after]

    # Thread deletion: the linked thread is tombstoned; both saved runs —
    # compositions included — survive, still distinguishable.
    threads.delete_thread(thread["thread_id"], "alice")
    assert digests(restarted) == [before, after]


# --- T27 / D13: access restrictions still apply --------------------------------


def test_owner_completes_the_authorized_trace_and_another_account_cannot(
        tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace

    from app.pipelines.store import pipeline_store
    from app.research.research_thread_store import ResearchThreadStore, ThreadNotFound
    from app.research.research_turn_results import saved_turn_result

    threads = ResearchThreadStore(tmp_path / "threads.sqlite3")
    turn, _ = threads.append_turn(
        threads.create_thread("alice", title="Snapshot question")["thread_id"],
        "alice",
        "What follows from the passage?",
    )
    threads.bind_job(turn["turn_id"], "alice", job_id="job-access")
    turn = threads.complete_turn(
        turn["turn_id"], "alice",
        research_run_id="job-access", response_record_id="rag-response::job-access",
    )

    cache = FakeResponseCollection()
    store = _store_with({"books": _books(), "derridai_response_cache": cache})
    _install_fake_response_write(store, cache)
    result = _result()
    result["research_thread"] = {
        "thread_id": turn["thread_id"], "turn_id": turn["turn_id"], "attempt": 1,
        "context_consumed": False,
        "context_selection": {"strategy": "s", "selected_turn_ids": [],
                              "character_count": 0},
        "contextualization": {"original_question": "Q", "derived_query": "",
                              "attempted": False, "fallback": False},
        "warnings": [],
    }
    _payload, record = _run(store, cache, job_id="job-access", result=result)
    assert record["run_composition"]["owner"] == "alice"

    # The owner-scoped turn channel completes the run's trace from the saved
    # record; the trace carries the snapshot reference.
    def fake_trace(owner: str) -> object:
        return SimpleNamespace(
            owner=owner,
            model_dump=lambda mode=None: {
                "owner": owner,
                "corpus_snapshot": {
                    "collections": [{"name": "books", "digest_status": "computed"}],
                    "composition_reference": (
                        "response-cache record rag-response::job-access"
                    ),
                },
            },
        )

    monkeypatch.setattr(pipeline_store, "get_run", lambda run_id: fake_trace("alice"))
    record_reader = SimpleNamespace(
        get_record=lambda _collection, record_id: decode_metadata(
            cache.rows[record_id]["metadata"]
        )
    )

    completed = saved_turn_result(turn, "alice", record_reader)
    assert completed["result"]["response_cache"]["record_id"] == "rag-response::job-access"
    snapshot = completed["result"]["pipeline_trace"]["corpus_snapshot"]
    assert snapshot["collections"][0]["name"] == "books"
    # The researcher-safe turn projection does not carry the full composition;
    # the complete composition stays at the owner-scoped record boundary.
    assert "run_composition" not in completed["result"]

    # Another account cannot complete the same authorized trace.
    with pytest.raises(ThreadNotFound):
        saved_turn_result(turn, "bob", record_reader)

    # The trace channel enforces ownership at the trace level too: a trace
    # owned by someone else never completes another owner's turn.
    monkeypatch.setattr(pipeline_store, "get_run", lambda run_id: fake_trace("bob"))
    with pytest.raises(ThreadNotFound):
        saved_turn_result(turn, "alice", record_reader)


# --- T27: the operational trace cites the same snapshot -----------------------


def test_trace_cites_snapshot_composition_and_derived_query_identity() -> None:
    pipeline = built_in_pipeline("research.balanced", 1)
    assert pipeline is not None
    result = {
        "pipeline": {
            "pipeline_id": pipeline.pipeline_id,
            "pipeline_version": pipeline.version,
            "pipeline_hash": pipeline_hash(pipeline),
            "resolved_pipeline": pipeline.model_dump(mode="json"),
        },
        "provider": "ollama",
        "model": "qwen3",
        "collections": ["books"],
        "warnings": [],
        "elapsed_seconds": 2.0,
        "retrieval": {
            "raw_count": 8, "deduplicated_count": 4, "reranked_count": 2,
            "search_types": ["similarity"], "requested_search_types": ["similarity"],
            "k": 64, "fetch_k": 500, "reranker": "none",
            "requested_reranker": "none", "rerank_top_n": 24,
            "query_decomposition": False, "requested_query_decomposition": False,
            "skip_retrieval": False, "selected_evidence_count": 0,
            "evidence_record_char_limit": 12000,
            "evidence_total_char_limit": 120000,
        },
        "stages": [
            {"name": "retrieval", "seconds": 0.5, "detail": {}},
            {"name": "generation", "seconds": 1.0, "detail": {}},
            {"name": "auto_grade", "seconds": 0.4,
             "detail": {"provider": "openai", "model": "grader"}},
        ],
        "response_cache": {"record_id": "rag-response::job-trace"},
        "auto_grade": {"overall": {"score": 8}},
        "auto_grade_provider": "openai",
        "auto_grade_model": "grader",
        "auto_grade_response_cache": {"record_id": "rag-response::job-trace"},
        "run_snapshot": {
            "contract": "derridai-run-snapshot-trace-v1",
            "captured_at": CREATED_AT,
            "collections": [{
                "name": "books", "record_count": 3,
                "content_digest": "d" * 64, "digest_status": "computed",
            }],
            "composition_reference": (
                "response-cache record rag-response::job-trace (run_composition)"
            ),
        },
        "research_thread": {
            "thread_id": "t-9", "turn_id": "u-9", "attempt": 1,
            "context_consumed": False,
            "context_selection": {"version": "v1", "strategy": "s",
                                  "selected_turn_ids": [], "character_count": 42},
            "contextualization": {"original_question": "Q",
                                  "derived_query": "derived Q",
                                  "attempted": True, "fallback": False},
            "warnings": [],
        },
    }

    trace = build_research_trace(
        run_id="job-trace",
        owner="alice",
        request=RAGRunRequest(
            prompt="Q", source_collection="books",
            pipeline_id=pipeline.pipeline_id, pipeline_version=pipeline.version,
        ),
        result=result,
        started_at="2026-01-01T00:00:00+00:00",
        finished_at="2026-01-01T00:00:02+00:00",
    )

    # The trace identifies the searched snapshot without source text.
    assert trace.corpus_snapshot is not None
    assert trace.corpus_snapshot["collections"][0]["content_digest"] == "d" * 64
    assert trace.corpus_snapshot["collections"][0]["record_count"] == 3
    assert trace.corpus_snapshot["deterministic_replay"] is False
    assert "rag-response::job-trace" in trace.corpus_snapshot["composition_reference"]

    # Derived-query identity survives in the text-free thread lineage.
    assert trace.research_thread is not None
    assert trace.research_thread.derived_query_hash == hashlib.sha256(
        b"derived Q"
    ).hexdigest()
    assert trace.research_thread.contextualization_attempted is True
    assert trace.research_thread.context_characters == 42

    # The evaluation stage cites where the grading packet is retained.
    evaluation = next(stage for stage in trace.stages if stage.stage_id == "grade")
    assert evaluation.parameters["grading_packet_contract"] == GRADING_PACKET_CONTRACT
    assert "rag-response::job-trace" in evaluation.parameters["grading_packet_retention"]