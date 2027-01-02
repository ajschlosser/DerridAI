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

"""T28 acceptance: terminal turn updates are fenced to one attempt identity.

Why: a Research turn can outlive the job a late callback was written for — a
retry supersedes it, a duplicate event is replayed, an owner boundary moves, a
restart interrupts the run. Every terminal update must therefore be conditional
on the active owner, thread, turn, attempt, job and state in one durable
operation, and every ignored delivery must stay visible instead of rewriting
identities it does not own.

How: the real SQLite thread store and the real ``research_threads`` service; a
dict stands in for RAGJobManager at the documented boundary (the same seam
tests/test_research_turn_reconciliation.py uses). Every step is an explicit
call in a fixed order — no threads, sleeps or timing races. The core
superseded-attempt probes live in tests/test_r28_attempt_fencing_repro.py;
this file covers the remaining T28 scenarios.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app.persistence import SQLiteSystemRepository  # noqa: E402
from app.research import research_threads  # noqa: E402
from app.research.research_thread_store import (  # noqa: E402
    ResearchThreadStore,
    ThreadBusy,
    ThreadNotFound,
    TurnFence,
    job_matches_turn,
)

OWNER = "alice"


@pytest.fixture()
def store(tmp_path, monkeypatch) -> ResearchThreadStore:
    thread_store = ResearchThreadStore(tmp_path / "system.sqlite3")
    monkeypatch.setattr(research_threads, "thread_store", lambda: thread_store)
    monkeypatch.setattr(research_threads, "notify_changed", lambda: None)
    return thread_store


class FakeJobs:
    """Dict standing in for RAGJobManager; binds like RAGJobManager.create."""

    def __init__(self) -> None:
        self.jobs: dict[str, dict[str, Any]] = {}

    def bind(self, turn_id: str, job_id: str) -> None:
        research_threads.bind_job(turn_id, OWNER, job_id)
        self.jobs[job_id] = {
            "id": job_id,
            "owner": OWNER,
            "turn_id": turn_id,
            "status": "queued",
        }

    def get(self, job_id: str) -> dict[str, Any]:
        return dict(self.jobs[job_id])  # KeyError when unknown, like the real manager


def _running_turn(store: ResearchThreadStore, jobs: FakeJobs, job_id: str = "job-1"):
    thread = store.create_thread(OWNER)
    turn, _ = store.append_turn(thread["thread_id"], OWNER, "What is the trace?")
    jobs.bind(turn["turn_id"], job_id)
    return thread, turn


def _payload(jobs: FakeJobs, job_id: str, **updates: Any) -> dict[str, Any]:
    return {**jobs.jobs[job_id], **updates}


def test_duplicate_terminal_delivery_changes_nothing(store) -> None:
    """The same terminal event delivered twice is one completion, not a rewrite."""
    jobs = FakeJobs()
    _, turn = _running_turn(store, jobs)
    completed = _payload(jobs, "job-1", status="completed",
                         response_cache={"record_id": "resp-1"})
    assert research_threads.sync_turn_from_job(completed) is True
    settled = store.get_turn(turn["turn_id"], OWNER)
    assert (settled["status"], settled["research_run_id"],
            settled["response_record_id"]) == ("completed", "job-1", "resp-1")

    # A replayed delivery — the worker's finally block and a reconciliation
    # poll can both describe the same finished job — must not touch the row.
    assert research_threads.sync_turn_from_job(completed) is False
    assert store.get_turn(turn["turn_id"], OWNER) == settled

    failed = _payload(jobs, "job-1", status="failed", error_message="late failure")
    assert research_threads.sync_turn_from_job(failed) is False
    assert store.get_turn(turn["turn_id"], OWNER) == settled


def test_cancel_while_queued_settles_once_and_the_worker_late_delivery_is_idempotent(
    store,
) -> None:
    """A queued cancel is terminal in the ledger immediately; the worker's own
    late delivery of the same event must not re-end the turn."""
    jobs = FakeJobs()
    _, turn = _running_turn(store, jobs)
    queued_cancel = _payload(jobs, "job-1", status="cancelled",
                             stage_detail="Cancelled while queued")
    assert research_threads.sync_turn_from_job(queued_cancel) is True
    assert store.get_turn(turn["turn_id"], OWNER)["status"] == "cancelled"
    # The worker thread had not run yet; when it does, it delivers the same
    # terminal event. The turn keeps the first settled state.
    assert research_threads.sync_turn_from_job(queued_cancel) is False
    assert store.get_turn(turn["turn_id"], OWNER)["status"] == "cancelled"


def test_cancel_while_running_keeps_the_turn_active_until_the_job_is_terminal(
    store,
) -> None:
    """A cancellation request mid-run is not a terminal outcome: the turn stays
    active until the job itself reaches a terminal state."""
    jobs = FakeJobs()
    _, turn = _running_turn(store, jobs)
    cancelling = _payload(jobs, "job-1", status="cancelling", cancel_requested=True)
    assert research_threads.sync_turn_from_job(cancelling) is False
    assert store.get_turn(turn["turn_id"], OWNER)["status"] == "running"
    finished = _payload(jobs, "job-1", status="cancelled",
                        stage_detail="RAG job cancelled")
    assert research_threads.sync_turn_from_job(finished) is True
    assert store.get_turn(turn["turn_id"], OWNER)["status"] == "cancelled"


def test_active_conflicts_are_refused_without_touching_the_turn(store) -> None:
    """Concurrent identity changes are refused, never merged."""
    jobs = FakeJobs()
    _, turn = _running_turn(store, jobs)
    # A second job cannot take over a running turn.
    with pytest.raises(ThreadBusy):
        store.bind_job(turn["turn_id"], OWNER, job_id="job-2")
    # A bind prepared for a superseded attempt is refused by its own fence.
    with pytest.raises(ThreadBusy):
        store.bind_job(turn["turn_id"], OWNER, job_id="job-1", expected_attempt=7)
    # A retry cannot start while the attempt is live.
    with pytest.raises(ThreadBusy):
        store.retry_turn(turn["turn_id"], OWNER)
    # A completion fenced to another job ends nothing.
    before = store.get_turn(turn["turn_id"], OWNER)
    assert store.complete_turn(
        turn["turn_id"], OWNER, research_run_id="job-2", response_record_id="resp-2",
        fence=TurnFence(job_id="job-2", attempt=1),
    ) is None
    assert store.get_turn(turn["turn_id"], OWNER) == before
    # A terminal update fenced to another attempt ends nothing.
    assert store.end_turn(
        turn["turn_id"], OWNER, status="failed", error="stale",
        fence=TurnFence(job_id="job-1", attempt=2),
    ) is None
    assert store.get_turn(turn["turn_id"], OWNER) == before


def test_retry_after_restart_settles_the_interrupted_attempt_and_fences_the_old_job(
    tmp_path, monkeypatch,
) -> None:
    """After a restart the interrupted job is terminal in the ledger; the turn
    settles through its own delivery, and the superseded job's late events stay
    out of the new attempt."""
    path = tmp_path / "system.sqlite3"
    thread_store = ResearchThreadStore(path)
    monkeypatch.setattr(research_threads, "thread_store", lambda: thread_store)
    monkeypatch.setattr(research_threads, "notify_changed", lambda: None)
    jobs = FakeJobs()
    thread, turn = _running_turn(thread_store, jobs)

    # What a restart leaves behind: the job failed in the ledger, the turn is
    # still running. A fresh store instance stands in for the restarted
    # process and must read the persisted state back.
    reopened = ResearchThreadStore(path)
    assert reopened.get_turn(turn["turn_id"], OWNER)["status"] == "running"
    jobs.jobs["job-1"]["status"] = "failed"
    jobs.jobs["job-1"]["error_message"] = "Operation interrupted by a DerridAI restart."
    assert research_threads.reconcile_active_turns(jobs, startup=True) == 1
    assert reopened.get_turn(turn["turn_id"], OWNER)["status"] == "failed"

    retried = thread_store.retry_turn(turn["turn_id"], OWNER)
    assert reopened.get_turn(turn["turn_id"], OWNER)["attempt"] == 2
    assert retried["job_id"] is None
    jobs.bind(turn["turn_id"], "job-2")
    assert reopened.get_turn(turn["turn_id"], OWNER)["status"] == "running"

    # The interrupted job's ledger entry is still terminal; a delivery written
    # for it after the retry must not end the running attempt.
    stale = {**jobs.jobs["job-1"], "status": "failed"}
    assert research_threads.sync_turn_from_job(stale) is False
    settled = reopened.get_turn(turn["turn_id"], OWNER)
    assert settled["status"] == "running" and settled["job_id"] == "job-2"


def test_completion_without_a_cache_record_keeps_the_run_identity(store) -> None:
    """A cache miss falls back to the run identity; a duplicate delivery must
    not rewrite it."""
    jobs = FakeJobs()
    _, turn = _running_turn(store, jobs)
    assert research_threads.sync_turn_from_job(
        _payload(jobs, "job-1", status="completed", response_cache={})
    ) is True
    settled = store.get_turn(turn["turn_id"], OWNER)
    assert (settled["status"], settled["research_run_id"],
            settled["response_record_id"]) == ("completed", "job-1", "job-1")
    assert research_threads.sync_turn_from_job(
        _payload(jobs, "job-1", status="completed", response_cache={"record_id": "resp-1"})
    ) is False
    assert store.get_turn(turn["turn_id"], OWNER) == settled


def test_wrong_owner_delivery_never_touches_the_turn(store) -> None:
    """A delivery whose owner does not own the turn is invisible to it."""
    jobs = FakeJobs()
    _, turn = _running_turn(store, jobs)
    bob_thread = store.create_thread("bob")
    bob_turn, _ = store.append_turn(bob_thread["thread_id"], "bob", "Elsewhere?")
    before = store.get_turn(turn["turn_id"], OWNER)
    bob_before = store.get_turn(bob_turn["turn_id"], "bob")

    # The turn belongs to alice; a bob-owned delivery for it is not her turn.
    assert research_threads.sync_turn_from_job(
        {**_payload(jobs, "job-1"), "owner": "bob", "status": "cancelled"}
    ) is False
    # An alice-owned delivery naming bob's turn is not alice's to settle.
    assert research_threads.sync_turn_from_job(
        {"id": "job-1", "owner": OWNER, "turn_id": bob_turn["turn_id"], "status": "cancelled"}
    ) is False
    assert store.get_turn(turn["turn_id"], OWNER) == before
    assert store.get_turn(bob_turn["turn_id"], "bob") == bob_before


def test_retry_and_thread_deletion_never_remove_independent_provenance(tmp_path, monkeypatch) -> None:
    """The turn row is workspace history; the answer artifacts are independent
    scholarly records. Retrying a failed attempt or deleting the thread must
    not take a completed answer's provenance down with them."""
    thread_store = ResearchThreadStore(tmp_path / "threads.sqlite3")
    monkeypatch.setattr(research_threads, "thread_store", lambda: thread_store)
    monkeypatch.setattr(research_threads, "notify_changed", lambda: None)
    repository = SQLiteSystemRepository(tmp_path / "system.sqlite3")
    repository.put_response_memory({
        "response_id": "resp-1", "run_id": "job-1", "owner": OWNER,
        "question": "What is the trace?", "answer": "The trace is never absent.",
    })
    repository.record_response_memory_grade("resp-1", {"overall": 8.0, "grader_model": "judge"})
    # The saved answer artifact stands in for the response cache.
    cache = {"resp-1": {"record_id": "resp-1", "text": "The trace is never absent."}}

    jobs = FakeJobs()
    thread, turn = _running_turn(thread_store, jobs)
    assert research_threads.sync_turn_from_job(
        _payload(jobs, "job-1", status="completed",
                 response_cache={"record_id": "resp-1"})
    ) is True
    assert thread_store.get_turn(turn["turn_id"], OWNER)["response_record_id"] == "resp-1"

    # A second question whose attempt fails and retries: the retried turn
    # starts without answer identities — the identities of attempts that never
    # answered are not the turn's to keep.
    second, _ = thread_store.append_turn(thread["thread_id"], OWNER, "And the supplement?")
    jobs.bind(second["turn_id"], "job-2")
    assert research_threads.sync_turn_from_job(
        _payload(jobs, "job-2", status="failed", error_message="model unavailable")
    ) is True
    thread_store.retry_turn(second["turn_id"], OWNER)
    retried = thread_store.get_turn(second["turn_id"], OWNER)
    assert retried["attempt"] == 2
    assert retried["research_run_id"] is None and retried["response_record_id"] is None

    # The completed answer's artifacts keep their own identity and content,
    # independent of any turn row.
    assert cache["resp-1"]["text"] == "The trace is never absent."
    assert repository.get_response_memory("resp-1", owner=OWNER)["run_id"] == "job-1"

    # Deleting the thread tombstones the conversation; the independent
    # provenance of the completed answer survives it. (Resurrection of
    # legacy-materialized singletons after deletion is covered by
    # test_research_thread_completion.py; production legacy import only
    # offers responses without a thread audit, which this one has.)
    thread_store.delete_thread(thread["thread_id"], OWNER)
    with pytest.raises(ThreadNotFound):
        thread_store.get_turn(turn["turn_id"], OWNER)
    assert thread_store.list_threads(OWNER) == []
    assert cache["resp-1"]["record_id"] == "resp-1"
    row = repository.get_response_memory("resp-1", owner=OWNER)
    assert row["answer"] == "The trace is never absent." and row["run_id"] == "job-1"


