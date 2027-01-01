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

"""Summary accounting and failure-warning discipline of the stage-cache client.

Why: two visibility promises of plan §4.8/§4.9 meet here. First, the build
summary's origins must account for every publication the client made —
including the entries the client stamped with its own build id — and the
accounting must deduplicate, stay bounded, and survive the terminal close.
Second, a persistently failing store must not convert cache failure into
build.json write amplification: one unique warning per consultation would
mean one persistent build.json rewrite per failed lookup. Warnings must
aggregate by (stage, failure class) with exact counters and bounded
representative samples, while genuine failures stay immediately visible.
How: these tests drive the client over a temporary corpus tree, instrument
the warning sink, and (for the aggregation bound) run deterministic
thousands-of-failures loops with no sleeps. The manager-side warning
deduplication hook is specified in the subagent report, not exercised here.
"""

from __future__ import annotations

import sqlite3
import sys
import types
from pathlib import Path

try:
    import chromadb  # noqa: F401
except ModuleNotFoundError:
    sys.modules["chromadb"] = types.SimpleNamespace()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

from app.corpus import stage_cache as sc


def _store(tmp_path: Path) -> sc.StageCacheStore:
    return sc.StageCacheStore(tmp_path / "corpus")


def _entry(
    key: str,
    *,
    stage: str = "boundary",
    payload: bytes = b'{"decision": "keep"}',
    origin: str | None = "build-a",
) -> sc.PublishEntry:
    return sc.PublishEntry(
        layer_key=key,
        stage=stage,
        model_identity=sc.ModelIdentity(strength=sc.IDENTITY_TAG, value="gemma4:e2b"),
        meta={"contract": "v1"},
        payload=payload,
        origin_build_id=origin,
    )


def _client(
    store: sc.StageCacheStore,
    *,
    build_id: str = "build-b",
    policy: str = sc.POLICY_REUSE,
    warn=None,
) -> sc.StageCacheClient:
    return sc.StageCacheClient(store, build_id=build_id, policy=policy, warn=warn)


# --- F06: published origins in the client summary ----------------------------------------------


def test_default_stamped_publications_appear_in_the_summary_origins(tmp_path):
    """A publication the client stamps with its own build id must be accounted for."""
    store = _store(tmp_path)
    client = _client(store, build_id="build-b")
    results = client.publish("boundary", [_entry("k1", origin=None)])
    assert results[0].published is True
    origins = client.summary()["stages"]["boundary"]["origins"]
    assert origins == [{"build_id": "build-b", "published_at": results[0].published_at}]


def test_mixed_batch_accounting_and_collision_retention(tmp_path):
    """Default stamps, explicit origins, and losing publications all account correctly, deduplicated."""
    store = _store(tmp_path)
    store.publish_batch([_entry("existing", stage="boundary", origin="build-a")])
    client = _client(store, build_id="build-b")
    results = client.publish(
        "boundary",
        [
            _entry("k-default", origin=None),  # published; stamped build-b
            _entry("k-explicit", origin="build-c"),  # published; explicit origin
            _entry("existing", origin=None),  # loses; build-a retained
        ],
    )
    assert [r.published for r in results] == [True, True, False]
    origins = client.summary()["stages"]["boundary"]["origins"]
    accounted = {origin["build_id"] for origin in origins}
    assert accounted == {"build-b", "build-c", "build-a"}
    # One origin entry per origin build within the batch (same publication time).
    build_b_entries = [origin for origin in origins if origin["build_id"] == "build-b"]
    assert len(build_b_entries) == 1


def test_origin_list_is_bounded_to_the_most_recent(tmp_path):
    """The summary's origin list stays capped, most-recent first out."""
    store = _store(tmp_path)
    client = _client(store, build_id="build-b")
    entries = [
        _entry(f"k{i}", origin=f"build-o-{i:03d}")
        for i in range(sc.MAX_REPORTED_ORIGINS + 8)
    ]
    client.publish("boundary", entries)
    origins = client.summary()["stages"]["boundary"]["origins"]
    assert len(origins) == sc.MAX_REPORTED_ORIGINS
    assert origins[-1]["build_id"] == f"build-o-{sc.MAX_REPORTED_ORIGINS + 7:03d}"


def test_summary_survives_the_terminal_close(tmp_path):
    """After the registry drops the client, its counters and origins are still complete."""
    from app.corpus import corpus_builder as cb

    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    build = repo.create_build({"asset_id": "a"})
    bid = build["build_id"]
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    try:
        client = manager._stage_cache_client(bid)
        client.publish("boundary", [_entry("k1", origin=None)])
        client.consult("boundary", "k1")
        manager._close_stage_cache(bid)

        summary = client.summary()
        stage = summary["stages"]["boundary"]
        assert stage["published"] == 1
        assert stage["hits"] == 1
        # The publish and the consult hit account the same origin once.
        assert [origin["build_id"] for origin in stage["origins"]] == [bid]
        folded = repo.get_build(bid)["stage_cache"]
        assert folded["stages"]["boundary"]["published"] == 1
    finally:
        manager._executor.shutdown(wait=True)


# --- F12: bounded, aggregated failure warnings -------------------------------------------------


