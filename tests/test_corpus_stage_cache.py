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
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

try:
    import chromadb  # noqa: F401
except ModuleNotFoundError:
    sys.modules["chromadb"] = types.SimpleNamespace()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

from app.corpus import stage_cache as sc
from app.data_retention import RetentionPolicy, RetentionRule, RetentionService
from app.pipelines.store import PipelineStore

# The publication regression publishes a real build: keep it independent of
# derived-index workers, exactly as the delta-write acceptance file does.
# Without the stub the exemplar projection touches the application-level Chroma
# store, and a same-process admin backup/restore test that swaps the vector
# store directory collides with the handle.
pytestmark = pytest.mark.usefixtures("isolated_metadata_projection")


class _Settings:
    """The settings-repository stub the retention service needs."""

    def __init__(self):
        self.values = {}

    def get_setting(self, key):
        return self.values.get(key)

    def put_setting(self, key, value):
        self.values[key] = value


@pytest.fixture
def stage_world(tmp_path):
    """A retention service wired to a stage-cache store on a temporary corpus tree."""
    database = PipelineStore(tmp_path / "system.sqlite3").database
    store = sc.StageCacheStore(tmp_path / "corpus")
    settings = _Settings()
    service = RetentionService(
        settings_repository=settings,
        pipeline_database=database,
        job_managers=lambda: [],
        response_cache_collection=lambda: None,
        known_trace_features=lambda: [],
        stage_cache_store=lambda: store,
    )
    return SimpleNamespace(store=store, service=service, settings=settings, database=database)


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


def test_a_rejected_install_is_a_miss_and_invalidates_the_observed_row(tmp_path):
    """§4.5: a rejected installation is a miss — accurate reporting plus later reuse.

    A row whose payload verifies by digest but fails the consumer's install
    gate must not count as reuse, and must not shadow valid publishers
    forever (INSERT OR IGNORE keeps the first row). Recording the rejection
    reclassifies the consultation's optimistic hit into a miss carrying the
    invalidation reason, and invalidates the observed row so the next valid
    publish lands and subsequent builds get a genuine hit.
    """
    store = _store(tmp_path)
    client = _client(store)

    store.publish_batch([_entry("k-bad", payload=b'{"unusable": true}')])
    consulted = client.consult("boundary", "k-bad")
    assert consulted.hit
    assert client.summary()["stages"]["boundary"]["hits"] == 1

    client.record_install_rejection("boundary", "k-bad", consulted)

    summary = client.summary()["stages"]["boundary"]
    assert summary["hits"] == 0, "a rejected install must not count as reuse"
    assert summary["misses"] == 1
    assert summary["invalidation_reasons"][sc.MISS_REASON_INSTALL_REJECTED] == 1

    # The observed row is gone: a later valid publisher replaces the key.
    published = store.publish_batch([_entry("k-bad", payload=b'{"valid": true}')])
    assert published[0].published is True
    second = client.consult("boundary", "k-bad")
    assert second.hit and b"valid" in (second.payload or b"")


def test_rejection_invalidation_survives_a_concurrent_replacement(tmp_path):
    """Compare-before-delete: a repair that already replaced the row survives.

    If the observed row was replaced between the consultation and the
    rejection (retention eviction plus a valid publish, for example), the
    invalidation is a no-op against the replacement — it must not destroy
    the valid row the key exists to serve.
    """
    store = _store(tmp_path)
    client = _client(store)

    store.publish_batch([_entry("k-race", payload=b'{"bad": true}')])
    consulted = client.consult("boundary", "k-race")
    assert consulted.hit

    # A concurrent repair replaces the row with a valid payload.
    with sqlite3.connect(store.database_path) as connection:
        connection.execute("DELETE FROM stage_layers WHERE layer_key = ?", ("k-race",))
        connection.commit()
    store.publish_batch([_entry("k-race", payload=b'{"valid": true}')])

    client.record_install_rejection("boundary", "k-race", consulted)

    row = store.read("k-race").row
    assert row is not None and row.payload == b'{"valid": true}', (
        "the invalidation destroyed a concurrent valid replacement"
    )


