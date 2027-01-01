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

"""Row-integrity discipline of the Corpus Builder layer store (plan §4.2).

Why: the store's integrity promises are stronger than "verify the payload
digest". A row whose declared metadata, size, or model identity does not
describe its payload is corrupt and must never install — in particular, a
corrupt identity must not be silently downgraded to a weaker tag-only claim
that could then match and reuse. A corrupt row must be a safe miss that is
removed so a later publisher can replace it (no poisoned keys), but removal
must be race-safe: a reader that saw an old corrupt version must never
delete a newly published valid replacement. Publication is atomic per stage
pass: an invalid entry (an empty payload) rejects the whole batch before any
row is written.
How: these tests corrupt rows directly in SQLite (the only way to reach a
state the publisher contract forbids), interpose on the reader's connection
to open the delete race deterministically (no sleeps, no threads for the
race itself), and race two real publishers through a barrier for one key.
"""

from __future__ import annotations

import sqlite3
import sys
import threading
import types
from collections.abc import Iterator
from contextlib import contextmanager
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
) -> sc.PublishEntry:
    return sc.PublishEntry(
        layer_key=key,
        stage=stage,
        model_identity=identity
        or sc.ModelIdentity(strength=sc.IDENTITY_TAG, value="gemma4:e2b"),
        meta={"contract": "v1"},
        payload=payload,
        origin_build_id=origin,
    )


def _client(
    store: sc.StageCacheStore,
    *,
    build_id: str = "build-b",
    warn=None,
) -> sc.StageCacheClient:
    return sc.StageCacheClient(store, build_id=build_id, policy=sc.POLICY_REUSE, warn=warn)


def _corrupt(tmp_path: Path, key: str, assignments: dict[str, object]) -> None:
    """Apply raw UPDATEs to a stored row — states the publisher contract forbids."""
    sets = ", ".join(f"{column} = ?" for column in assignments)
    with sqlite3.connect(_store(tmp_path).database_path) as connection:
        connection.execute(
            f"UPDATE stage_layers SET {sets} WHERE layer_key = ?",  # noqa: S608 - test-fixed column names
            [*assignments.values(), key],
        )
        connection.commit()


# --- F04: empty payloads violate the publication contract -------------------------------------


def test_empty_payload_is_rejected_before_any_batch_entry_is_written(tmp_path):
    """An empty payload raises before the transaction: the batch is atomic, the key unpinned."""
    store = _store(tmp_path)
    empty = _entry("k1", payload=b"")
    with pytest.raises(ValueError, match="payload"):
        store.publish_batch([empty])
    assert store.listing() == []

    # A mixed batch: one invalid entry rejects the whole stage pass.
    with pytest.raises(ValueError, match="payload"):
        store.publish_batch(
            [_entry("k1", payload=b"valid"), empty, _entry("k2", payload=b"also-valid")]
        )
    assert store.listing() == []

    # The key is not poisoned: a valid publication still works afterwards.
    results = store.publish_batch([_entry("k1", payload=b"valid")])
    assert results[0].published is True
    assert store.read("k1").row.payload == b"valid"


def test_empty_payload_cannot_disturb_an_existing_row(tmp_path):
    """A rejected replacement leaves the retained row byte-identical (first-valid-publisher-wins)."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1", payload=b"original")])
    with pytest.raises(ValueError, match="payload"):
        store.publish_batch([_entry("k1", payload=b"")])
    row = store.read("k1").row
    assert row is not None and row.payload == b"original"


def test_client_degrades_an_empty_payload_publication_to_a_visible_skip(tmp_path):
    """Consistent with the oversized-meta discipline: a contract violation is visible, never a build failure."""
    store = _store(tmp_path)
    warnings: list[str] = []
    client = _client(store, warn=warnings.append)
    results = client.publish("boundary", [_entry("k1", payload=b"")])
    assert results == []
    summary = client.summary()["stages"]["boundary"]
    assert summary["publication_skipped"] == 1
    assert summary["published"] == 0
    assert warnings  # the skip is visible on the build's warning channel


# --- F05: full row integrity -------------------------------------------------------------------


def test_invalid_meta_json_is_a_corrupt_miss_and_the_key_is_not_poisoned(tmp_path):
    """Unparseable metadata is corrupt, not a store failure: safe miss, row removed, key replaceable."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1", payload=b"original")])
    _corrupt(tmp_path, "k1", {"meta": "{not json"})

    outcome = store.read("k1")
    assert outcome.row is None and outcome.reason == sc.MISS_REASON_CORRUPT
    assert store.listing() == []  # removed on sight: no poisoned key

    store.publish_batch([_entry("k1", payload=b"replacement")])
    row = store.read("k1").row
    assert row is not None and row.payload == b"replacement"


