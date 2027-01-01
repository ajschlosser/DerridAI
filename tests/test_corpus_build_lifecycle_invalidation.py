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

"""Stage-cache client lifecycle and the write-state generation boundary (F07, F19).

Why: an administrative restore or destructive reset replaces the corpus tree
on disk under the live process, and build IDs can coincide between the dying
tree and the replacement. Two families of defect follow:

- F07: the per-build stage-cache clients outlive the builds they describe.
  A client keeps the policy, counters, summary, and access ledger of the old
  tree, so a same-ID restored build could inherit stale state, and the
  terminal close (_close_stage_cache) could raise while unwinding a terminal
  write — turning an optional cache-telemetry failure into a failed or
  corrupted build. The terminal close must never raise; its diagnostics stay
  visible.
- F19: clearing the telemetry buffers in the invalidation hooks is not enough
  for an IN-FLIGHT flush: a flush that read the old tree before the
  replacement and commits after it lands pre-replacement values on the
  restored build. The write-state generation boundary closes the window:
  buffers are stamped with the generation at creation, the flush re-validates
  the generation under the manager+repository locks before committing, and
  the administrative seal (called BEFORE the tree replacement) bumps the
  generation while blocking on the manager lock, so an in-flight flush
  finishes against the still-present old tree first.

How: temporary isolated repositories only; deterministic interleavings with
Events and bounded waits; no real user data, no arbitrary sleeps.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
import types
from pathlib import Path

import pytest

sys.modules.setdefault("chromadb", types.SimpleNamespace())
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app.corpus import corpus_build_manager as mgr_mod  # noqa: E402
from app.corpus import corpus_builder as cb  # noqa: E402
from app.corpus import stage_cache as sc  # noqa: E402


@pytest.fixture()
def manager(tmp_path, monkeypatch):
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    mgr = cb.PdfCorpusBuildManager(repo, max_workers=1)
    # No background build execution: these tests drive the write paths directly.
    monkeypatch.setattr(mgr._executor, "submit", lambda *a, **k: None)
    yield mgr
    # Never leave a flush timer, a pending buffer, or a warning marker behind.
    mgr._telemetry_buffers.clear()
    markers = getattr(mgr, "_telemetry_flush_warning_builds", None)
    if markers is not None:
        markers.clear()
    mgr._telemetry_timer_stop.set()


def _running_build(manager, stage: str = "enriching") -> str:
    asset = manager.repo.save_asset(b"One paragraph of text.\n\nAnother paragraph.", filename="essay.txt")
    build = manager.create({"asset_id": asset["asset_id"], "provider": "ollama", "model": "m"})
    build_id = build["build_id"]
    stored = manager.repo.get_build(build_id)
    stored["status"] = "running"
    stored["stage"] = stage
    manager.repo.save_build(stored)
    return build_id


# --- F07: client lifecycle invalidation ---------------------------------------------------------


def test_invalidation_drops_clients_and_buffers(manager) -> None:
    """A bulk replacement drops stage-cache clients: no stale policy, counters, or ledger (F07)."""
    build_id = _running_build(manager)
    client = manager._stage_cache_client(build_id)
    client.consult("boundary", "k1")  # accumulates old-tree counters
    manager._increment_metric(build_id, "calls", 1)
    manager.invalidate_corpus_write_state()
    assert manager._stage_cache_clients == {}
    assert manager._telemetry_buffers == {}
    # A later touch creates a FRESH client, not the stale one.
    fresh = manager._stage_cache_client(build_id)
    assert fresh is not client
    assert fresh.summary()["stages"] == {}


def test_reset_drops_clients_buffers_and_bumps_the_generation(manager) -> None:
    """The destructive-reset hook drops the same derived state and seals the generation (F07, F19)."""
    build_id = _running_build(manager)
    manager._stage_cache_client(build_id)
    manager._increment_metric(build_id, "calls", 1)
    generation = manager._write_state_generation
    manager.reset_in_memory_state()
    assert manager._stage_cache_clients == {}
    assert manager._telemetry_buffers == {}
    assert manager._write_state_generation == generation + 1


def test_seal_drops_derived_state_before_a_replacement(manager) -> None:
    """The pre-replacement seal drops buffers, clients, and store ledgers (F07, F19)."""
    build_id = _running_build(manager)
    client = manager._stage_cache_client(build_id)
    client.record_access("k1")
    manager._increment_metric(build_id, "calls", 1)
    store = sc.get_stage_store(manager.repo.root)
    store.record_access(build_id, "k1")  # the store-side ledger entry
    generation = manager._write_state_generation
    manager.seal_corpus_write_state()
    assert manager._telemetry_buffers == {}
    assert manager._stage_cache_clients == {}
    assert manager._write_state_generation == generation + 1
    # The store-side access ledger for the dying tree is dropped, not flushed
    # against a tree that is about to be replaced.
    assert store.flush_access(build_id) == 0


def test_close_stage_cache_never_raises_when_the_build_is_gone(manager) -> None:
    """Terminal close runs in unwind contexts: a deleted build must not raise or recreate (F07)."""
    build_id = _running_build(manager)
    manager._stage_cache_client(build_id)
    manager.repo.delete_build_files(build_id)
    # Must not raise (the terminal write already stands), and must not
    # recreate the deleted build.
    manager._close_stage_cache(build_id)
    assert manager._stage_cache_clients.get(build_id) is None
    assert manager.repo.build_path(build_id).exists() is False


def test_close_stage_cache_survives_a_failing_summary_write(manager, monkeypatch, caplog) -> None:
    """A failing optional summary fold stays a visible diagnostic, never a build failure (F07)."""
    build_id = _running_build(manager)
    manager._stage_cache_client(build_id)
    caplog.set_level(logging.WARNING, logger=mgr_mod.__name__)

    def broken_save(build):
        raise OSError("injected durable-write failure")

    monkeypatch.setattr(manager.repo, "save_build", broken_save)
    manager._close_stage_cache(build_id)  # must not raise
    assert manager._stage_cache_clients.get(build_id) is None
    assert any(build_id in record.getMessage() for record in caplog.records)


def test_drop_stage_cache_client_flushes_the_ledger_without_writing_the_build(manager) -> None:
    """The discard path drops the client: LRU timestamps flush, the deleted build is never written (F07)."""
    build_id = _running_build(manager)
    client = manager._stage_cache_client(build_id)
    client.record_access("k1")
    store = sc.get_stage_store(manager.repo.root)
    writes: list[dict] = []
    original_save = manager.repo.save_build

    def counted_save(build):
        writes.append(dict(build))
        return original_save(build)

    manager.repo.save_build = counted_save
    try:
        manager._drop_stage_cache_client(build_id)
    finally:
        manager.repo.save_build = original_save
    assert manager._stage_cache_clients.get(build_id) is None
    assert writes == []  # no summary fold against a discarded build
    # The access ledger entry was consumed (flushed or dropped), not retained.
    assert store.flush_access(build_id) == 0


# --- F19: in-flight telemetry vs restore/NUKE ---------------------------------------------------


def test_flush_discards_a_stale_generation_entry_without_writing(manager) -> None:
    """A buffer stamped against a replaced tree is dropped, never written (F19)."""
    build_id = _running_build(manager)
    manager.invalidate_corpus_write_state()  # generation bumps; buffers clear
    # Re-create the buffer entry as a pre-seal buffer would look: old generation.
    manager._telemetry_buffers[build_id] = {
        "fields": {"progress": 0.9},
        "metrics": {"calls": 7},
        "since": time.monotonic(),
        "generation": 0,
    }
    writes: list[dict] = []
    original_save = manager.repo.save_build

    def counted_save(build):
        writes.append(dict(build))
        return original_save(build)

    manager.repo.save_build = counted_save
    try:
        assert manager._flush_telemetry_buffer(build_id) is False
    finally:
        manager.repo.save_build = original_save
    assert writes == []  # no stale telemetry landed on the current tree
    assert manager._telemetry_buffers.get(build_id) is None
    stored = manager.repo.get_build(build_id)
    assert stored.get("progress") != 0.9
    assert stored.get("llm_metrics") is None


def test_restore_with_same_build_id_interleaving(manager, monkeypatch) -> None:
    """An in-flight flush cannot land old-tree telemetry on a restored same-ID build (F19).

    Deterministic interleaving: the flush stalls inside its durable write
    while holding the manager and repository locks; the administrative seal
    must wait for it (it blocks on the manager lock); only then may the tree
    be replaced with a restored build carrying the SAME ID. The restored
    build must emerge untouched, and the flush must not raise.
    """
    stalled = threading.Event()
    proceed = threading.Event()
    sealed = threading.Event()
    build_id = _running_build(manager)
    manager._stage_cache_client(build_id)  # an old-tree client must not survive the seal
    manager._update(build_id, progress=0.7)
    manager._increment_metric(build_id, "calls", 3)

    original_save = manager.repo.save_build

    def stalled_save(build):
        if build["build_id"] == build_id:
            stalled.set()
            assert proceed.wait(timeout=30)
        return original_save(build)

    monkeypatch.setattr(manager.repo, "save_build", stalled_save)
    errors: list[BaseException] = []

    def flusher() -> None:
        try:
            manager._flush_telemetry_buffer(build_id)
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    def sealer() -> None:
        try:
            manager.seal_corpus_write_state()
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)
        finally:
            sealed.set()

    flush_thread = threading.Thread(target=flusher)
    flush_thread.start()
    assert stalled.wait(timeout=30)
    seal_thread = threading.Thread(target=sealer)
    seal_thread.start()
    # The seal cannot complete while the flush holds the manager lock: the
    # replacement may only proceed after the in-flight flush has finished.
    assert not sealed.wait(timeout=0.5)
    proceed.set()
    flush_thread.join(timeout=30)
    seal_thread.join(timeout=30)
    assert not errors
    assert not flush_thread.is_alive() and not seal_thread.is_alive()

    # The tree is replaced: a restored build with the SAME ID.
    restored = manager.repo.get_build(build_id)
    restored.update({"status": "running", "stage": "enriching", "progress": 0.0, "restored_marker": True})
    restored.pop("llm_metrics", None)
    original_save(restored)
    # The post-replacement invalidation hook still runs, as the admin flow does.
    manager.invalidate_corpus_write_state()

    after = manager.repo.get_build(build_id)
    assert after.get("restored_marker") is True
    assert after.get("progress") == 0.0
    # Pre-replacement telemetry never landed on the restored build.
    assert after.get("llm_metrics") is None
    # The old-tree client and buffers are gone; a fresh touch starts clean.
    assert manager._stage_cache_clients == {}
    fresh = manager._stage_cache_client(build_id)
    assert fresh.summary()["stages"] == {}


def test_flush_after_seal_and_before_invalidation_discards(manager) -> None:
    """A flush starting between the seal and the replacement discards, never writes (F19).

    This pins the ordering guarantee without a thread race: after the seal,
    a buffer entry stamped with the old generation (e.g. one created by a
    worker that had already read the old state) is refused by the flush's
    generation check under the repository locks.
    """
    build_id = _running_build(manager)
    manager._increment_metric(build_id, "calls", 2)
    manager.seal_corpus_write_state()
    # A worker buffered against the old generation before the seal completed
    # its clear: reconstruct that exact state and refuse the flush.
    manager._telemetry_buffers[build_id] = {
        "fields": {},
        "metrics": {"calls": 2},
        "since": time.monotonic(),
        "generation": manager._write_state_generation - 1,
    }
    writes: list[dict] = []
    original_save = manager.repo.save_build

    def counted_save(build):
        writes.append(dict(build))
        return original_save(build)

    manager.repo.save_build = counted_save
    try:
        assert manager._flush_telemetry_buffer(build_id) is False
    finally:
        manager.repo.save_build = original_save
    assert writes == []
    assert manager.repo.get_build(build_id).get("llm_metrics") is None