def test_recording_a_rejection_for_a_miss_changes_nothing(tmp_path):
    """The hook is a no-op unless the consultation actually hit."""
    store = _store(tmp_path)
    client = _client(store)

    miss = client.consult("boundary", "k-absent")
    assert not miss.hit
    client.record_install_rejection("boundary", "k-absent", miss)

    summary = client.summary()["stages"]["boundary"]
    assert summary["hits"] == 0
    assert summary["misses"] == 1  # the original missing-layer miss only
    assert summary["invalidation_reasons"] == {"missing": 1}  # no rejection added


def test_origin_is_recorded_at_acceptance_never_at_consultation(tmp_path):
    """F5: the origin ledger discloses the layers the build actually used.

    Consultation used to record the origin before installation, so a
    rejected hit left an origin entry standing with zero accepted hits —
    the ledger claimed a reuse that never happened, and a later flush by
    key could even attribute the rejected row's access to its replacement.
    The origin is now recorded at install acceptance: a rejected consult
    leaves no trace, and an accepted one discloses the origin.
    """
    store = _store(tmp_path)
    client = _client(store)

    store.publish_batch([_entry("k-origin-rejected", payload=b'{"unusable": true}')])
    consulted = client.consult("boundary", "k-origin-rejected")
    assert consulted.hit
    client.record_install_rejection("boundary", "k-origin-rejected", consulted)

    summary = client.summary()["stages"]["boundary"]
    assert summary["hits"] == 0
    assert summary["origins"] == [], (
        "a rejected consult left an origin entry with no accepted hit"
    )

    # An accepted consultation records its origin at acceptance.
    store.publish_batch([_entry("k-origin-accepted", payload=b'{"valid": true}')])
    accepted = client.consult("boundary", "k-origin-accepted")
    assert accepted.hit
    client.record_install_acceptance("boundary", accepted)
    summary = client.summary()["stages"]["boundary"]
    assert [origin["build_id"] for origin in summary["origins"]] == ["build-a"]


def test_access_flush_never_attributed_to_a_replacement_row(tmp_path):
    """F5: the access ledger is scoped to the row the consultation observed.

    The rejected row's pending access used to flush by layer key alone, so
    a valid replacement published in the meantime absorbed an access it
    never saw — its LRU bookkeeping described a reuse that never happened.
    The ledger now carries the observed row's creation time and the flush
    compares it; a genuine accepted access still reaches its own row.
    """
    store = _store(tmp_path)
    client = _client(store)
    store.publish_batch([_entry("k-access-scope", payload=b'{"bad": true}')])

    consulted = client.consult("boundary", "k-access-scope")
    assert consulted.hit
    client.record_install_rejection("boundary", "k-access-scope", consulted)
    # The invalidation removed the observed row; a valid publisher replaced it.
    store.publish_batch([_entry("k-access-scope", payload=b'{"valid": true}')])

    def row_state():
        with sqlite3.connect(store.database_path) as connection:
            return connection.execute(
                "SELECT last_accessed FROM stage_layers WHERE layer_key = ?",
                ("k-access-scope",),
            ).fetchone()

    before = row_state()[0]
    client.flush_access()
    assert row_state()[0] == before, (
        "the replacement row absorbed the rejected row's pending access"
    )

    # The positive control: an accepted access still reaches its own row.
    accepted = client.consult("boundary", "k-access-scope")
    assert accepted.hit
    client.flush_access()
    assert row_state()[0] != before, "an accepted access never reached its observed row"