def test_meta_that_is_not_an_object_is_corrupt(tmp_path):
    """Metadata must be a JSON object; a valid JSON array is still not a layer's metadata."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1")])
    _corrupt(tmp_path, "k1", {"meta": "[]"})
    outcome = store.read("k1")
    assert outcome.row is None and outcome.reason == sc.MISS_REASON_CORRUPT
    assert store.listing() == []


def test_declared_size_mismatch_is_corrupt(tmp_path):
    """The declared size must describe the payload: a lying size field is corruption."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1", payload=b"abc")])
    _corrupt(tmp_path, "k1", {"size_bytes": 4})
    outcome = store.read("k1")
    assert outcome.row is None and outcome.reason == sc.MISS_REASON_CORRUPT
    assert store.listing() == []


def test_non_integer_size_field_is_corrupt(tmp_path):
    """A size field that is not an integer at all is corruption, not a parse crash."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1", payload=b"abc")])
    _corrupt(tmp_path, "k1", {"size_bytes": "not-a-number"})
    outcome = store.read("k1")
    assert outcome.row is None and outcome.reason == sc.MISS_REASON_CORRUPT
    assert store.listing() == []


def test_malformed_model_identity_is_corrupt_never_a_silent_tag_downgrade(tmp_path):
    """A row whose identity cannot be parsed must never install as a weaker tag-only claim."""
    store = _store(tmp_path)
    published = sc.ModelIdentity(strength=sc.IDENTITY_DIGEST, value="m", digest="d1")
    store.publish_batch([_entry("k1", identity=published)])
    _corrupt(tmp_path, "k1", {"model_identity": "{broken"})

    client = _client(store, build_id="build-b")
    result = client.consult("boundary", "k1")
    assert not result.hit  # a silent downgrade would have HIT as tag-only
    assert result.reason == sc.MISS_REASON_CORRUPT
    assert store.listing() == []


def test_digest_strength_identity_without_a_digest_is_corrupt(tmp_path):
    """A digest-strength claim without its digest is self-contradictory: corrupt, never tag-only."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1")])
    _corrupt(
        tmp_path,
        "k1",
        {"model_identity": '{"strength": "digest", "value": "m", "digest": null}'},
    )
    outcome = store.read("k1")
    assert outcome.row is None and outcome.reason == sc.MISS_REASON_CORRUPT
    assert store.listing() == []


def test_unknown_identity_strength_is_corrupt_never_reinterpreted(tmp_path):
    """An unknown strength is a future format inside a v1 store: a miss, never a reinterpretation (§4.12)."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1")])
    _corrupt(
        tmp_path,
        "k1",
        {"model_identity": '{"strength": "digest-v2", "value": "m", "digest": "d1"}'},
    )
    outcome = store.read("k1")
    assert outcome.row is None and outcome.reason == sc.MISS_REASON_CORRUPT
    assert store.listing() == []


def test_unknown_identity_fields_are_tolerated_for_additive_extensions(tmp_path):
    """Additive identity fields do not invalidate a row: only the declared fields are validated."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1")])
    _corrupt(
        tmp_path,
        "k1",
        {"model_identity": '{"strength": "tag", "value": "m", "digest": null, "future": 1}'},
    )
    outcome = store.read("k1")
    assert outcome.reason is None and outcome.row is not None
    assert outcome.row.model_identity == sc.ModelIdentity(strength=sc.IDENTITY_TAG, value="m")


