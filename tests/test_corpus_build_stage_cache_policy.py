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

"""Stage-cache policy resolution on the build-manager side (F01, plan §5, §4.11).

Why: ``PdfCorpusBuildManager._stage_cache_client()`` read the policy from the
TOP-LEVEL ``build["stage_cache_policy"]``, but production creation
(``ManifestWorkflowMixin.create`` — the API router and the headless runner
both go through it) persists the validated request, policy included, under
``build["request"]``. Nothing in production ever wrote the top-level key, so
a scratch build created through the real path silently received the reuse
default and consulted the shared store. These tests drive the production
creation path and pin the documented precedence:

- canonical persisted location first: ``build["request"]["stage_cache_policy"]``
  (where ``create()`` persists the public request);
- legacy top-level ``build["stage_cache_policy"]`` as a backward-compatible
  fallback for externally produced or legacy artifacts (no production writer
  ever used it);
- a missing policy defaults to ``reuse`` silently (decision 1);
- a persisted-but-invalid policy is corruption: it degrades to ``reuse`` with
  a visible build warning instead of failing the build (§4.8 — cache
  machinery failures never fail the build; ``StageCacheClient`` would
  otherwise raise on an unknown policy).

Scratch semantics stay the client's: a scratch build bypasses store READS for
its lifetime (counted separately from misses) while still publishing its
validated results (decision 2). The terminal boundary folds the effective
policy into the build's ``stage_cache`` summary block.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

sys.modules.setdefault("chromadb", types.SimpleNamespace())
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app.corpus import corpus_builder as cb  # noqa: E402
from app.corpus import stage_cache as sc  # noqa: E402
from app.models import PdfCorpusBuildCreate  # noqa: E402


@pytest.fixture()
def manager(tmp_path, monkeypatch):
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    mgr = cb.PdfCorpusBuildManager(repo, max_workers=1)
    # No background build execution: these tests drive the write paths directly.
    monkeypatch.setattr(mgr._executor, "submit", lambda *a, **k: None)
    yield mgr
    mgr._telemetry_buffers.clear()
    mgr._telemetry_timer_stop.set()


def _asset_id(manager) -> str:
    asset = manager.repo.save_asset(b"One paragraph of text.\n\nAnother paragraph.", filename="essay.txt")
    return str(asset["asset_id"])


def _create(manager, **overrides) -> str:
    """Create a build the way production does: the router's model_dump payload shape."""
    payload = {
        **PdfCorpusBuildCreate(asset_id=_asset_id(manager)).model_dump(exclude_none=True),
        **overrides,
    }
    return str(manager.create(payload)["build_id"])


def _rewrite_build(manager, build_id: str, mutate) -> dict:
    """Simulate an on-disk build.json mutation (legacy artifacts, corruption)."""
    stored = manager.repo.get_build(build_id)
    mutate(stored)
    manager.repo.save_build(stored)
    return stored


def _entry(key: str, stage: str = "boundary", payload: bytes = b'{"value": 1}'):
    return sc.PublishEntry(
        layer_key=key,
        stage=stage,
        model_identity=sc.ModelIdentity(strength=sc.IDENTITY_TAG, value="gemma4:e2b"),
        meta={"contract": "v1"},
        payload=payload,
    )


def test_production_creation_persists_the_policy_under_request_and_the_client_honors_it(manager) -> None:
    """The full production path: create() persists under request; the client reads the effective policy."""
    build_id = _create(manager, stage_cache_policy="scratch")
    # The persisted contract: the policy lives under the public request...
    stored = manager.repo.get_build(build_id)
    assert stored["request"]["stage_cache_policy"] == "scratch"
    # ...and the manager-side client must see it (F01: the top-level read
    # missed the canonical location, so scratch silently became reuse).
    assert manager._stage_cache_client(build_id).policy == sc.POLICY_SCRATCH


def test_headless_payload_shape_reaches_the_client_too(manager) -> None:
    """The headless runner validates through the same create model; its dump must behave identically."""
    request = PdfCorpusBuildCreate(asset_id=_asset_id(manager), stage_cache_policy="scratch").model_dump(
        mode="json", exclude_none=True
    )
    build_id = str(manager.create(request)["build_id"])
    assert manager._stage_cache_client(build_id).policy == sc.POLICY_SCRATCH


def test_legacy_top_level_policy_is_honored_as_fallback(manager) -> None:
    """A legacy/external artifact that stored the policy at the top level still works."""
    build_id = _create(manager)

    def demote(stored: dict) -> None:
        # Move the policy out of the canonical request location to the legacy
        # top-level key, the shape older/external artifacts may carry.
        stored.get("request", {}).pop("stage_cache_policy", None)
        stored["stage_cache_policy"] = "scratch"

    _rewrite_build(manager, build_id, demote)
    assert manager._stage_cache_client(build_id).policy == sc.POLICY_SCRATCH


def test_canonical_request_location_wins_over_legacy_top_level(manager) -> None:
    """Precedence is deterministic: the canonical request location, then the legacy key."""
    build_id = _create(manager, stage_cache_policy="scratch")

    def add_conflicting_legacy(stored: dict) -> None:
        stored["stage_cache_policy"] = "reuse"

    _rewrite_build(manager, build_id, add_conflicting_legacy)
    assert manager._stage_cache_client(build_id).policy == sc.POLICY_SCRATCH

    other_id = _create(manager)

    def conflict_both_ways(stored: dict) -> None:
        stored["request"]["stage_cache_policy"] = "reuse"
        stored["stage_cache_policy"] = "scratch"

    _rewrite_build(manager, other_id, conflict_both_ways)
    assert manager._stage_cache_client(other_id).policy == sc.POLICY_REUSE