def test_merge_stage_cache_summaries_accumulates_a_later_runs_counters():
    """§4.9: a build's block describes TOTAL participation across its runs.

    A resumed build, hands-free mode, or a metadata rerun closes at its
    terminal boundary; the later summary merges into the earlier one —
    counters and per-class aggregates sum, bounded lists deduplicate under
    the store's caps with the most recent entries surviving, and a new
    stage joins the union.
    """
    existing = {
        "policy": "reuse",
        "stages": {
            "boundary": {
                "hits": 3, "misses": 1, "bypassed": 0, "published": 2, "publication_skipped": 0,
                "invalidation_reasons": {"missing": 1},
                "layer_key_digests": ["a" * 16, "b" * 16],
                "origins": [{"build_id": "b1", "published_at": "t1"}],
                "identity_strengths": {"digest": 3},
                "failure_warnings": [
                    {"failure_class": "StoreUnavailable", "count": 2, "representative_keys": ["k1"]}
                ],
            },
        },
    }
    incoming = {
        "policy": "reuse",
        "stages": {
            "boundary": {
                "hits": 1, "misses": 0, "bypassed": 0, "published": 1, "publication_skipped": 0,
                "invalidation_reasons": {"install_gate_rejected": 1},
                "layer_key_digests": ["b" * 16, "c" * 16],
                "origins": [
                    {"build_id": "b1", "published_at": "t1"}, {"build_id": "b2", "published_at": "t2"},
                ],
                "identity_strengths": {"label": 1},
                "failure_warnings": [
                    {"failure_class": "StoreUnavailable", "count": 1, "representative_keys": ["k1", "k2"]}
                ],
            },
            "nlp_annotations": {
                "hits": 0, "misses": 2, "bypassed": 0, "published": 2, "publication_skipped": 0,
                "invalidation_reasons": {}, "layer_key_digests": [], "origins": [],
                "identity_strengths": {}, "failure_warnings": [],
            },
        },
    }
    merged = sc.merge_stage_cache_summaries(existing, incoming)
    boundary = merged["stages"]["boundary"]
    assert boundary["hits"] == 4 and boundary["misses"] == 1 and boundary["published"] == 3
    assert boundary["invalidation_reasons"] == {"missing": 1, "install_gate_rejected": 1}
    assert boundary["identity_strengths"] == {"digest": 3, "label": 1}
    assert boundary["layer_key_digests"] == ["a" * 16, "b" * 16, "c" * 16]
    assert boundary["origins"] == [
        {"build_id": "b1", "published_at": "t1"}, {"build_id": "b2", "published_at": "t2"},
    ]
    assert boundary["failure_warnings"] == [
        {"failure_class": "StoreUnavailable", "count": 3, "representative_keys": ["k1", "k2"]}
    ]
    assert merged["stages"]["nlp_annotations"]["misses"] == 2  # a new stage joins


def test_merge_stage_cache_summaries_bounds_the_merged_lists():
    """The merged bounded lists keep the store's cap, most recent entries last."""
    existing = {"stages": {"boundary": {"layer_key_digests": [f"{i:016x}" for i in range(30)], "origins": []}}}
    incoming = {"stages": {"boundary": {"layer_key_digests": [f"{i:016x}" for i in range(20, 40)], "origins": []}}}
    merged = sc.merge_stage_cache_summaries(existing, incoming)["stages"]["boundary"]
    assert len(merged["layer_key_digests"]) == sc.MAX_REPORTED_KEYS
    assert merged["layer_key_digests"][-1] == f"{39:016x}"


def test_merge_stage_cache_summaries_degrades_a_missing_or_malformed_earlier_block():
    """Disposable telemetry: the fold never fails on a malformed earlier block."""
    incoming = {"policy": "reuse", "stages": {"boundary": {"hits": 1}}}
    assert sc.merge_stage_cache_summaries(None, incoming) == incoming
    merged = sc.merge_stage_cache_summaries({"stages": "not-a-dict"}, incoming)
    assert merged["stages"]["boundary"]["hits"] == 1
    assert merged["stages"]["boundary"]["misses"] == 0  # the shape is completed, not grafted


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


# --- Retention registration (plan I5, §6) --------------------------------------------------


def _stage_row(service: RetentionService) -> dict:
    rows = {row["store_id"]: row for row in service.overview()["stores"]}
    return rows["corpus_stage_cache"]


def test_the_stage_cache_is_registered_and_reports_its_sizes(stage_world):
    """The store appears in the retention overview with its real sizes and the built-in cap (§6)."""
    stage_world.store.publish_batch([_entry("k1", payload=b"abc"), _entry("k2", payload=b"de")])
    row = _stage_row(stage_world.service)
    assert row["count"] == 2
    assert row["bytes"] == 5
    assert row["effective_rule"] == {"mode": "max_size_gb", "value": 4.0}
    assert row.get("error") is None


def test_a_cold_store_reports_zero_without_error(stage_world):
    """A cache that has never published is normal state, not a retention failure (§4.12)."""
    row = _stage_row(stage_world.service)
    assert row["count"] == 0
    assert row["bytes"] == 0
    assert "error" not in row


