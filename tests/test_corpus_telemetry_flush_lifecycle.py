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

"""Shared telemetry timer: failure isolation, deadline scheduling, review phase (F16-F18).

Why: the manager-owned flush timer is shared by every build. Three contracts
were untested or unmet:

- F16 (failure isolation): one build's flush failure must neither stop another
  build's flush nor kill the timer, and a flush must never drop pending
  telemetry before its durable persistence is verified. A failure AFTER the
  durable commit (a post-write side effect) must not be blindly retried into
  double-counted additive metrics; a failure BEFORE it keeps the buffer for a
  later tick, deferred to the timer cadence so a persistently failing store
  cannot spin or storm warnings.
- F17 (scheduling): the timer polls, but a buffer stored just after a poll
  used to wait nearly twice the configured interval (poll interval + age
  threshold). The plan's bound is "unflushed buffered progress/counters
  (<= one flush interval)". The timer now schedules against the earliest
  pending deadline; these tests control the clock so the bound is measured,
  not sampled.
- F18 (review phase): ``awaiting_review`` ends the automated run, but the
  review phase is live interactive work — boundary adjudication and
  reviewer-evidence suggestions run model calls attributed to the build.
  Pre-buffering behavior persisted every increment regardless of status; the
  flush must keep review-phase telemetry without resurrecting terminal state
  or dropping post-terminal counters of genuinely terminated runs.

How: real manager methods on a real repository in a temporary tree. Failures
are injected by wrapping the repository's read/write methods with controlled
flags; concurrency uses Events with bounded waits; the scheduling tests drive
a controlled clock instead of arbitrary sleeps.
"""

from __future__ import annotations

import logging
import sys
import time
import types
from pathlib import Path

import pytest

sys.modules.setdefault("chromadb", types.SimpleNamespace())
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app.corpus import corpus_build_manager as mgr_mod  # noqa: E402
from app.corpus import corpus_builder as cb  # noqa: E402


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


def _running_build(manager, stage: str = "enriching", status: str = "running") -> str:
    asset = manager.repo.save_asset(b"One paragraph of text.\n\nAnother paragraph.", filename="essay.txt")
    build = manager.create({"asset_id": asset["asset_id"], "provider": "ollama", "model": "m"})
    build_id = build["build_id"]
    stored = manager.repo.get_build(build_id)
    stored["status"] = status
    stored["stage"] = stage
    manager.repo.save_build(stored)
    return build_id


def _make_due(manager, build_id: str, interval: float) -> None:
    """Force a build's buffer past its deadline so a direct sweep is deterministic."""
    entry = manager._telemetry_buffers.get(build_id)
    assert entry is not None
    entry["since"] = time.monotonic() - 10 * interval


