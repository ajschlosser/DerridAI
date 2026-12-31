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

"""The stage-cache store and client keep their infrastructure promises (plan I5).

Why: the cross-build cache is disposable derived state that must never become
load-bearing. Its store promises create-if-absent publication (the first valid
publisher wins), digest-verified reads where a corrupt row is a safe miss
deleted on sight, batched access accounting that never writes per hit, a
scratch-build read bypass, and a discipline where every operational failure
degrades to a visible miss instead of failing a build.
How: each test drives the store or the client directly over a temporary corpus
root and checks the promise that matters — including the negative paths (a
mid-transaction failure rolls back, a foreign format is ignored rather than
reinterpreted, a broken warning sink cannot fail the consult).
"""

from __future__ import annotations

import hashlib
import sqlite3
import sys
import types
from pathlib import Path

import pytest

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
    identity: sc.ModelIdentity | None = None,
    meta: dict | None = None,
) -> sc.PublishEntry:
    return sc.PublishEntry(
        layer_key=key,
        stage=stage,
        model_identity=identity
        or sc.ModelIdentity(strength=sc.IDENTITY_TAG, value="gemma4:e2b"),
        meta=meta if meta is not None else {"contract": "v1"},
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


def test_published_layers_round_trip_through_the_store(tmp_path):
    """A published layer reads back byte-identical, with its identity, origin, and sizes."""
    store = _store(tmp_path)
    identity = sc.ModelIdentity(
        strength=sc.IDENTITY_DIGEST, value="gemma4:e2b", digest="d" * 64
    )
    results = store.publish_batch(
        [
            _entry(
                "k1",
                payload=b'{"a": 1}',
                identity=identity,
                meta={"contract": "v2", "asset": "a1"},
            ),
        ]
    )
    assert [r.published for r in results] == [True]

    outcome = store.read("k1")
    assert outcome.reason is None and outcome.row is not None
    row = outcome.row
    assert row.payload == b'{"a": 1}'
    assert row.size_bytes == len(b'{"a": 1}')
    assert row.model_identity == identity
    assert row.meta == {"contract": "v2", "asset": "a1"}
    assert row.origin_build_id == "build-a"
    assert row.stage == "boundary"
    assert row.created_at and row.last_accessed
    assert row.payload_sha256 == hashlib.sha256(row.payload).hexdigest()
    assert store.stats() == {"count": 1, "bytes": len(b'{"a": 1}')}


def test_a_cold_store_is_an_ordinary_miss_never_a_warned_failure(tmp_path):
    """Before anything is published, every read is a quiet miss — a cold cache is normal (§4.12)."""
    store = _store(tmp_path)
    warnings: list[str] = []
    client = _client(store, warn=warnings.append)

    outcome = store.read("anything")
    assert outcome.row is None and outcome.reason == sc.MISS_REASON_MISSING
    assert store.listing() == []
    assert store.stats() == {"count": 0, "bytes": 0}
    assert store.clear() == 0

    result = client.consult("boundary", "anything")
    assert not result.hit and result.reason == sc.MISS_REASON_MISSING
    assert warnings == []  # a cold store must not spam the build's warnings


def test_the_first_valid_publisher_wins_and_the_loser_sees_the_retained_origin(
    tmp_path,
):
    """Publication is create-if-absent: the second publisher's row is ignored and its origin reported (§4.11)."""
    store = _store(tmp_path)
    first = store.publish_batch([_entry("k1", payload=b"first", origin="build-a")])
    second = store.publish_batch([_entry("k1", payload=b"second", origin="build-b")])

    assert first[0].published is True
    assert second[0].published is False
    assert second[0].retained_origin_build_id == "build-a"
    assert second[0].retained_created_at  # the loser sees the winner's publication time
    row = store.read("k1").row
    assert (
        row is not None and row.payload == b"first" and row.origin_build_id == "build-a"
    )
    assert second[0].retained_created_at == row.created_at


def test_a_mid_transaction_failure_rolls_the_whole_stage_pass_back(tmp_path):
    """One transaction per stage pass: a failure after the first insert leaves no partial rows (§4.2)."""
    store = _store(tmp_path)
    broken = sc.PublishEntry(
        layer_key="k2",
        stage="boundary",
        # A value no JSON serializer accepts: to_json() raises inside the
        # transaction, after k1 was already inserted.
        model_identity=sc.ModelIdentity(strength=sc.IDENTITY_TAG, value=object()),  # type: ignore[arg-type]
        meta={},
        payload=b"x",
        origin_build_id="build-b",
    )
    with pytest.raises(TypeError):
        store.publish_batch([_entry("k1", payload=b"first"), broken])
    assert store.listing() == []


def test_a_corrupt_payload_is_a_safe_miss_and_the_row_is_removed_on_sight(tmp_path):
    """A digest mismatch never installs, the row is deleted on sight, and the key is not poisoned (§4.2)."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1", payload=b"original")])

    with sqlite3.connect(store.database_path) as connection:
        connection.execute(
            "UPDATE stage_layers SET payload = ? WHERE layer_key = ?",
            (b"corrupted!", "k1"),
        )
        connection.commit()

    outcome = store.read("k1")
    assert outcome.row is None and outcome.reason == sc.MISS_REASON_CORRUPT
    assert store.listing() == []  # deleted on sight

    store.publish_batch([_entry("k1", payload=b"replacement")])
    row = store.read("k1").row
    assert (
        row is not None and row.payload == b"replacement"
    )  # a later publisher can replace it


def test_a_scratch_build_bypasses_reads_and_still_publishes(tmp_path):
    """Scratch means 'recompute my results now': no reads for the build's lifetime, publication unchanged (decision 2)."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1", payload=b"existing", origin="build-a")])
    warnings: list[str] = []
    client = _client(
        store, build_id="build-b", policy=sc.POLICY_SCRATCH, warn=warnings.append
    )

    result = client.consult("boundary", "k1")
    assert not result.hit and result.reason == sc.BYPASS_REASON_SCRATCH
    summary = client.summary()
    assert summary["stages"]["boundary"]["bypassed"] == 1
    assert summary["stages"]["boundary"]["hits"] == 0
    assert (
        summary["stages"]["boundary"]["misses"] == 0
    )  # a policy choice is not a cache failure
    assert warnings == []

    # The scratch build publishes its own result; the existing layer is retained.
    results = client.publish(
        "boundary", [_entry("k1", payload=b"scratch-result", origin="build-a")]
    )
    assert results[0].published is False
    assert results[0].retained_origin_build_id == "build-a"
    assert store.read("k1").row.payload == b"existing"
    # No access was recorded for the bypassed consultation.
    assert store.flush_access("build-b") == 0


def test_cache_failures_degrade_to_a_warned_miss_never_a_build_failure(
    tmp_path, monkeypatch
):
    """Any operational store failure is a visible miss with a bounded warning — the build never fails (§4.8)."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1")])
    warnings: list[str] = []
    client = _client(store, warn=warnings.append)

    def exploding_read(layer_key: str):
        raise sc.StageCacheError("simulated lock contention")

    monkeypatch.setattr(store, "read", exploding_read)
    result = client.consult("boundary", "k1")
    assert not result.hit and result.reason == sc.MISS_REASON_CACHE_ERROR
    assert len(warnings) == 1
    assert "boundary" in warnings[0]
    # The warning carries the key's digest, never the raw key or stored content.
    assert "k1" not in warnings[0]
    summary = client.summary()
    assert summary["stages"]["boundary"]["misses"] == 1
    assert (
        summary["stages"]["boundary"]["invalidation_reasons"][
            sc.MISS_REASON_CACHE_ERROR
        ]
        == 1
    )


def test_a_broken_warning_sink_cannot_fail_the_consult(tmp_path, monkeypatch):
    """The warning channel itself failing is logged and survived, not raised into the build."""
    store = _store(tmp_path)

    def broken_warn(message: str) -> None:
        raise RuntimeError("sink is down")

    client = _client(store, warn=broken_warn)

    def exploding_read(layer_key: str):
        raise sc.StageCacheError("simulated")

    monkeypatch.setattr(store, "read", exploding_read)
    result = client.consult("boundary", "k1")
    assert not result.hit and result.reason == sc.MISS_REASON_CACHE_ERROR


def test_access_accounting_is_batched_never_per_hit(tmp_path):
    """Hits accumulate in the in-memory ledger; one flush persists them (§6 approximate LRU)."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1"), _entry("k2"), _entry("k3")])
    before = {row.layer_key: row.last_accessed for row in store.listing()}
    client = _client(store, build_id="build-b")

    for key in ("k1", "k2", "k1", "k3", "k2"):  # five hits, three distinct keys
        assert client.consult("boundary", key).hit

    # No consult wrote to the store: last_accessed is untouched before the flush.
    after = {row.layer_key: row.last_accessed for row in store.listing()}
    assert after == before
    # One flush commits the ledger; repeated hits on one key collapse to one write.
    assert client.flush_access() == 3
    assert client.flush_access() == 0  # the ledger is drained