def test_items_report_last_accessed_as_created_at(stage_world):
    """The documented approximate-LRU mapping: created_at carries the layer's last access (§6)."""
    store = stage_world.store
    store.publish_batch([_entry("k1"), _entry("k2")])
    store.record_access("build-x", "k1", accessed_at="2027-02-01T00:00:00+00:00")
    store.record_access("build-x", "k2", accessed_at="2027-03-01T00:00:00+00:00")
    assert store.flush_access("build-x") == 2
    retention = next(s for s in stage_world.service.stores() if s.store_id == "corpus_stage_cache")
    items = {item.key: item for item in retention.items()}
    assert items["k1"].created_at == datetime(2027, 2, 1, tzinfo=UTC)
    assert items["k2"].created_at == datetime(2027, 3, 1, tzinfo=UTC)
    assert items["k1"].size == len(_entry("k1").payload)


def test_the_size_cap_evicts_least_recently_accessed_first(stage_world):
    """Oldest-first eviction over the last-accessed mapping is LRU: the never-accessed layer goes first (§6)."""
    store = stage_world.store
    payload = b"x" * 400_000
    store.publish_batch([_entry("k1", payload=payload), _entry("k2", payload=payload), _entry("k3", payload=payload)])
    # k3 is never accessed, so its last-accessed time stays at the publish
    # time. k2 and k1 are accessed in that order through the batched ledger.
    # The access times are derived from k3's actual creation time so the
    # never-accessed layer is the LRU victim at any wall clock — hardcoded
    # access dates rot once the real clock passes them (found 2027-01-02).
    base = datetime.fromisoformat(store.read("k3").row.created_at)
    store.record_access("build-x", "k2", accessed_at=(base + timedelta(minutes=1)).isoformat())
    store.record_access("build-x", "k1", accessed_at=(base + timedelta(minutes=2)).isoformat())
    assert store.flush_access("build-x") == 2

    stage_world.service.save_policy(RetentionPolicy(
        stores={"corpus_stage_cache": RetentionRule(mode="max_size_gb", value=0.001)}  # 1 MB cap
    ))
    result = stage_world.service.apply(store_ids={"corpus_stage_cache"})
    row = next(r for r in result["stores"] if r["store_id"] == "corpus_stage_cache")
    assert row["removed_count"] == 1
    # The oldest-accessed layer was evicted; the two recent accesses survived.
    assert store.read("k3").reason == sc.MISS_REASON_MISSING
    assert store.read("k1").row is not None
    assert store.read("k2").row is not None


def test_age_rules_are_rejected_for_the_stage_cache(stage_world):
    """An age rule would evict by last access while named for creation age; it is refused clearly (§6)."""
    with pytest.raises(ValueError, match="does not support max_age_days"):
        stage_world.service.save_policy(RetentionPolicy(
            stores={"corpus_stage_cache": RetentionRule(mode="max_age_days", value=30)}
        ))


def test_an_inherited_age_rule_falls_back_to_the_cap(stage_world):
    """The system default cannot drag the store into age eviction; the built-in cap governs (§6)."""
    stage_world.service.save_policy(RetentionPolicy(default=RetentionRule(mode="max_age_days", value=30)))
    store = stage_world.store
    store.publish_batch([_entry("k1")])
    store.record_access("build-x", "k1", accessed_at="2020-01-01T00:00:00+00:00")  # ancient access
    assert store.flush_access("build-x") == 1

    row = _stage_row(stage_world.service)
    assert row["effective_rule"] == {"mode": "max_size_gb", "value": 4.0}
    result = stage_world.service.apply(store_ids={"corpus_stage_cache"})
    applied = next(r for r in result["stores"] if r["store_id"] == "corpus_stage_cache")
    assert applied.get("removed_count", 0) == 0
    assert store.read("k1").row is not None  # the ancient-access layer survived


