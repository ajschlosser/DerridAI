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

"""Build.json telemetry coalescing: bufferable fields wait, synchronous fields never do.

Why: plan increment I3 stage 2 (plan §7 W1). build.json was rewritten wholesale on
nearly every build-path event — progress ticks and LLM metric increments are
disposable telemetry, yet each one cost a full locked read-modify-write. The
manager now buffers the bufferable class per build and lands it at a flush:
any synchronous-class write folds the buffer into itself, cancel/pause
acknowledgments and rerun terminal exits fold into their writes, and a periodic
manager-owned timer flushes at ~2 s while only bufferable updates accumulate.

How: the tests drive the real manager methods on a real repository. They pin the
routing decision (bufferable-only calls defer; unknown/synchronous keys and real
stage/status transitions write through), the fold points, the guards (terminal
states win; the cancelling guard survives a flush; progress stays clamped), the
buffer lifetime (terminal, discard, invalidation hooks), the additive merge of
concurrent metric increments, the timer lifecycle, the bounded crash loss, and
the deterministic write-count bound: per phase, exactly the synchronous-class
events plus the elapsed-time flushes.
"""

from __future__ import annotations

import sys
import threading
import time
import types
from pathlib import Path

import pytest

sys.modules.setdefault("chromadb", types.SimpleNamespace())
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app.corpus import corpus_builder as cb  # noqa: E402


@pytest.fixture()
def manager(tmp_path, monkeypatch):
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    mgr = cb.PdfCorpusBuildManager(repo, max_workers=1)
    # No background build execution: these tests drive the write paths directly.
    monkeypatch.setattr(mgr._executor, "submit", lambda *a, **k: None)
    yield mgr
    # Never leave a flush timer or a pending buffer behind the test.
    mgr._telemetry_buffers.clear()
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


@pytest.fixture()
def running_build(manager, monkeypatch):
    """A running build plus a counter for every durable build.json write after setup.

    The counter attaches after the fixture's own setup writes, so a test's
    write-count assertions measure only what the test body does.
    """
    build_id = _running_build(manager)
    writes: list[dict] = []
    original = manager.repo.save_build

    def counted(build):
        writes.append(dict(build))
        return original(build)

    monkeypatch.setattr(manager.repo, "save_build", counted)
    return build_id, writes


def test_pure_bufferable_update_defers_the_write_and_returns_a_view(manager, running_build) -> None:
    build_id, writes = running_build
    view = manager._update(build_id, progress=0.5, metadata_enriched_count=3)
    # The write is deferred: nothing durable yet, and the returned view already
    # shows the buffered state (the _update contract callers rely on).
    assert writes == []
    assert view["progress"] == 0.5
    assert view["metadata_enriched_count"] == 3
    assert manager.repo.get_build(build_id).get("progress") != 0.5
    # The flush lands it in one write.
    assert manager._flush_telemetry_buffer(build_id) is True
    assert len(writes) == 1
    stored = manager.repo.get_build(build_id)
    assert stored["progress"] == 0.5
    assert stored["metadata_enriched_count"] == 3


def test_unknown_and_synchronous_keys_route_through_the_write(manager, running_build) -> None:
    build_id, writes = running_build
    manager._update(build_id, progress=0.5)
    # An unknown key is the conservative default: synchronous. The buffered
    # progress folds into the same write.
    manager._update(build_id, metadata_completed=7)
    assert len(writes) == 1
    assert writes[0]["metadata_completed"] == 7
    assert writes[0]["progress"] == 0.5
    assert manager._telemetry_buffers.get(build_id) is None
    # An empty-changes update keeps its historical write behavior.
    manager._update(build_id)
    assert len(writes) == 2


def test_real_stage_transition_writes_through_and_folds_the_buffer(manager, running_build) -> None:
    build_id, writes = running_build
    manager._update(build_id, progress=0.5)
    assert writes == []
    # A real transition (stage differs from disk) is synchronous-class and
    # folds the buffered progress into its own single write.
    manager._update(build_id, stage="finalizing_review")
    assert len(writes) == 1
    assert writes[0]["stage"] == "finalizing_review"
    assert writes[0]["progress"] == 0.5
    assert manager._flush_telemetry_buffer(build_id) is False


