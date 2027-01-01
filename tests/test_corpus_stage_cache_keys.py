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

"""The layer-key contract and cross-stage isolation of the Corpus Builder cache.

Why: plan §4.1 separates computation-input identity (the layer key) from
cached-output integrity (the row), destination installation (the install
gate), and authoritative assertion identity. Without an enforced key
contract, a stage could reuse derived output after the underlying content
revision changed (a key bound only to incidental ids would still match), and
without stage scoping, one stage's validated output could be served to
another stage that consulted the same layer key.
How: these tests pin the infrastructure contract I6's production consumers
must honor — a deterministic canonical key over the enforceable identity
dimensions (stage identity, contract versions, input fingerprint, model
identity, pipeline certification, stage configuration), a guaranteed miss
when any of those dimensions changes, and a wrong-stage consultation that
fails safely as a visible miss without touching the other stage's entry,
its hit accounting, or its provenance.
"""

from __future__ import annotations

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
    warn=None,
) -> sc.StageCacheClient:
    return sc.StageCacheClient(store, build_id=build_id, policy=sc.POLICY_REUSE, warn=warn)


def _request(**overrides) -> sc.LayerKeyRequest:
    """A complete boundary-stage key request (plan §4.3 shape)."""
    base = dict(
        stage="boundary",
        contract_versions={
            "segmentation_prompt": "v3",
            "schema": "derridai_boundary_batch_v6",
        },
        inputs={
            "left_block": "b" * 64,
            "right_block": "c" * 64,
            "language": "en",
        },
        model_identity=sc.ModelIdentity(strength=sc.IDENTITY_TAG, value="gemma4:e2b"),
    )
    base.update(overrides)
    return sc.LayerKeyRequest(**base)


# --- F02: the content-addressed key contract ------------------------------------------------


def test_layer_key_is_deterministic_and_canonical():
    """Identical identity dimensions derive the same key; serialization order cannot move it."""
    key = sc.build_layer_key(_request())
    assert key == sc.build_layer_key(_request())
    # Canonical JSON: mapping insertion order is not part of the identity.
    reordered = _request(
        inputs={"right_block": "c" * 64, "language": "en", "left_block": "b" * 64},
        contract_versions={
            "schema": "derridai_boundary_batch_v6",
            "segmentation_prompt": "v3",
        },
    )
    assert sc.build_layer_key(reordered) == key
    # Absent optional dimensions are equivalent to explicit None.
    assert sc.build_layer_key(_request(pipeline=None, configuration=None)) == key


def test_layer_key_moves_with_every_identity_dimension():
    """Every enforceable dimension that changes must derive a different key."""
    base = sc.build_layer_key(_request())
    # Stage identity.
    assert sc.build_layer_key(_request(stage="metadata")) != base
    # A contract-version bump is a miss, never a reinterpretation (CORE-ID-015).
    assert (
        sc.build_layer_key(
            _request(
                contract_versions={
                    "segmentation_prompt": "v4",
                    "schema": "derridai_boundary_batch_v6",
                }
            )
        )
        != base
    )
    # The input fingerprint: a content change in the stage's scope.
    assert (
        sc.build_layer_key(
            _request(inputs={"left_block": "d" * 64, "right_block": "c" * 64, "language": "en"})
        )
        != base
    )
    # Model identity.
    assert (
        sc.build_layer_key(
            _request(model_identity=sc.ModelIdentity(strength=sc.IDENTITY_TAG, value="gemma4:e1b"))
        )
        != base
    )
    # Pipeline certification, scoped to the stage's feature.
    assert sc.build_layer_key(_request(pipeline={"pipeline_id": "p1", "version": "2"})) != base
    # Registered stage configuration.
    assert sc.build_layer_key(_request(configuration={"segmentation_num_predict": 512})) != base


def test_key_validation_rejects_incomplete_identity():
    """The builder enforces the dimensions every stage must contribute."""
    with pytest.raises(ValueError):
        sc.build_layer_key(_request(stage=""))
    with pytest.raises(ValueError):
        sc.build_layer_key(_request(contract_versions={}))
    with pytest.raises(ValueError):
        sc.build_layer_key(_request(inputs={}))
    with pytest.raises(ValueError):
        sc.build_layer_key(_request(contract_versions={"segmentation_prompt": ""}))
    # A model identity bound into the key must be well-formed (§4.4 rule 1).
    with pytest.raises(ValueError):
        sc.build_layer_key(
            _request(model_identity=sc.ModelIdentity(strength=sc.IDENTITY_DIGEST, value="m"))
        )
    with pytest.raises(ValueError):
        sc.build_layer_key(_request(model_identity=sc.ModelIdentity(strength=sc.IDENTITY_TAG, value="")))
    with pytest.raises(ValueError):
        sc.build_layer_key(_request(model_identity=sc.ModelIdentity(strength="digest-v2", value="m")))