def test_first_failure_is_immediately_visible(tmp_path, monkeypatch):
    """A genuine failure warns at once: stage, failure class, and the exception detail."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1")])
    warnings: list[str] = []
    client = _client(store, warn=warnings.append)

    def exploding_read(layer_key: str):
        raise sc.StageCacheError("simulated lock contention")

    monkeypatch.setattr(store, "read", exploding_read)
    result = client.consult("boundary", "k1")
    assert not result.hit
    assert len(warnings) == 1
    assert "boundary" in warnings[0]
    assert "StageCacheError" in warnings[0]
    assert "simulated lock contention" in warnings[0]
    assert "k1" not in warnings[0]  # key digests, never raw keys


def test_repeated_consult_failures_aggregate_into_bounded_warnings(tmp_path, monkeypatch):
    """One persistent failure class over many keys must not emit one warning per consultation."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1")])
    warnings: list[str] = []
    client = _client(store, warn=warnings.append)

    def exploding_read(layer_key: str):
        raise sc.StageCacheError("simulated persistent store failure")

    monkeypatch.setattr(store, "read", exploding_read)
    for i in range(200):
        assert not client.consult("boundary", f"key-{i:04d}").hit

    # First failure + one re-emission per interval: bounded, not per-key.
    assert len(warnings) == 1 + 200 // sc.FAILURE_WARNING_INTERVAL
    assert len(warnings[-1]) < 400  # representative samples, not a per-key message
    assert f"{200} total" in warnings[-1]  # the exact running total stays visible
    joined = "\n".join(warnings)
    assert "boundary" in joined
    assert not any(f"key-{i:04d}" in joined for i in range(200))  # never raw keys


def test_failure_classes_and_stages_aggregate_separately(tmp_path, monkeypatch):
    """A different failure class or stage is a different aggregate, never merged away."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1")])
    client = _client(store)

    def flaky_read(layer_key: str):
        if layer_key.startswith("bad-"):
            raise sc.StageCacheError("persistent")
        raise sqlite3.OperationalError("transient lock")

    monkeypatch.setattr(store, "read", flaky_read)
    for i in range(120):
        assert not client.consult("boundary", f"bad-{i:03d}").hit
    for i in range(30):
        assert not client.consult("nlp", f"flaky-{i:03d}").hit

    summary = client.summary()["stages"]
    boundary_classes = {
        entry["failure_class"]: entry["count"] for entry in summary["boundary"]["failure_warnings"]
    }
    nlp_classes = {
        entry["failure_class"]: entry["count"] for entry in summary["nlp"]["failure_warnings"]
    }
    assert boundary_classes == {"StageCacheError": 120}
    assert nlp_classes == {"OperationalError": 30}


def test_failure_counters_are_exact_and_samples_bounded_in_the_summary(tmp_path, monkeypatch):
    """Exact per-class counts live in the summary; representative samples stay bounded."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1")])
    client = _client(store)

    def exploding_read(layer_key: str):
        raise sc.StageCacheError("persistent")

    monkeypatch.setattr(store, "read", exploding_read)
    for i in range(250):
        assert not client.consult("boundary", f"key-{i:04d}").hit

    stage = client.summary()["stages"]["boundary"]
    # The exact miss counters are unaffected by warning aggregation.
    assert stage["misses"] == 250
    assert stage["invalidation_reasons"][sc.MISS_REASON_CACHE_ERROR] == 250
    entries = stage["failure_warnings"]
    assert len(entries) == 1
    assert entries[0]["failure_class"] == "StageCacheError"
    assert entries[0]["count"] == 250
    assert len(entries[0]["representative_keys"]) == sc.FAILURE_WARNING_SAMPLES
    # Samples are key digests, never raw keys.
    assert not any(f"key-{i:04d}" in str(entries[0]) for i in range(250))


def test_thousands_of_failures_keep_the_warning_volume_bounded(tmp_path, monkeypatch):
    """Deterministic stress: 5,000 failed consultations emit a bounded warning count."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1")])
    warnings: list[str] = []
    client = _client(store, warn=warnings.append)

    def exploding_read(layer_key: str):
        raise sc.StageCacheError("persistent")

    monkeypatch.setattr(store, "read", exploding_read)
    total = 5_000
    for i in range(total):
        assert not client.consult("boundary", f"key-{i:05d}").hit

    expected = 1 + total // sc.FAILURE_WARNING_INTERVAL
    assert len(warnings) == expected
    stage = client.summary()["stages"]["boundary"]
    assert stage["invalidation_reasons"][sc.MISS_REASON_CACHE_ERROR] == total
    assert stage["failure_warnings"][0]["count"] == total


def test_publication_and_flush_failures_stay_visible(tmp_path, monkeypatch):
    """Non-consult failures keep their per-call visibility: bounded call volume, visible skip."""
    store = _store(tmp_path)
    warnings: list[str] = []
    client = _client(store, warn=warnings.append)

    def exploding_publish(entries):
        raise sc.StageCacheError("disk full")

    monkeypatch.setattr(store, "publish_batch", exploding_publish)
    results = client.publish("boundary", [_entry("k1")])
    assert results == []
    assert client.summary()["stages"]["boundary"]["publication_skipped"] == 1
    assert any("publication" in message or "StageCacheError" in message for message in warnings)

    def exploding_flush():
        raise sc.StageCacheError("disk full")

    monkeypatch.setattr(store, "flush_access", exploding_flush)
    assert client.flush_access() == 0
    assert any("flush" in message for message in warnings)