def test_noop_stage_key_is_dropped_and_cannot_resurrect_a_transition(manager, running_build) -> None:
    build_id, writes = running_build
    # stage == disk is a no-op, not a transition: the call buffers its progress
    # and the no-op key is dropped rather than buffered.
    manager._update(build_id, stage="enriching", progress=0.5)
    assert writes == []
    # A direct repository writer (one that does not route through _update and
    # so never folds the buffer) moves the stage on.
    stored = manager.repo.get_build(build_id)
    stored["stage"] = "finalizing_review"
    manager.repo.save_build(stored)
    # The flush must land the buffered progress WITHOUT resurrecting the
    # dropped no-op stage over the writer's newer value.
    assert manager._flush_telemetry_buffer(build_id) is True
    stored = manager.repo.get_build(build_id)
    assert stored["stage"] == "finalizing_review"
    assert stored["progress"] == 0.5


def test_metric_increments_accumulate_additively_without_writing(manager, running_build) -> None:
    build_id, writes = running_build
    # Seed a durable counter so the merge's other half is pinned too: buffered
    # deltas must ADD to the on-disk value, not replace it.
    stored = manager.repo.get_build(build_id)
    stored["llm_metrics"] = {"calls": 5}
    manager.repo.save_build(stored)
    writes.clear()  # the seed write is fixture setup, not what the test measures
    threads = [
        threading.Thread(target=lambda: [manager._increment_metric(build_id, "calls") for _ in range(25)])
        for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    # No per-increment writes: the deltas wait in the buffer.
    assert writes == []
    assert manager._flush_telemetry_buffer(build_id) is True
    stored = manager.repo.get_build(build_id)
    # Additive on both halves: 100 concurrent increments merge into the seeded 5.
    assert stored["llm_metrics"]["calls"] == 105


def test_warning_write_folds_buffered_telemetry(manager, running_build) -> None:
    build_id, writes = running_build
    manager._update(build_id, progress=0.5)
    manager._increment_metric(build_id, "provider_capacity_waits", 2)
    manager._append_warning(build_id, "storage was busy")
    # A warning is synchronous-class: one write carries the warning AND the
    # buffered telemetry folded into it.
    assert len(writes) == 1
    assert writes[0]["warnings"] == ["storage was busy"]
    assert writes[0]["progress"] == 0.5
    assert writes[0]["llm_metrics"]["provider_capacity_waits"] == 2


def test_terminal_write_folds_then_post_terminal_drops_are_dropped(manager, running_build) -> None:
    build_id, writes = running_build
    manager._update(build_id, progress=0.5)
    manager._increment_metric(build_id, "calls", 3)
    # The terminal unwind is a synchronous-class write: pre-terminal telemetry
    # lands with it.
    manager._update(
        build_id, status="cancelled", stage="cancelled", finished_at="2026-12-31T00:00:00+00:00",
        error="cancelled", resumable=True,
    )
    assert len(writes) == 1
    assert writes[0]["status"] == "cancelled"
    assert writes[0]["progress"] == 0.5
    assert writes[0]["llm_metrics"]["calls"] == 3
    # Post-terminal increments buffer but never land: terminal states win.
    manager._increment_metric(build_id, "calls", 5)
    assert manager._flush_telemetry_buffer(build_id) is False
    assert manager._telemetry_buffers.get(build_id) is None
    assert len(writes) == 1
    assert manager.repo.get_build(build_id)["llm_metrics"]["calls"] == 3


def test_flush_keeps_the_cancelling_stage(manager, running_build) -> None:
    build_id, writes = running_build
    manager.cancel(build_id)
    assert writes[-1]["stage"] == "cancelling"
    # A worker still unwinding buffers progress after the cancel ack.
    writes_before = len(writes)
    manager._update(build_id, progress=0.55)
    assert manager._flush_telemetry_buffer(build_id) is True
    stored = manager.repo.get_build(build_id)
    # The cancelling guard applies to flushed values exactly as to direct ones:
    # a late flush cannot resurrect the pre-cancel stage.
    assert stored["stage"] == "cancelling"
    assert stored["cancel_requested"] is True
    assert stored["progress"] == 0.55
    assert len(writes) == writes_before + 1


def test_flush_applies_the_cancelling_guard_like_sync_writes(manager, running_build) -> None:
    """The pre-existing cancelling guard must fire on flushed writes, not just direct ones.

    Pause sets cancel_requested without moving the stage, so a later flush reads
    a build whose stage is no longer "cancelling" while cancellation is
    requested. Every synchronous write already forces the stage back; a flush
    that skipped the guard would leave the UI on a stale stage.
    """
    build_id, _writes = running_build
    manager.pause(build_id)
    manager._update(build_id, progress=0.55)
    assert manager._flush_telemetry_buffer(build_id) is True
    stored = manager.repo.get_build(build_id)
    assert stored["cancel_requested"] is True
    assert stored["stage"] == "cancelling"
    assert stored["progress"] == 0.55


def test_cancel_ack_folds_buffered_telemetry(manager, running_build) -> None:
    build_id, writes = running_build
    manager._update(build_id, progress=0.55)
    manager._increment_metric(build_id, "transport_retries", 1)
    writes_before = len(writes)
    manager.cancel(build_id)
    # The acknowledgment is a synchronous-class write: one write carries the
    # ack fields AND the buffered telemetry.
    assert len(writes) == writes_before + 1
    stored = manager.repo.get_build(build_id)
    assert stored["cancel_requested"] is True
    assert stored["stage"] == "cancelling"
    assert stored["progress"] == 0.55
    assert stored["llm_metrics"]["transport_retries"] == 1


def test_pause_ack_folds_buffered_telemetry(manager, running_build) -> None:
    build_id, writes = running_build
    manager._update(build_id, progress=0.55)
    writes_before = len(writes)
    manager.pause(build_id)
    assert len(writes) == writes_before + 1
    stored = manager.repo.get_build(build_id)
    assert stored["pause_requested"] is True
    assert stored["cancel_requested"] is True
    assert stored["progress"] == 0.55


def test_progress_is_clamped_at_store_and_flush(manager, running_build) -> None:
    build_id, _writes = running_build
    view = manager._update(build_id, progress=1.5)
    assert view["progress"] == 1.0
    manager._update(build_id, progress=-0.2)
    assert manager._flush_telemetry_buffer(build_id) is True
    stored = manager.repo.get_build(build_id)
    assert stored["progress"] == 0.0


def test_discard_build_drops_the_buffer(manager) -> None:
    build_id = _running_build(manager)
    manager._increment_metric(build_id, "calls", 1)
    stored = manager.repo.get_build(build_id)
    stored["status"] = "failed"
    manager.repo.save_build(stored)
    manager.discard_build(build_id)
    assert manager._telemetry_buffers.get(build_id) is None


def test_missing_build_flush_drops_the_buffer_quietly(manager) -> None:
    manager._increment_metric("build-does-not-exist", "calls", 1)
    assert manager._flush_telemetry_buffer("build-does-not-exist") is False
    assert manager._telemetry_buffers.get("build-does-not-exist") is None


def test_invalidation_hooks_clear_the_buffers(manager) -> None:
    build_id = _running_build(manager)
    manager._increment_metric(build_id, "calls", 1)
    # The F2 lesson applied: a bulk tree replacement must invalidate the
    # in-memory state derived from the replaced files.
    manager.invalidate_corpus_write_state()
    assert manager._telemetry_buffers == {}
    manager._increment_metric(build_id, "calls", 1)
    manager.reset_in_memory_state()
    assert manager._telemetry_buffers == {}


def test_buffers_do_not_leak_across_builds(manager) -> None:
    asset = manager.repo.save_asset(b"One paragraph of text.\n\nAnother paragraph.", filename="essay.txt")
    first = manager.create({"asset_id": asset["asset_id"], "provider": "ollama", "model": "m"})["build_id"]
    second = manager.create({"asset_id": asset["asset_id"], "provider": "ollama", "model": "m"})["build_id"]
    for build_id in (first, second):
        stored = manager.repo.get_build(build_id)
        stored["status"] = "running"
        stored["stage"] = "enriching"
        manager.repo.save_build(stored)
    manager._update(first, progress=0.5)
    manager._increment_metric(first, "calls", 2)
    assert manager._flush_telemetry_buffer(first) is True
    assert manager.repo.get_build(first)["progress"] == 0.5
    # The second build is untouched: no cross-build retention.
    assert second not in manager._telemetry_buffers
    assert manager.repo.get_build(second).get("progress") == 0.0
    assert manager.repo.get_build(second).get("llm_metrics") is None


def test_timer_flushes_a_due_buffer_and_exits_when_idle(manager) -> None:
    build_id = _running_build(manager)
    manager._telemetry_flush_interval = 0.05
    manager._update(build_id, progress=0.5)
    # The timer lands the buffered telemetry without any further caller action.
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if manager.repo.get_build(build_id).get("progress") == 0.5:
            break
        time.sleep(0.02)
    assert manager.repo.get_build(build_id).get("progress") == 0.5
    # With the buffer empty the thread exits on its own (no leaked thread).
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and manager._telemetry_timer is not None:
        time.sleep(0.02)
    assert manager._telemetry_timer is None


def test_crash_between_flushes_bounds_the_loss(manager) -> None:
    build_id = _running_build(manager)
    # The periodic timer cannot fire during the test: the loss bound under
    # test is "what a crash before the next flush leaves behind".
    manager._telemetry_flush_interval = 10_000.0
    # One flushed generation is durable.
    manager._update(build_id, progress=0.1)
    assert manager._flush_telemetry_buffer(build_id) is True
    # The next generation accumulates but never flushes: a crash here loses
    # only the unflushed deltas (at most one flush interval of accumulation in
    # production), never the durable generation.
    manager._update(build_id, progress=0.9)
    manager._increment_metric(build_id, "calls", 7)
    manager._telemetry_timer_stop.set()
    restarted = cb.PdfCorpusBuildManager(manager.repo, max_workers=1)
    try:
        stored = manager.repo.get_build(build_id)
        assert stored["progress"] == 0.1
        assert stored.get("llm_metrics") is None
        # The restarted process starts with no buffer for the build.
        assert restarted._telemetry_buffers.get(build_id) is None
    finally:
        restarted._executor.shutdown(wait=True)
        restarted._telemetry_timer_stop.set()


def test_rerun_terminal_exit_lands_preterminal_telemetry_and_its_own_values_win(manager) -> None:
    build_id = _running_build(manager, stage="metadata_enrichment_rerun")
    # The buffered pre-terminal telemetry of a rerun...
    manager._update(build_id, progress=0.5)
    manager._increment_metric(build_id, "calls", 2)
    # ...and the terminal-exit writer pattern used by the rerun workers: read,
    # fold, apply the writer's own (newer) mutations, save.
    final = manager.repo.get_build(build_id)
    manager._fold_telemetry_buffer(build_id, final)
    final.update({"status": "awaiting_review", "stage": "review", "progress": 1.0})
    manager.repo.save_build(final)
    stored = manager.repo.get_build(build_id)
    # The writer's terminal progress wins on overlap; the pre-terminal metric
    # lands instead of being dropped by the flush's terminal rule.
    assert stored["progress"] == 1.0
    assert stored["status"] == "awaiting_review"
    assert stored["llm_metrics"]["calls"] == 2


def test_bucket_counters_and_active_tasks_stay_synchronous(manager, running_build) -> None:
    build_id, writes = running_build
    # The read-your-writes exception: the family-checkpoint callbacks compute
    # these as absolute values from unlocked disk reads, so buffering them
    # could lose a transition. They must keep writing through.
    manager._update(build_id, metadata_tasks_running=1, metadata_active_tasks=[{"record_id": "r1"}])
    assert len(writes) == 1
    assert writes[0]["metadata_tasks_running"] == 1
    # Plain timestamps and per-record completion counters remain bufferable.
    manager._update(build_id, metadata_last_progress_at="2026-12-31T00:00:00+00:00", metadata_enriched_count=4)
    assert len(writes) == 1
    assert manager._flush_telemetry_buffer(build_id) is True
    stored = manager.repo.get_build(build_id)
    assert stored["metadata_enriched_count"] == 4
    assert stored["metadata_last_progress_at"] == "2026-12-31T00:00:00+00:00"


def test_buffered_writers_racing_cancel_and_flush_lose_nothing(manager) -> None:
    """Buffering workers, a cancel ack, and a flush race: every effect survives.

    Whichever order the locks admit, the cancel's durable acknowledgment, the
    workers' metric deltas, and the flushed progress are all present afterwards.
    """
    build_id = _running_build(manager)
    barrier = threading.Barrier(4)
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            barrier.wait(timeout=30)
            for _ in range(20):
                manager._increment_metric(build_id, "calls")
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    def cancelling() -> None:
        try:
            barrier.wait(timeout=30)
            manager.cancel(build_id)
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    def flushing() -> None:
        try:
            barrier.wait(timeout=30)
            manager._update(build_id, progress=0.6)
            manager._flush_telemetry_buffer(build_id)
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    threads += [threading.Thread(target=cancelling), threading.Thread(target=flushing)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors
    # Drain whatever the race left buffered so every effect is durable.
    manager._flush_telemetry_buffer(build_id)
    stored = manager.repo.get_build(build_id)
    assert stored["cancel_requested"] is True
    assert stored["stage"] == "cancelling"
    assert stored["llm_metrics"]["calls"] == 40
    assert float(stored.get("progress") or 0.0) == 0.6


def test_write_count_bound_for_a_bufferable_phase(manager, running_build, monkeypatch) -> None:
    """The plan's acceptance bound, measured deterministically.

    With the periodic timer out of the picture (an effectively infinite
    interval), a phase whose updates are all bufferable produces ZERO
    build.json writes; each synchronous-class event produces exactly one, and
    that write carries the folded telemetry. This is the testable half of
    "writes per phase = synchronous-class events + elapsed-time flushes"; the
    elapsed-time half is measured by the I0 harness with the timer live.
    """
    build_id, writes = running_build
    manager._telemetry_flush_interval = 10_000.0
    for index in range(1, 51):
        manager._update(build_id, progress=round(0.1 + index * 0.001, 6))
        manager._increment_metric(build_id, "escalations")
    # Fifty buffered progress ticks and fifty metric increments: no writes.
    assert writes == []
    # One synchronous-class event (a warning) folds everything into one write.
    manager._append_warning(build_id, "a durable warning")
    assert len(writes) == 1
    assert writes[0]["warnings"] == ["a durable warning"]
    assert writes[0]["llm_metrics"]["escalations"] == 50
    assert abs(float(writes[0]["progress"]) - 0.15) < 1e-9
    # A real stage transition is the second synchronous-class event.
    manager._update(build_id, stage="finalizing_review")
    assert len(writes) == 2
    assert writes[1]["stage"] == "finalizing_review"


# --- F12: warning dedup must not rewrite build.json per duplicate consultation ----------------


def test_duplicate_warning_does_not_rewrite_the_build(manager, running_build) -> None:
    """A repeated identical warning is already durable and visible: zero extra writes.

    Why: the cache client's warning channel fires per consultation (§4.8).
    _append_warning deduped the message list but still called save_build on
    every invocation, so a persistently failing store cost one full locked
    build.json rewrite per duplicate consultation. The duplicate check must
    skip the write, not just the append.
    """
    build_id, writes = running_build
    manager._append_warning(build_id, "stage cache lookup failed")
    assert len(writes) == 1
    for _ in range(25):
        manager._append_warning(build_id, "stage cache lookup failed")
    # Duplicates carry no new information and nothing buffered: no writes.
    assert len(writes) == 1
    stored = manager.repo.get_build(build_id)
    assert stored["warnings"] == ["stage cache lookup failed"]


def test_duplicate_warning_with_buffered_telemetry_still_folds_it(manager, running_build) -> None:
    """The duplicate optimization must never lose pending telemetry: one write, both effects."""
    build_id, writes = running_build
    manager._append_warning(build_id, "storage was busy")
    manager._update(build_id, progress=0.5)
    manager._increment_metric(build_id, "calls", 2)
    # The duplicate message itself adds nothing, but the buffered telemetry
    # must still land in this synchronous-class write.
    manager._append_warning(build_id, "storage was busy")
    assert len(writes) == 2
    assert writes[-1]["progress"] == 0.5
    assert writes[-1]["llm_metrics"]["calls"] == 2
    assert writes[-1]["warnings"] == ["storage was busy"]


def test_distinct_warnings_still_append_and_write(manager, running_build) -> None:
    """Genuine distinct failures stay visible: each new message is appended and written."""
    build_id, writes = running_build
    manager._append_warning(build_id, "first failure")
    manager._append_warning(build_id, "second failure")
    manager._append_warning(build_id, "first failure")  # duplicate again
    assert len(writes) == 2
    stored = manager.repo.get_build(build_id)
    assert stored["warnings"] == ["first failure", "second failure"]


def test_duplicate_warning_storm_is_write_bounded(manager, running_build) -> None:
    """Thousands of duplicate consultations cost zero build.json writes (the F12 bound)."""
    build_id, writes = running_build
    manager._append_warning(build_id, "recurring cache failure")
    assert len(writes) == 1
    for _ in range(2_000):
        manager._append_warning(build_id, "recurring cache failure")
    assert len(writes) == 1
    # A genuinely new warning after the storm still writes exactly once.
    manager._append_warning(build_id, "a new failure")
    assert len(writes) == 2
    assert manager.repo.get_build(build_id)["warnings"] == ["recurring cache failure", "a new failure"]