def test_content_revision_change_is_a_guaranteed_miss_and_preserves_the_old_layer(tmp_path):
    """F02's core question: derived output must not be reused once the content revision changes.

    A stage keyed on content digests derives a different key for a changed
    revision, so the new scope misses and recomputes; the old layer simply
    does not match and stays intact (§4.8: old layers do not match, they are
    not deleted).
    """
    store = _store(tmp_path)
    key_rev1 = sc.build_layer_key(_request())
    store.publish_batch([_entry(key_rev1, stage="boundary")])
    # Same stage, same contract versions, a changed content revision.
    key_rev2 = sc.build_layer_key(
        _request(inputs={"left_block": "e" * 64, "right_block": "c" * 64, "language": "en"})
    )
    assert key_rev1 != key_rev2

    client = _client(store)
    assert client.consult("boundary", key_rev1).hit  # the same revision still hits
    assert not client.consult("boundary", key_rev2).hit  # the new revision misses
    assert client.summary()["stages"]["boundary"]["hits"] == 1
    # The old layer survives; reuse was keyed away, not destroyed.
    row = store.read(key_rev1).row
    assert row is not None and row.stage == "boundary"


# --- F03: cross-stage consultation fails safely ----------------------------------------------


def test_cross_stage_consultation_is_a_safe_miss_never_a_hit(tmp_path):
    """An entry published under stage A must not be returned under stage B (store and client)."""
    store = _store(tmp_path)
    store.publish_batch(
        [_entry("shared-key", stage="boundary", payload=b'{"decision": "keep"}', origin="build-a")]
    )
    warnings: list[str] = []
    client = _client(store, build_id="build-b", warn=warnings.append)

    result = client.consult("metadata", "shared-key")
    assert not result.hit
    assert result.reason == sc.MISS_REASON_STAGE_MISMATCH
    # No false provenance: a rejected consultation carries nothing from the layer.
    assert result.payload is None
    assert result.origin_build_id is None
    assert result.published_at is None
    assert result.model_identity is None
    assert result.meta == {}

    stage_summary = client.summary()["stages"]["metadata"]
    assert stage_summary["hits"] == 0  # never a false hit
    assert stage_summary["misses"] == 1
    assert stage_summary["invalidation_reasons"][sc.MISS_REASON_STAGE_MISMATCH] == 1
    assert stage_summary["origins"] == []  # no false origin accounting
    assert stage_summary["identity_strengths"] == {}
    assert warnings  # a contract violation is visible, never silent


def test_cross_stage_consultation_preserves_the_other_stage_entry(tmp_path):
    """The rejected consultation never deletes or alters the valid stage-A entry."""
    store = _store(tmp_path)
    store.publish_batch(
        [_entry("shared-key", stage="boundary", payload=b'{"decision": "keep"}', origin="build-a")]
    )
    client = _client(store, build_id="build-b")

    assert not client.consult("metadata", "shared-key").hit
    # The stage-A entry is intact after the rejected consultation.
    row = store.read("shared-key").row
    assert row is not None
    assert row.stage == "boundary"
    assert row.payload == b'{"decision": "keep"}'
    assert row.origin_build_id == "build-a"
    # It still hits under its own stage, with its real provenance.
    hit = client.consult("boundary", "shared-key")
    assert hit.hit and hit.origin_build_id == "build-a"
    # Only the genuine hit reached the access ledger; the rejection touched nothing.
    assert store.flush_access("build-b") == 1


def test_cross_stage_consultation_is_bounded_under_repetition(tmp_path):
    """Repeated wrong-stage consultations warn through the bounded channel, not per consultation."""
    store = _store(tmp_path)
    store.publish_batch([_entry("shared-key", stage="boundary")])
    warnings: list[str] = []
    client = _client(store, warn=warnings.append)

    for _ in range(150):
        assert not client.consult("metadata", "shared-key").hit

    assert 1 <= len(warnings) <= 3  # first failure + one re-emission at the interval
    assert any("boundary" in message and "metadata" in message for message in warnings)


def test_a_layer_published_without_a_stage_column_cannot_be_hit_cross_stage(tmp_path):
    """Defense in depth: even a row whose stage was damaged externally is only installable
    by the stage that owns it, and the mismatch is visible."""
    store = _store(tmp_path)
    store.publish_batch([_entry("shared-key", stage="boundary")])
    with sqlite3.connect(store.database_path) as connection:
        connection.execute("UPDATE stage_layers SET stage = '' WHERE layer_key = 'shared-key'")
        connection.commit()
    client = _client(store, build_id="build-b")
    # The row is damaged: consulting under either stage is a miss, never a hit.
    assert not client.consult("boundary", "shared-key").hit
    assert not client.consult("metadata", "shared-key").hit