def test_a_flush_against_an_evicted_row_is_a_silent_no_op(tmp_path):
    """A flush whose target row was concurrently evicted loses the access quietly (§6, accepted)."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1")])
    client = _client(store, build_id="build-b")
    assert client.consult("boundary", "k1").hit
    assert store.delete(["k1"]) == 1
    assert client.flush_access() == 0


def test_clear_and_delete_report_what_actually_went(tmp_path):
    """Clear deletes in batches and counts; delete counts rows that actually went."""
    store = _store(tmp_path)
    store.publish_batch(
        [_entry(f"k{i}") for i in range(1200)]
    )  # spans several DELETE_BATCH-sized batches
    assert store.stats()["count"] == 1200
    assert store.clear() == 1200
    assert store.stats() == {"count": 0, "bytes": 0}

    store.publish_batch([_entry("k1"), _entry("k2")])
    # A duplicate key and an absent key contribute nothing to the count.
    assert store.delete(["k1", "k1", "k4"]) == 1
    assert [row.layer_key for row in store.listing()] == ["k2"]


def test_identity_strength_rules_follow_the_recorded_policy():
    """§4.4 rule 3: digests decide when both are known; one-sided knowledge reuses with its limitation recorded."""
    digest = sc.ModelIdentity(strength=sc.IDENTITY_DIGEST, value="m", digest="d1")
    other = sc.ModelIdentity(strength=sc.IDENTITY_DIGEST, value="m", digest="d2")
    tag = sc.ModelIdentity(strength=sc.IDENTITY_TAG, value="m")
    label = sc.ModelIdentity(strength=sc.IDENTITY_LABEL, value="m")

    assert (
        sc.evaluate_identity_strength(digest, digest)
        == sc.IDENTITY_STRENGTH_DIGEST_VERIFIED
    )
    assert sc.evaluate_identity_strength(digest, other) == sc.IDENTITY_MISMATCH
    # Mixed strength: the layer was published under a digest this build cannot verify.
    assert (
        sc.evaluate_identity_strength(digest, None) == sc.IDENTITY_STRENGTH_DOWNGRADED
    )
    assert sc.evaluate_identity_strength(digest, tag) == sc.IDENTITY_STRENGTH_DOWNGRADED
    # Unknown digests on both sides: the tag-level match stands, limitation carried.
    assert sc.evaluate_identity_strength(tag, other) == sc.IDENTITY_STRENGTH_TAG_ONLY
    assert sc.evaluate_identity_strength(tag, None) == sc.IDENTITY_STRENGTH_TAG_ONLY
    assert sc.evaluate_identity_strength(label, None) == sc.IDENTITY_STRENGTH_LABEL


def test_a_digest_mismatch_is_a_guaranteed_miss_but_a_downgrade_still_hits(tmp_path):
    """Changed weights behind an identical tag never reuse; a discovery failure reuses with the downgrade visible."""
    store = _store(tmp_path)
    published = sc.ModelIdentity(strength=sc.IDENTITY_DIGEST, value="m", digest="d1")
    store.publish_batch([_entry("k1", identity=published)])
    client = _client(store)

    mismatched = client.consult(
        "boundary",
        "k1",
        current_identity=sc.ModelIdentity(
            strength=sc.IDENTITY_DIGEST, value="m", digest="d2"
        ),
    )
    assert not mismatched.hit and mismatched.reason == sc.MISS_REASON_MODEL_IDENTITY

    verified = client.consult(
        "boundary",
        "k1",
        current_identity=sc.ModelIdentity(
            strength=sc.IDENTITY_DIGEST, value="m", digest="d1"
        ),
    )
    assert verified.hit
    assert (
        client.summary()["stages"]["boundary"]["identity_strengths"][
            sc.IDENTITY_STRENGTH_DIGEST_VERIFIED
        ]
        == 1
    )

    downgraded = client.consult("boundary", "k1", current_identity=None)
    assert downgraded.hit
    assert (
        client.summary()["stages"]["boundary"]["identity_strengths"][
            sc.IDENTITY_STRENGTH_DOWNGRADED
        ]
        == 1
    )


def test_oversized_metadata_is_rejected_before_anything_is_written(tmp_path):
    """The meta bound fails the publication visibly; the store keeps no partial state (§4.7)."""
    store = _store(tmp_path)
    client = _client(store, warn=lambda message: None)
    oversized = _entry("k1", meta={"blob": "x" * (sc.META_MAX_BYTES + 1)})
    with pytest.raises(ValueError, match="bound"):
        store.publish_batch([oversized])
    assert store.listing() == []

    results = client.publish("boundary", [oversized])
    assert results == []
    assert client.summary()["stages"]["boundary"]["publication_skipped"] == 1


def test_the_registry_hands_out_one_store_per_root_and_invalidation_resets_ledgers(
    tmp_path,
):
    """The process shares one store per corpus tree; bulk replacement clears in-memory access state (§4.8)."""
    first = sc.get_stage_store(tmp_path / "corpus")
    assert sc.get_stage_store(tmp_path / "corpus") is first
    other = sc.get_stage_store(tmp_path / "other")
    assert other is not first

    first.record_access("build-b", "k1")
    sc.invalidate_stage_cache_state()
    assert first.flush_access("build-b") == 0  # the ledger was reset, nothing to flush


def test_a_foreign_format_store_is_ignored_never_reinterpreted(tmp_path):
    """A newer format version is an operational anomaly: visible misses, and the file is left alone (§4.12)."""
    store = _store(tmp_path)
    store.directory.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(store.database_path) as connection:
        # Schema-compatible with a valid row: if version acceptance were ever
        # removed, the row would be served as a hit, and this test would fail —
        # the check must refuse on the VERSION, not trip over the schema.
        connection.execute(
            """
            CREATE TABLE stage_layers (
                layer_key       TEXT PRIMARY KEY,
                stage           TEXT NOT NULL,
                created_at      TEXT NOT NULL,
                last_accessed   TEXT NOT NULL,
                size_bytes      INTEGER NOT NULL,
                payload_sha256  TEXT NOT NULL,
                origin_build_id TEXT,
                model_identity  TEXT NOT NULL,
                meta            TEXT NOT NULL,
                payload         BLOB NOT NULL
            )
            """
        )
        connection.execute(
            "INSERT INTO stage_layers VALUES ('legacy-row', 'boundary', 't', 't', 6, ?, NULL, '{}', '{}', ?)",
            (hashlib.sha256(b"legacy").hexdigest(), b"legacy"),
        )
        connection.execute(f"PRAGMA user_version={sc.STORE_SCHEMA_VERSION + 1}")
        connection.commit()
    before = store.database_path.read_bytes()

    with pytest.raises(sc.StageCacheError):
        store.read("legacy-row")
    warnings: list[str] = []
    client = _client(store, warn=warnings.append)
    result = client.consult("boundary", "legacy-row")
    assert not result.hit and result.reason == sc.MISS_REASON_CACHE_ERROR
    assert len(warnings) == 1
    # The foreign file is untouched: ignored, never reinterpreted or purged by this version.
    assert store.database_path.read_bytes() == before
    with sqlite3.connect(store.database_path) as connection:
        assert (
            int(connection.execute("PRAGMA user_version").fetchone()[0])
            == sc.STORE_SCHEMA_VERSION + 1
        )


def test_the_visibility_summary_is_bounded_and_key_hygienic(tmp_path):
    """The build-summary block caps its digest/origin lists and never carries raw keys or content (§4.9, PUB-ID-004)."""
    store = _store(tmp_path)
    client = _client(store)
    for i in range(sc.MAX_REPORTED_KEYS + 8):
        store.publish_batch(
            [_entry(f"key-{i:04d}", payload=f"payload-content-{i}".encode())]
        )
    for i in range(sc.MAX_REPORTED_KEYS + 8):
        client.consult("boundary", f"key-{i:04d}")

    summary = client.summary()
    stage = summary["stages"]["boundary"]
    assert len(stage["layer_key_digests"]) == sc.MAX_REPORTED_KEYS
    assert stage["hits"] == sc.MAX_REPORTED_KEYS + 8
    joined = repr(stage)
    assert "key-00" not in joined  # digests, never raw keys
    assert "payload-content" not in joined


def test_a_client_publishes_as_its_own_build(tmp_path):
    """The client stamps its build id as the publication origin; an explicit origin is honored."""
    store = _store(tmp_path)
    client = _client(store, build_id="build-b")
    results = client.publish("boundary", [_entry("k1", origin=None)])
    assert results[0].published is True
    assert store.read("k1").row.origin_build_id == "build-b"

    client.publish("boundary", [_entry("k2", origin="build-c")])
    assert store.read("k2").row.origin_build_id == "build-c"