def test_an_unsupported_stored_override_is_downgraded_with_a_visible_note(stage_world):
    """A policy stored before the mode restriction existed degrades visibly, never silently (§6)."""
    stage_world.settings.values["data_retention"] = {
        "default": {"mode": "keep"},
        "stores": {"corpus_stage_cache": {"mode": "max_age_days", "value": 30}},
    }
    store = stage_world.store
    store.publish_batch([_entry("k1")])
    store.record_access("build-x", "k1", accessed_at="2020-01-01T00:00:00+00:00")
    store.flush_access("build-x")

    row = _stage_row(stage_world.service)
    assert row["effective_rule"] == {"mode": "max_size_gb", "value": 4.0}
    assert "note" in row
    result = stage_world.service.apply(store_ids={"corpus_stage_cache"})
    applied = next(r for r in result["stores"] if r["store_id"] == "corpus_stage_cache")
    assert applied.get("removed_count", 0) == 0
    assert store.read("k1").row is not None


def test_keep_override_is_honored(stage_world):
    """An explicit keep is accepted for the store and evicts nothing (§6)."""
    stage_world.service.save_policy(RetentionPolicy(
        stores={"corpus_stage_cache": RetentionRule(mode="keep")}
    ))
    row = _stage_row(stage_world.service)
    assert row["effective_rule"]["mode"] == "keep"


def test_a_broken_stage_cache_store_does_not_hide_the_others(stage_world):
    """Per-store failure isolation: an unreadable stage cache reports its own error and nothing more (§6)."""

    class BrokenStore:
        def listing(self):
            raise RuntimeError("disk unreadable")

    broken = RetentionService(
        settings_repository=stage_world.settings,
        pipeline_database=stage_world.database,
        job_managers=lambda: [],
        response_cache_collection=lambda: None,
        known_trace_features=lambda: [],
        stage_cache_store=lambda: BrokenStore(),
    )
    rows = {row["store_id"]: row for row in broken.overview()["stores"]}
    assert "error" in rows["corpus_stage_cache"]
    assert "error" not in rows["job_history"]


# --- Build policy field and invalidation hook (plan §5, §4.8) -------------------------------


def test_the_build_policy_field_defaults_to_reuse_and_validates():
    """The create model carries the policy decision: reuse is the default, scratch the only alternative (§5)."""
    from app.models import PdfCorpusBuildCreate
    from pydantic import ValidationError

    assert PdfCorpusBuildCreate(asset_id="a").stage_cache_policy == "reuse"
    # exclude_none keeps defaulted fields, so the value persists verbatim.
    dumped = PdfCorpusBuildCreate(asset_id="a", stage_cache_policy="scratch").model_dump(exclude_none=True)
    assert dumped["stage_cache_policy"] == "scratch"
    with pytest.raises(ValidationError):
        PdfCorpusBuildCreate(asset_id="a", stage_cache_policy="whatever")


def test_the_policy_field_lands_in_the_build_summary(tmp_path):
    """create_build persists the policy verbatim, so every consumer reads the build's real policy."""
    from app.corpus import corpus_builder as cb

    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    build = repo.create_build({"asset_id": "a", "stage_cache_policy": "scratch"})
    assert repo.get_build(build["build_id"])["stage_cache_policy"] == "scratch"


def test_the_write_state_invalidation_hook_resets_stage_cache_ledgers(tmp_path):
    """A restore or destructive reset replaces the store tree under the live process; the hook drops the ledgers (§4.8)."""
    from app.corpus import corpus_builder as cb

    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    try:
        store = sc.get_stage_store(repo.root)
        store.publish_batch([_entry("k1")])
        store.record_access("build-x", "k1")
        manager.invalidate_corpus_write_state()
        assert store.flush_access("build-x") == 0  # the ledger was dropped by the hook
    finally:
        manager._executor.shutdown(wait=True)


# --- Reuse visibility: build block, ledger disclosure, PUB-ID-004 (plan §4.9) ------------------


def test_a_hit_carries_its_reuse_basis_for_per_entry_disclosure(tmp_path):
    """A consulted hit reports its identity strength, so a ledger entry can disclose it per entry (§4.9)."""
    store = _store(tmp_path)
    store.publish_batch(
        [_entry("k1", identity=sc.ModelIdentity(strength=sc.IDENTITY_TAG, value="model-x"))]
    )
    client = sc.StageCacheClient(store, build_id="build-b")
    result = client.consult(
        "boundary",
        "k1",
        current_identity=sc.ModelIdentity(strength=sc.IDENTITY_TAG, value="model-x"),
    )
    assert result.hit
    assert result.identity_strength == sc.IDENTITY_STRENGTH_TAG_ONLY
    assert sc.reuse_disclosure(result) == {
        "reuse_origin_build_id": "build-a",
        "reuse_identity_strength": "tag-only",
        "reuse_published_at": result.published_at,
    }