def test_payload_digest_mismatch_remains_a_safe_miss_with_replacement(tmp_path):
    """The digest check keeps its promise under the stricter row parsing."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1", payload=b"original")])
    _corrupt(tmp_path, "k1", {"payload": b"corrupted!"})
    outcome = store.read("k1")
    assert outcome.row is None and outcome.reason == sc.MISS_REASON_CORRUPT
    assert store.listing() == []
    store.publish_batch([_entry("k1", payload=b"replacement")])
    assert store.read("k1").row.payload == b"replacement"


class _RacingConnection:
    """The reader's connection, with its first DELETE delayed past a race window.

    The production read path selects the row, detects corruption, then removes
    it. This wrapper runs `race` (the eviction plus replacement a concurrent
    retention/publisher pair could perform) in exactly that window, so the
    removal is exercised against a store whose row has already changed —
    deterministically, without threads or sleeps.
    """

    def __init__(self, inner: sqlite3.Connection, state: dict[str, bool], race) -> None:
        self._inner = inner
        self._state = state
        self._race = race

    def execute(self, sql, *args, **kwargs):
        if not self._state["fired"] and sql.lstrip().upper().startswith(
            "DELETE FROM STAGE_LAYERS"
        ):
            self._state["fired"] = True
            self._race()
        return self._inner.execute(sql, *args, **kwargs)

    def commit(self):
        return self._inner.commit()

    def __getattr__(self, name):
        return getattr(self._inner, name)


def test_corrupt_row_removal_never_deletes_a_concurrent_replacement(tmp_path, monkeypatch):
    """Compare-before-delete: a replacement published mid-repair must survive the stale reader."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1", payload=b"original", origin="build-a")])
    _corrupt(tmp_path, "k1", {"payload": b"corrupted!"})

    def race() -> None:
        # The window between the reader's snapshot and its delete: retention
        # evicts the corrupt row and a publisher installs a valid replacement.
        assert store.delete(["k1"]) == 1
        results = store.publish_batch([_entry("k1", payload=b"valid-replacement", origin="build-c")])
        assert results[0].published is True

    state = {"installed": False, "fired": False}
    real_connect = store._connect

    @contextmanager
    def racing_connect() -> Iterator[sqlite3.Connection]:
        with real_connect() as connection:
            if state["installed"]:
                yield connection  # the race's own connections are unwrapped
                return
            state["installed"] = True
            yield _RacingConnection(connection, state, race)

    monkeypatch.setattr(store, "_connect", racing_connect)
    outcome = store.read("k1")
    assert outcome.row is None and outcome.reason == sc.MISS_REASON_CORRUPT
    assert state["fired"]  # the race window actually opened

    # The stale reader's removal must not have touched the valid replacement.
    row = store.read("k1").row
    assert row is not None
    assert row.payload == b"valid-replacement"
    assert row.origin_build_id == "build-c"


def test_two_publishers_compete_for_one_layer_key(tmp_path):
    """First-valid-publisher-wins under real concurrency: one row, one winner, honest loser read-back."""
    store = _store(tmp_path)
    barrier = threading.Barrier(2)
    outcomes: dict[str, list[sc.PublishResult]] = {}
    errors: list[BaseException] = []

    def publish(build_name: str, payload: bytes) -> None:
        try:
            barrier.wait(timeout=30)
            outcomes[build_name] = store.publish_batch(
                [_entry("k1", payload=payload, origin=build_name)]
            )
        except BaseException as exc:  # noqa: BLE001 - surfaced on the test thread below
            errors.append(exc)

    threads = [
        threading.Thread(target=publish, args=("build-a", b"result-a")),
        threading.Thread(target=publish, args=("build-b", b"result-b")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads)
    assert not errors, errors

    winners = {name for name, results in outcomes.items() if results[0].published}
    losers = {name for name, results in outcomes.items() if not results[0].published}
    assert len(winners) == 1 and len(losers) == 1
    winner = winners.pop()
    loser_result = outcomes[next(iter(losers))][0]
    assert loser_result.retained_origin_build_id == winner
    assert loser_result.published_at  # the loser sees the winner's publication time
    row = store.read("k1").row
    assert row is not None
    assert row.origin_build_id == winner
    assert row.payload == (b"result-a" if winner == "build-a" else b"result-b")


def test_transient_store_failure_is_distinct_from_corruption_and_from_a_miss(tmp_path, monkeypatch):
    """The failure taxonomy stays visible: absence is a miss, corruption is a removable miss,
    an operational failure is a raised store failure that deletes nothing."""
    store = _store(tmp_path)
    store.publish_batch([_entry("k1")])
    # A genuine miss: no row.
    assert store.read("absent").reason == sc.MISS_REASON_MISSING

    # A transient operational failure: raised (the client degrades it to a
    # warned miss), and the row is preserved — a failure never deletes.
    @contextmanager
    def failing_connect() -> Iterator[sqlite3.Connection]:
        raise sqlite3.OperationalError("disk unavailable")
        yield  # pragma: no cover

    warnings: list[str] = []
    with monkeypatch.context() as mp:
        mp.setattr(store, "_connect", failing_connect)
        with pytest.raises(sc.StageCacheError):
            store.read("k1")
        # The client side of the same taxonomy: a store failure is a
        # cache_error miss with a visible warning — never corrupt_payload,
        # never silent.
        client = _client(store, warn=warnings.append)
        result = client.consult("boundary", "k1")
        assert not result.hit
        assert result.reason == sc.MISS_REASON_CACHE_ERROR
        assert warnings

    # With the connection healthy again, the row is untouched.
    assert [row.layer_key for row in store.listing()] == ["k1"]