def test_missing_policy_defaults_to_reuse_silently(manager) -> None:
    """No persisted policy anywhere: the product default, with no warning noise."""
    build_id = _create(manager)

    def strip_policy(stored: dict) -> None:
        stored.get("request", {}).pop("stage_cache_policy", None)

    _rewrite_build(manager, build_id, strip_policy)
    client = manager._stage_cache_client(build_id)
    assert client.policy == sc.POLICY_REUSE
    assert manager.repo.get_build(build_id).get("warnings") in (None, [])


def test_invalid_policy_degrades_to_default_with_a_visible_warning(manager) -> None:
    """A corrupted persisted policy must not fail the build (§4.8): visible warning, safe default."""
    build_id = _create(manager)

    def corrupt(stored: dict) -> None:
        stored["request"]["stage_cache_policy"] = "whatever"

    _rewrite_build(manager, build_id, corrupt)
    client = manager._stage_cache_client(build_id)
    assert client.policy == sc.POLICY_REUSE
    warnings = manager.repo.get_build(build_id).get("warnings") or []
    assert any("stage cache" in str(w).lower() and "policy" in str(w).lower() for w in warnings)


def test_invalid_legacy_value_does_not_warn_when_canonical_is_valid(manager) -> None:
    """The canonical location decides; legacy junk next to a valid policy is not corruption of the effective choice."""
    build_id = _create(manager, stage_cache_policy="scratch")

    def legacy_junk(stored: dict) -> None:
        stored["stage_cache_policy"] = "nonsense"

    _rewrite_build(manager, build_id, legacy_junk)
    assert manager._stage_cache_client(build_id).policy == sc.POLICY_SCRATCH
    assert manager.repo.get_build(build_id).get("warnings") in (None, [])


def test_scratch_consult_performs_zero_store_reads(manager, monkeypatch) -> None:
    """Scratch is a read bypass (decision 2): no store consultation at all, counted as bypass not miss."""
    store = sc.get_stage_store(manager.repo.root)
    store.publish_batch([_entry("k1")])
    build_id = _create(manager, stage_cache_policy="scratch")

    reads: list[str] = []
    real_read = store.read

    def spy_read(layer_key: str):
        reads.append(layer_key)
        return real_read(layer_key)

    monkeypatch.setattr(store, "read", spy_read)
    client = manager._stage_cache_client(build_id)
    result = client.consult("boundary", "k1")
    assert reads == []  # zero cache store reads under scratch
    assert not result.hit
    assert result.reason == sc.BYPASS_REASON_SCRATCH
    assert client.summary()["policy"] == sc.POLICY_SCRATCH
    assert client.summary()["stages"]["boundary"]["bypassed"] == 1
    assert client.summary()["stages"]["boundary"]["misses"] == 0


def test_reuse_consult_reads_the_store_the_scratch_build_skipped(manager, monkeypatch) -> None:
    """Contrast control: the same key under reuse IS consulted, so the zero-read spy above is meaningful."""
    store = sc.get_stage_store(manager.repo.root)
    store.publish_batch([_entry("k1")])
    reuse_id = _create(manager)
    scratch_id = _create(manager, stage_cache_policy="scratch")

    reads: list[str] = []
    real_read = store.read

    def spy_read(layer_key: str):
        reads.append(layer_key)
        return real_read(layer_key)

    monkeypatch.setattr(store, "read", spy_read)
    reuse = manager._stage_cache_client(reuse_id).consult("boundary", "k1")
    assert reads == ["k1"]
    assert reuse.hit
    scratch = manager._stage_cache_client(scratch_id).consult("boundary", "k1")
    assert reads == ["k1"]  # the scratch consult added no read
    assert not scratch.hit


def test_scratch_build_still_publishes_its_validated_results(manager) -> None:
    """Scratch means 'recompute my results now', not 'replace the store' (decision 2, §4.11)."""
    build_id = _create(manager, stage_cache_policy="scratch")
    client = manager._stage_cache_client(build_id)
    results = client.publish("boundary", [_entry("k1")])
    assert len(results) == 1 and results[0].published
    store = sc.get_stage_store(manager.repo.root)
    outcome = store.read("k1")
    assert outcome.row is not None
    summary = client.summary()
    assert summary["policy"] == sc.POLICY_SCRATCH
    assert summary["stages"]["boundary"]["published"] == 1


def test_terminal_boundary_folds_the_effective_policy_into_the_summary(manager) -> None:
    """The build's reported stage_cache block reflects the policy the client actually ran with."""
    build_id = _create(manager, stage_cache_policy="scratch")
    client = manager._stage_cache_client(build_id)
    client.consult("boundary", "k1")
    stored = manager.repo.get_build(build_id)
    stored["status"] = "awaiting_review"
    manager.repo.save_build(stored)
    manager._close_stage_cache(build_id)
    folded = manager.repo.get_build(build_id).get("stage_cache") or {}
    assert folded.get("policy") == sc.POLICY_SCRATCH
    assert manager._stage_cache_clients.get(build_id) is None