def test_a_miss_carries_no_disclosure_and_a_downgrade_is_flagged(tmp_path):
    """Misses disclose nothing; the mixed-strength case is flagged, never hidden (§4.4, §4.9)."""
    store = _store(tmp_path)
    store.publish_batch(
        [
            _entry(
                "k1",
                identity=sc.ModelIdentity(
                    strength=sc.IDENTITY_DIGEST, value="model-x", digest="d1"
                ),
            )
        ]
    )
    client = sc.StageCacheClient(store, build_id="build-b")
    assert sc.reuse_disclosure(client.consult("boundary", "absent")) == {}
    # The layer was published under a known digest; this build's discovery
    # produced none, so the reuse is allowed but flagged.
    hit = client.consult(
        "boundary",
        "k1",
        current_identity=sc.ModelIdentity(strength=sc.IDENTITY_TAG, value="model-x"),
    )
    assert hit.hit
    assert hit.identity_strength == sc.IDENTITY_STRENGTH_DOWNGRADED
    assert (
        sc.reuse_disclosure(hit)["reuse_identity_strength"]
        == sc.IDENTITY_STRENGTH_DOWNGRADED
    )


def test_the_client_takes_the_build_policy_and_rides_the_warning_channel(tmp_path):
    """Client creation honors the build's policy; a cache failure warns on the build (§4.8, §4.9)."""
    from app.corpus import corpus_builder as cb

    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    scratch_bid = repo.create_build({"asset_id": "a", "stage_cache_policy": "scratch"})["build_id"]
    reuse_bid = repo.create_build({"asset_id": "b"})["build_id"]
    # A store file that is not a database at all: the read fails, and the
    # failure must degrade to a warned miss on the build's warning channel —
    # never a build failure.
    cache_dir = repo.root / sc.STAGE_CACHE_DIR_NAME
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / sc.STORE_FILE_NAME).write_bytes(b"not a sqlite database")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    try:
        assert manager._stage_cache_client(scratch_bid).policy == "scratch"
        client = manager._stage_cache_client(reuse_bid)
        assert client.policy == sc.POLICY_REUSE
        assert manager._stage_cache_client(reuse_bid) is client  # one client per build
        result = client.consult("boundary", "k1")
        assert not result.hit
        assert result.reason == sc.MISS_REASON_CACHE_ERROR
        warnings = repo.get_build(reuse_bid).get("warnings") or []
        assert any("stage cache" in str(w) for w in warnings)
    finally:
        manager._executor.shutdown(wait=True)


def test_the_terminal_boundary_folds_the_bounded_summary_into_the_build(tmp_path):
    """Build end flushes the access ledger, folds the bounded summary, drops the client (§4.9, §6)."""
    from app.corpus import corpus_builder as cb

    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    build = repo.create_build({"asset_id": "a"})
    bid = build["build_id"]
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    try:
        client = manager._stage_cache_client(bid)
        client.publish("boundary", [_entry("k1"), _entry("k2")])
        client.consult("boundary", "k1")
        client.record_access("k1")
        flushed = []
        original_flush = client.flush_access
        client.flush_access = lambda: (flushed.append(True), original_flush())[1]

        manager._close_stage_cache(bid)

        assert flushed == [True]  # the build-end access flush (§6)
        block = repo.get_build(bid)["stage_cache"]
        assert block["policy"] == "reuse"
        stage = block["stages"]["boundary"]
        assert stage["published"] == 2
        assert stage["hits"] == 1
        assert stage["misses"] == 0
        assert bid not in manager._stage_cache_clients  # only in-flight builds are held
    finally:
        manager._executor.shutdown(wait=True)