def _wait_until(predicate, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


# --- F16: failure isolation -------------------------------------------------------------------


def test_flush_failure_for_one_build_does_not_block_another(manager, monkeypatch) -> None:
    """Build A's durable-write failure must not stop build B's flush (F16)."""
    interval = 0.05
    manager._telemetry_flush_interval = interval
    # No timer thread: this test drives the sweeps directly and asserts exact
    # per-build outcomes; a concurrent shared timer would race it for the
    # same entries. Timer liveness has its own dedicated tests.
    monkeypatch.setattr(manager, "_ensure_telemetry_timer_locked", lambda: None)
    a_id = _running_build(manager)
    b_id = _running_build(manager)
    manager._increment_metric(a_id, "calls", 3)
    manager._increment_metric(b_id, "calls", 4)
    _make_due(manager, a_id, interval)
    _make_due(manager, b_id, interval)

    fail_a = {"active": True}
    original_save = manager.repo.save_build

    def flaky_save(build):
        if build["build_id"] == a_id and fail_a["active"]:
            raise OSError("injected durable-write failure")
        return original_save(build)

    monkeypatch.setattr(manager.repo, "save_build", flaky_save)
    manager._flush_due_telemetry()
    # B landed; A did not, and A's buffer survived for a later tick.
    assert manager.repo.get_build(b_id)["llm_metrics"]["calls"] == 4
    assert manager.repo.get_build(a_id).get("llm_metrics") is None
    assert manager._telemetry_buffers.get(a_id) is not None
    # The retry after the failure clears lands A's delta exactly once.
    fail_a["active"] = False
    _make_due(manager, a_id, interval)
    manager._flush_due_telemetry()
    assert manager.repo.get_build(a_id)["llm_metrics"]["calls"] == 3
    assert manager._telemetry_buffers.get(a_id) is None


def test_persistent_failure_defers_the_retry_instead_of_spinning(manager, monkeypatch) -> None:
    """A persistently failing store retries at its deferred deadline, never in a busy loop (F16)."""
    interval = 0.05
    manager._telemetry_flush_interval = interval
    # No timer thread: this test drives the sweeps directly and counts store
    # attempts exactly; a concurrent shared timer would race it for the same
    # entry. The timer's own cadence is pinned by the scheduling tests.
    monkeypatch.setattr(manager, "_ensure_telemetry_timer_locked", lambda: None)
    build_id = _running_build(manager)
    manager._increment_metric(build_id, "calls", 2)

    fail = {"active": True, "attempts": 0}
    original_save = manager.repo.save_build

    def flaky_save(build):
        # Count EVERY save call, not only the failing ones: the assertions
        # below distinguish "the deferred buffer was never retried" (no save
        # calls) from "the retry reached the store and landed" (one more
        # save call). Conditional counting could not tell those apart.
        fail["attempts"] += 1
        if fail["active"]:
            raise OSError("injected durable-write failure")
        return original_save(build)

    monkeypatch.setattr(manager.repo, "save_build", flaky_save)
    _make_due(manager, build_id, interval)
    manager._flush_due_telemetry()
    assert fail["attempts"] == 1
    # The deferred buffer is no longer due: immediate sweeps add no attempts.
    for _ in range(5):
        manager._flush_due_telemetry()
    assert fail["attempts"] == 1
    # Once the failure clears, the next due sweep lands the delta exactly once.
    fail["active"] = False
    _make_due(manager, build_id, interval)
    manager._flush_due_telemetry()
    assert fail["attempts"] == 2
    assert manager.repo.get_build(build_id)["llm_metrics"]["calls"] == 2


def test_pre_commit_failure_keeps_the_buffer_for_a_later_tick(manager, monkeypatch) -> None:
    """A write that failed before committing must not lose the buffered telemetry (F16)."""
    interval = 0.05
    manager._telemetry_flush_interval = interval
    # No timer thread: this test drives the flushes directly and asserts the
    # exact buffer identity across them; a concurrent shared timer would race
    # it for the same entry.
    monkeypatch.setattr(manager, "_ensure_telemetry_timer_locked", lambda: None)
    build_id = _running_build(manager)
    manager._increment_metric(build_id, "calls", 2)
    manager._update(build_id, progress=0.4)

    fail = {"active": True}
    original_save = manager.repo.save_build

    def flaky_save(build):
        if fail["active"]:
            raise OSError("injected durable-write failure")
        return original_save(build)

    monkeypatch.setattr(manager.repo, "save_build", flaky_save)
    _make_due(manager, build_id, interval)
    entry = manager._telemetry_buffers[build_id]
    stale_since = entry["since"]
    assert manager._flush_telemetry_buffer(build_id) is False
    # Nothing landed, and the buffer survived with its deadline deferred.
    assert manager.repo.get_build(build_id).get("llm_metrics") is None
    assert manager._telemetry_buffers.get(build_id) is entry
    assert entry["since"] > stale_since
    fail["active"] = False
    _make_due(manager, build_id, interval)
    assert manager._flush_telemetry_buffer(build_id) is True
    stored = manager.repo.get_build(build_id)
    assert stored["llm_metrics"]["calls"] == 2
    assert stored["progress"] == 0.4


def test_post_commit_failure_is_not_blindly_retried_into_duplicates(manager, monkeypatch) -> None:
    """A failure AFTER the durable commit must not re-fold the same additive deltas (F16)."""
    build_id = _running_build(manager)
    manager._increment_metric(build_id, "calls", 3)

    fail = {"active": True}
    original_save = manager.repo.save_build

    def save_then_raise(build):
        result = original_save(build)
        if fail["active"]:
            raise OSError("injected post-commit side-effect failure")
        return result

    monkeypatch.setattr(manager.repo, "save_build", save_then_raise)
    # The write landed; the flush reports success and drops the buffer rather
    # than retrying the additive deltas into a double count.
    assert manager._flush_telemetry_buffer(build_id) is True
    assert manager._telemetry_buffers.get(build_id) is None
    assert manager.repo.get_build(build_id)["llm_metrics"]["calls"] == 3
    # Later increments still land exactly once after the failure clears.
    fail["active"] = False
    manager._increment_metric(build_id, "calls", 1)
    assert manager._flush_telemetry_buffer(build_id) is True
    assert manager.repo.get_build(build_id)["llm_metrics"]["calls"] == 4


def test_transient_read_failure_keeps_the_buffer(manager, monkeypatch) -> None:
    """A transient build-read error is not a deletion: the buffer waits for a later tick (F16)."""
    build_id = _running_build(manager)
    manager._increment_metric(build_id, "calls", 2)

    reads = {"count": 0}
    original_get = manager.repo.get_build

    def flaky_get(bid):
        reads["count"] += 1
        if reads["count"] == 1:
            raise OSError("injected transient read failure")
        return original_get(bid)

    monkeypatch.setattr(manager.repo, "get_build", flaky_get)
    assert manager._flush_telemetry_buffer(build_id) is False
    assert manager._telemetry_buffers.get(build_id) is not None
    assert manager._flush_telemetry_buffer(build_id) is True
    assert manager.repo.get_build(build_id)["llm_metrics"]["calls"] == 2


def test_missing_build_still_drops_the_buffer_quietly(manager) -> None:
    """A genuinely missing build is a deletion, not a transient failure: drop without writes."""
    manager._increment_metric("build-does-not-exist", "calls", 1)
    assert manager._flush_telemetry_buffer("build-does-not-exist") is False
    assert manager._telemetry_buffers.get("build-does-not-exist") is None


def test_repeated_flush_failures_warn_once_per_build_per_episode(manager, monkeypatch, caplog) -> None:
    """Persistent failures stay visible without a warning storm (F16)."""
    interval = 0.05
    manager._telemetry_flush_interval = interval
    # No timer thread in this test (same pattern as the controlled-clock
    # scheduling test): the warning-episode math is under test, and the
    # shared timer would race the test's direct flushes for the same entry —
    # the manual deadline back-dating keeps the entry always due, so the
    # timer sweeps in a tight cadence and can consume the buffer between two
    # assertions. Timer liveness and cadence have their own dedicated tests.
    monkeypatch.setattr(manager, "_ensure_telemetry_timer_locked", lambda: None)
    build_id = _running_build(manager)
    # create() buffers nothing, so the failure loop needs a bufferable entry
    # to have something to defer (the contract under test is the flush
    # episode, not the buffer's origin).
    manager._increment_metric(build_id, "calls", 1)
    caplog.set_level(logging.WARNING, logger=mgr_mod.__name__)

    fail = {"active": True}
    original_save = manager.repo.save_build

    def flaky_save(build):
        if fail["active"]:
            raise OSError("injected durable-write failure")
        return original_save(build)

    monkeypatch.setattr(manager.repo, "save_build", flaky_save)
    for _ in range(4):
        _make_due(manager, build_id, interval)
        manager._flush_telemetry_buffer(build_id)
    episode_one = [r for r in caplog.records if build_id in r.getMessage()]
    assert len(episode_one) == 1
    # A successful flush ends the episode: a later failure is visible again.
    fail["active"] = False
    _make_due(manager, build_id, interval)
    assert manager._flush_telemetry_buffer(build_id) is True
    # The successful flush consumed the buffer, so the second episode needs a
    # fresh deferrable entry — the marker was discarded with it.
    fail["active"] = True
    manager._increment_metric(build_id, "calls", 1)
    _make_due(manager, build_id, interval)
    manager._flush_telemetry_buffer(build_id)
    episode_two = [r for r in caplog.records if build_id in r.getMessage()]
    assert len(episode_two) == 2


def test_timer_thread_survives_a_persistently_failing_build(manager, monkeypatch) -> None:
    """The shared timer stays alive while work remains, despite one build failing (F16)."""
    interval = 0.05
    manager._telemetry_flush_interval = interval
    a_id = _running_build(manager)
    b_id = _running_build(manager)
    manager._increment_metric(a_id, "calls", 1)
    manager._increment_metric(b_id, "calls", 1)

    fail = {"active": True}
    original_save = manager.repo.save_build

    def flaky_save(build):
        if build["build_id"] == a_id and fail["active"]:
            raise OSError("injected durable-write failure")
        return original_save(build)

    monkeypatch.setattr(manager.repo, "save_build", flaky_save)
    # The store path starts the timer; B must land through it even though A
    # fails on every attempt. (A's entry is created first, so a timer that
    # died on A's exception would never reach B.)
    manager._ensure_telemetry_timer_locked()
    assert _wait_until(lambda: manager.repo.get_build(b_id).get("llm_metrics", {}).get("calls") == 1)
    assert manager._telemetry_buffers.get(a_id) is not None
    timer = manager._telemetry_timer
    assert timer is not None and timer.is_alive()
    fail["active"] = False


def test_increments_after_a_failed_flush_survive_the_retry(manager, monkeypatch) -> None:
    """Concurrent new increments survive a failed flush and are counted exactly once (F16)."""
    # Every sibling timing test pins the interval explicitly: with the 2 s
    # default, the deferral after the failed flush could never become due
    # within this test's 0.5 s back-dating.
    manager._telemetry_flush_interval = 0.05
    # No timer thread: this test drives the flushes directly and asserts the
    # exact deferral/landing sequence; a concurrent shared timer would race
    # it for the same entry.
    monkeypatch.setattr(manager, "_ensure_telemetry_timer_locked", lambda: None)
    build_id = _running_build(manager)
    manager._increment_metric(build_id, "calls", 3)

    fail = {"active": True}
    original_save = manager.repo.save_build

    def flaky_save(build):
        if fail["active"]:
            raise OSError("injected durable-write failure")
        return original_save(build)

    monkeypatch.setattr(manager.repo, "save_build", flaky_save)
    assert manager._flush_telemetry_buffer(build_id) is False
    # New increments arrive while the store is still failing: they join the
    # retained buffer instead of being lost.
    manager._increment_metric(build_id, "calls", 2)
    fail["active"] = False
    assert manager._flush_telemetry_buffer(build_id) is False  # deferred: not due yet
    _make_due(manager, build_id, 0.05)
    assert manager._flush_telemetry_buffer(build_id) is True
    assert manager.repo.get_build(build_id)["llm_metrics"]["calls"] == 5


# --- F17: deadline scheduling -------------------------------------------------------------------


def test_scheduling_waits_for_the_earliest_pending_deadline(manager, monkeypatch) -> None:
    """The timer waits for the earliest pending deadline, not a whole poll interval (F17).

    The clock is controlled so the bound is measured, not sampled: a buffer
    must become due exactly one interval after it was stored, and the wait
    must be the time remaining to the EARLIEST deadline across builds.
    """
    interval = 2.0
    manager._telemetry_flush_interval = interval
    # No timer thread in this test: the scheduling math is under test.
    monkeypatch.setattr(manager, "_ensure_telemetry_timer_locked", lambda: None)
    clock = {"now": 1000.0}
    monkeypatch.setattr(mgr_mod, "time", types.SimpleNamespace(monotonic=lambda: clock["now"]))

    build_id = _running_build(manager)
    clock["now"] = 1000.0
    manager._increment_metric(build_id, "calls", 1)  # since=1000.0, deadline=1002.0
    clock["now"] = 1001.0
    # One second to the deadline: the wait is the deadline, not the interval.
    assert manager._next_telemetry_flush_delay() == pytest.approx(1.0)
    clock["now"] = 1001.75
    assert manager._next_telemetry_flush_delay() == pytest.approx(0.25)
    clock["now"] = 1002.5
    # Deadline passed: flush immediately, never a negative wait.
    assert manager._next_telemetry_flush_delay() == 0.0

    # A second build with a LATER deadline does not extend the earliest one.
    other_id = _running_build(manager)
    clock["now"] = 1003.0
    manager._increment_metric(other_id, "calls", 1)  # deadline=1005.0
    # build_id's deadline (1002.0) is in the past; the earliest deadline wins.
    assert manager._next_telemetry_flush_delay() == 0.0

    # An update to an existing entry keeps its original deadline: the oldest
    # pending data bounds the wait.
    clock["now"] = 1004.0
    manager._telemetry_buffers[build_id]["since"] = 1003.0  # deadline=1005.0
    manager._increment_metric(build_id, "calls", 1)  # merges; since unchanged
    assert manager._telemetry_buffers[build_id]["since"] == 1003.0
    assert manager._next_telemetry_flush_delay() == pytest.approx(1.0)

    # Idle: no pending work means the timer exits and reports no delay.
    manager._telemetry_buffers.clear()
    assert manager._next_telemetry_flush_delay() is None
    assert manager._telemetry_timer is None


def test_staggered_builds_flush_without_caller_action(manager) -> None:
    """Staggered builds both land through the shared timer alone, then it exits idle (F17 liveness).

    The stagger is deterministic (B's buffer is half an interval older), so
    no sleep arithmetic decides the outcome; the bound itself is pinned by
    the controlled-clock scheduling test above.
    """
    interval = 0.2
    manager._telemetry_flush_interval = interval
    a_id = _running_build(manager)
    b_id = _running_build(manager)
    manager._update(a_id, progress=0.25)
    manager._update(b_id, progress=0.75)
    manager._telemetry_buffers[b_id]["since"] = time.monotonic() - interval / 2
    assert _wait_until(
        lambda: manager.repo.get_build(a_id).get("progress") == 0.25
        and manager.repo.get_build(b_id).get("progress") == 0.75
    )
    # With the buffers empty the shared timer exits on its own (no leak).
    assert _wait_until(lambda: manager._telemetry_timer is None)


def test_timer_restarts_after_an_idle_exit(manager) -> None:
    """A later store restarts the exited timer: no orphaned buffers (F17)."""
    interval = 0.05
    manager._telemetry_flush_interval = interval
    build_id = _running_build(manager)
    manager._update(build_id, progress=0.3)
    assert _wait_until(lambda: manager.repo.get_build(build_id).get("progress") == 0.3)
    assert _wait_until(lambda: manager._telemetry_timer is None)
    # New work starts a fresh timer that lands the new buffer.
    manager._update(build_id, progress=0.8)
    assert _wait_until(lambda: manager.repo.get_build(build_id).get("progress") == 0.8)
    timer = manager._telemetry_timer
    assert timer is None or timer.is_alive()


# --- F18: review-phase interactive telemetry ----------------------------------------------------


def test_review_phase_metric_increments_persist(manager) -> None:
    """Interactive review-phase provider calls keep their telemetry (F18).

    awaiting_review ends the automated run, but boundary adjudication and
    reviewer-evidence suggestions run model calls attributed to the build
    during review. Before telemetry buffering every increment persisted
    regardless of status; the flush must not discard them.
    """
    build_id = _running_build(manager, stage="review", status="awaiting_review")
    # Two reviewer-evidence suggestions plus one escalation, as the
    # interactive paths fire them.
    manager._increment_metric(build_id, "other_calls", 1)
    manager._increment_metric(build_id, "other_calls", 1)
    manager._increment_metric(build_id, "escalations", 1)
    assert manager._flush_telemetry_buffer(build_id) is True
    metrics = manager.repo.get_build(build_id)["llm_metrics"]
    assert metrics["other_calls"] == 2
    assert metrics["escalations"] == 1


def test_review_phase_flush_never_resurrects_status_or_stage(manager) -> None:
    """A review-phase flush writes telemetry only: status and stage stand (F18)."""
    build_id = _running_build(manager, stage="review", status="awaiting_review")
    manager._update(build_id, progress=0.9)
    stored = manager.repo.get_build(build_id)
    stored["cancel_requested"] = True
    manager.repo.save_build(stored)
    assert manager._flush_telemetry_buffer(build_id) is True
    after = manager.repo.get_build(build_id)
    assert after["status"] == "awaiting_review"
    assert after["stage"] == "review"
    assert after["progress"] == 0.9
    assert after["cancel_requested"] is True


def test_review_phase_flush_preserves_a_newer_stage_transition(manager) -> None:
    """A transition that landed after buffering is not walked back by the flush (F18)."""
    build_id = _running_build(manager)
    manager._update(build_id, progress=0.6)
    # A direct writer (one that does not route through _update) moves the
    # build into review after the buffer was stored.
    stored = manager.repo.get_build(build_id)
    stored.update({"status": "awaiting_review", "stage": "review"})
    manager.repo.save_build(stored)
    assert manager._flush_telemetry_buffer(build_id) is True
    after = manager.repo.get_build(build_id)
    assert after["status"] == "awaiting_review"
    assert after["stage"] == "review"
    assert after["progress"] == 0.6


@pytest.mark.parametrize("status", ["cancelled", "failed", "interrupted"])
def test_truly_terminal_statuses_still_drop_post_terminal_counters(manager, status) -> None:
    """Genuinely terminated runs keep the plan's accepted post-terminal drop (F18)."""
    build_id = _running_build(manager, stage=status, status=status)
    manager._increment_metric(build_id, "calls", 5)
    assert manager._flush_telemetry_buffer(build_id) is False
    assert manager._telemetry_buffers.get(build_id) is None
    assert manager.repo.get_build(build_id).get("llm_metrics") is None


def test_timer_during_review_lands_review_metrics(manager) -> None:
    """The periodic timer fires during review and lands interactive metrics (F18)."""
    interval = 0.05
    manager._telemetry_flush_interval = interval
    build_id = _running_build(manager, stage="review", status="awaiting_review")
    manager._increment_metric(build_id, "other_calls", 2)
    assert _wait_until(lambda: manager.repo.get_build(build_id).get("llm_metrics", {}).get("other_calls") == 2)


def test_review_phase_totals_are_durable_and_additive(manager) -> None:
    """Review-phase totals survive a reload and add to seeded counters exactly once (F18)."""
    build_id = _running_build(manager, stage="review", status="awaiting_review")
    stored = manager.repo.get_build(build_id)
    stored["llm_metrics"] = {"other_calls": 5}
    manager.repo.save_build(stored)
    manager._increment_metric(build_id, "other_calls", 2)
    assert manager._flush_telemetry_buffer(build_id) is True
    # A second review request adds without re-counting the first.
    manager._increment_metric(build_id, "other_calls", 1)
    assert manager._flush_telemetry_buffer(build_id) is True
    reloaded = cb.PdfCorpusRepository(manager.repo.root).get_build(build_id)
    assert reloaded["llm_metrics"]["other_calls"] == 8