def test_job_identity_check_is_the_shared_fence() -> None:
    """job_matches_turn is one rule: identity fields must agree, and an audit
    from another thread or attempt never matches."""
    turn = {"turn_id": "t1", "thread_id": "th1", "job_id": "job-1", "attempt": 2}
    base = {"id": "job-1", "owner": OWNER, "turn_id": "t1"}
    assert job_matches_turn(base, turn, owner=OWNER) is True
    assert job_matches_turn({**base, "id": "job-2"}, turn, owner=OWNER) is False
    assert job_matches_turn({**base, "owner": "bob"}, turn, owner=OWNER) is False
    assert job_matches_turn({**base, "turn_id": "t2"}, turn, owner=OWNER) is False
    assert job_matches_turn(base, turn, owner="bob") is False
    audit = {"thread_id": "th1", "turn_id": "t1", "attempt": 2}
    assert job_matches_turn({**base, "research_thread": audit}, turn, owner=OWNER) is True
    assert job_matches_turn(
        {**base, "research_thread": {**audit, "attempt": 1}}, turn, owner=OWNER
    ) is False
    assert job_matches_turn(
        {**base, "research_thread": {**audit, "thread_id": "th2"}}, turn, owner=OWNER
    ) is False
    # A malformed audit attempt is a mismatch, not a pass (D17 typed checks).
    assert job_matches_turn(
        {**base, "research_thread": {**audit, "attempt": True}}, turn, owner=OWNER
    ) is False