def test_the_pipeline_end_folds_the_summary_even_on_an_early_exit(tmp_path, monkeypatch):
    """The pipeline's terminal boundary folds whatever cache activity the build touched (§4.9)."""
    from app.corpus import corpus_builder as cb

    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    build = repo.create_build({"asset_id": "a"})
    bid = build["build_id"]
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    try:
        client = manager._stage_cache_client(bid)
        client.publish("metadata", [_entry("k1")])
        # A build whose preparation ends early still reaches the terminal boundary.
        monkeypatch.setattr(manager, "_prepare_build_scope", lambda *a, **k: None)
        manager._run(bid, {})
        block = repo.get_build(bid)["stage_cache"]
        assert block["stages"]["metadata"]["published"] == 1
        assert bid not in manager._stage_cache_clients
    finally:
        manager._executor.shutdown(wait=True)


def test_a_build_that_never_touched_the_cache_gets_no_block(tmp_path):
    """Existing builds are unaffected: no client, no fold, no stage_cache key (§13 I5 row)."""
    from app.corpus import corpus_builder as cb

    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    build = repo.create_build({"asset_id": "a"})
    bid = build["build_id"]
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    try:
        manager._close_stage_cache(bid)
        assert "stage_cache" not in repo.get_build(bid)
    finally:
        manager._executor.shutdown(wait=True)


def _install_publishable(repo):
    """An asset, a ready build, and two accepted complete records (the acceptance-file idiom)."""
    import json

    from app.corpus import corpus_builder as cb

    asset = {
        "asset_id": "pdf-test", "sha256": "source-sha", "filename": "test.pdf",
        "page_count": 1, "block_count": 2, "ocr_pages": 0, "warnings": [],
        "metadata": {}, "pages": [],
    }
    cb._json_write(repo.asset_meta_path("pdf-test"), asset)
    repo.asset_blocks_path("pdf-test").write_text(
        "".join(
            json.dumps({
                "block_id": block_id, "page": 1, "bbox": [0, 0, 1, 1], "type": "paragraph",
                "text": text, "extraction_method": "native", "confidence": 1.0,
            }) + "\n"
            for block_id, text in (("b1", "Record text"), ("b2", "Second record text"))
        ),
        encoding="utf-8",
    )
    build = repo.create_build({
        "asset_id": "pdf-test", "source_sha256": "source-sha", "source_filename": "test.pdf",
        "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION,
        "profile_version": 8, "app_version": "0.60.0",
        "document_prompt_version": cb.DOCUMENT_PROMPT_VERSION,
        "segmentation_prompt_version": cb.SEGMENTATION_PROMPT_VERSION,
        "metadata_prompt_version": cb.METADATA_PROMPT_VERSION,
        "provider": "ollama", "model": "profile-model",
        "request": {"provider_profile_id": "primary", "record_sizing": {"preferred_record_chars": 1750}},
        "manifest": {"title": "Test Book", "document_author": "Test Author"},
        "validation": {"valid": True},
    })
    bid = build["build_id"]
    review_fields = {
        "region_type": {"status": "human_confirmed"},
        "primary_text": {"status": "human_confirmed"},
        "discourse_role": {"status": "human_confirmed"},
    }
    repo.save_records(bid, [
        {
            "record_id": record_id, "record_revision": 1, "text": text, "text_length": len(text),
            "source_asset_id": "pdf-test", "source_block_ids": [block_id],
            "source_spans": [{"block_id": block_id, "page": 1}],
            "accepted": True, "review_disposition": "accepted", "needs_review": False,
            "region_type": "main_text", "primary_text": True, "discourse_role": "assertion",
            "metadata_complete": True, "metadata_incomplete_fields": [],
            "metadata_field_status": dict(review_fields),
        }
        for record_id, block_id, text in (
            ("r1", "b1", "Record text"), ("r2", "b2", "Second record text"),
        )
    ])
    build = repo.get_build(bid)
    build.update({
        "record_count": 2, "accepted_count": 2, "rejected_count": 0, "needs_review_count": 0,
        "validation": {"valid": True}, "status": "ready", "stage": "ready", "progress": 0.98,
    })
    repo.save_build(build)
    return bid


def test_ledger_disclosures_survive_the_record_round_trip(tmp_path):
    """Per-entry cache disclosures persist with the record: they are build-ledger state (§4.9)."""
    from app.corpus import corpus_builder as cb

    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    bid = _install_publishable(repo)
    result = sc.ConsultResult(
        hit=True,
        origin_build_id="build-x",
        published_at="2027-01-01T00:00:00+00:00",
        identity_strength=sc.IDENTITY_STRENGTH_TAG_ONLY,
    )
    disclosure = sc.reuse_disclosure(result)
    assert disclosure

    def decorate(rows: list[dict]) -> None:
        rows[0]["metadata_execution_ledger"] = {
            "boundary": {
                "state": "complete",
                "reuse_count": 1,
                "reused_at": "2027-02-01T00:00:00+00:00",
                **disclosure,
            }
        }

    repo.reconcile_records(bid, decorate)
    stored = next(row for row in repo.load_records(bid) if row["record_id"] == "r1")
    entry = stored["metadata_execution_ledger"]["boundary"]
    assert entry["reuse_origin_build_id"] == "build-x"
    assert entry["reuse_identity_strength"] == sc.IDENTITY_STRENGTH_TAG_ONLY
    assert entry["reuse_published_at"] == "2027-01-01T00:00:00+00:00"


def test_cache_telemetry_never_reaches_a_publication_payload(tmp_path):
    """PUB-ID-004 regression: cache fields stay out of published Records (§4.9).

    The build carries the bounded stage_cache block in build.json; a Record's
    execution ledger carries the per-entry cache-reuse disclosure; and a stray
    record-level cache key exercises the scrub set's defense. None of them may
    appear in the publication payload — the block and its digests are
    operational telemetry, build.json only.
    """
    import json

    from app.corpus import corpus_builder as cb
    from app.derridai_ledger import read_jsonl_zst

    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    try:
        bid = _install_publishable(repo)
        # The build's cache activity: publish a layer, consult it, fold at end.
        client = manager._stage_cache_client(bid)
        client.publish("boundary", [_entry("k1", origin=bid)])
        hit = client.consult("boundary", "k1")
        assert hit.hit
        manager._close_stage_cache(bid)
        assert "stage_cache" in repo.get_build(bid)  # the block is in build.json

        def decorate(rows: list[dict]) -> None:
            rows[0]["metadata_execution_ledger"] = {
                "boundary": {"state": "complete", **sc.reuse_disclosure(hit)}
            }
            # Defense in depth: a record-level copy of the block must not publish.
            rows[0]["stage_cache"] = {"policy": "scratch", "stages": {"boundary": {"hits": 1}}}

        repo.reconcile_records(bid, decorate)
        publication = manager.publish(bid)
        published = read_jsonl_zst(repo.publication_path(publication["publication_id"]))
        assert len(published) == 2
        for row in published:
            assert "stage_cache" not in row
            serialized = json.dumps(row, ensure_ascii=False)
            assert "reuse_origin_build_id" not in serialized
            assert "reuse_identity_strength" not in serialized
            assert "reuse_published_at" not in serialized
            assert hit.key_digest not in serialized  # no cache key digest leaks
    finally:
        manager._executor.shutdown(wait=True)


def test_the_hands_free_entry_also_closes_the_stage_cache(tmp_path, monkeypatch):
    """start_autonomous is a terminal boundary too: its work wrapper closes the cache (§4.9)."""
    from app.corpus import corpus_builder as cb

    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    try:
        build = repo.create_build({"asset_id": "a"})
        bid = build["build_id"]
        # start_autonomous refuses a queued/running build; the manager is already
        # constructed, so the startup sweep cannot touch this build.
        fresh = repo.get_build(bid)
        fresh["status"] = "awaiting_review"
        repo.save_build(fresh)
        client = manager._stage_cache_client(bid)
        client.publish("boundary", [_entry("k1")])
        # The settlement machinery itself is not this test's subject; the
        # terminal boundary's cache close is.
        monkeypatch.setattr(manager, "run_autonomous", lambda *a, **k: {"left_for_review": 0})
        manager.start_autonomous(bid, {})
        manager._executor.shutdown(wait=True)
        block = repo.get_build(bid).get("stage_cache")
        assert block and block["stages"]["boundary"]["published"] == 1
        assert bid not in manager._stage_cache_clients
    finally:
        manager._executor.shutdown(wait=True)
