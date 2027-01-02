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

"""R28 reproduction: terminal updates must be fenced to the attempt that owns the turn.

Why: a late terminal callback from a superseded attempt (for example, job J1's
cancellation delivered after retry job J2 started) currently rewrites the turn
that belongs to the newer attempt. The turn store's ``complete_turn`` has no
status/identity guard and ``end_turn`` guards only against ``completed``, so a
stale callback can end a running attempt (probe P30), or replace a newer run's
identities with an older attempt's (probe P31, REP-ID-003), and the next turn's
advisory context then serves one attempt's answer text under another attempt's
run ID with no warning (REP-ID-005).

How: the real SQLite thread store, the real ``research_threads.start_run`` /
``reconcile_active_turns`` / ``sync_turn_from_job`` and the real
``select_thread_context``. A dict stands in for RAGJobManager (the boundary
documented in tests/test_research_turn_reconciliation.py); its ``create`` binds
the turn exactly as ``RAGJobManager.create`` does. Callback payloads are shaped
by the real ``RAGJobManager._copy``. Every step is an explicit call in a fixed
order — no threads, sleeps, or timing races.

The audit's narrated P31 state (turn completed under J3 while J2's job was never
terminal) is only reachable through the P30 defect itself, so the fence tests
below isolate the store contract with a lifecycle every remediation can reach:
each attempt ends through its own fenced callback, and the stale delivery is a
replayed terminal event for a superseded attempt — the synthetic-event method
the audit's own probe used.

These tests assert the post-remediation contract and therefore FAIL at the
remediation baseline; they are marked ``xfail(strict=True)`` so that the
remediation turning one green is noticed (an unexpected pass fails the run).
When W8 lands the fence, remove these markers — do not weaken the assertions.
"""
from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

import pytest

sys.modules.setdefault("chromadb", types.SimpleNamespace())
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app.research import research_threads  # noqa: E402
from app.research.research_context import select_thread_context  # noqa: E402
from app.research.research_thread_store import ResearchThreadStore  # noqa: E402

pytestmark = pytest.mark.xfail(
    reason="R28/R31 remediation pending — see .local/DerridAI_cELF_Remediation_Task.md",
    strict=True,
)

OWNER = "alice"
QUESTION = "Synthetic question one?"


class FakeJobs:
    """Dict standing in for RAGJobManager; binds like RAGJobManager.create.

    ``create`` binds the turn before the worker could possibly finish, matching
    ``RAGJobManager.create``'s contract (api/app/jobs/job_rag.py). Job outcomes
    are updated by the test to represent what the manager's bookkeeping would
    leave behind; the terminal callbacks below are what the manager's ``finally``
    block delivers (api/app/jobs/job_rag.py, ``sync_turn_from_job`` call).
    """

    def __init__(self) -> None:
        self.jobs: dict[str, dict[str, Any]] = {}
        self.order: list[str] = []

    def create(self, body, *, owner=None, turn_id=None):
        job_id = f"job-{len(self.order) + 1}"
        if turn_id:
            research_threads.bind_job(turn_id, owner or "", job_id)
        job = {
            "id": job_id,
            "owner": owner,
            "turn_id": turn_id,
            "status": "queued",
            "prompt": body.prompt,
            "result": None,
            "events": [],
        }
        self.jobs[job_id] = job
        self.order.append(job_id)
        return dict(job)

    def get(self, job_id):
        return dict(self.jobs[job_id])  # KeyError when unknown, like the real manager


@pytest.fixture()
def store(tmp_path, monkeypatch) -> ResearchThreadStore:
    thread_store = ResearchThreadStore(tmp_path / "system.sqlite3")
    monkeypatch.setattr(research_threads, "thread_store", lambda: thread_store)
    monkeypatch.setattr(research_threads, "notify_changed", lambda: None)
    return thread_store


def _finished_callback(job: dict[str, Any], **updates: Any) -> dict[str, Any]:
    """The payload a worker's ``finally`` block delivers, shaped by real code.

    ``RAGJobManager._run`` copies the resident job without its result before
    calling ``research_threads.sync_turn_from_job``; use the manager's own copy
    so the callback shape is production-accurate.
    """
    from app.jobs.job_rag import RAGJobManager

    return RAGJobManager._copy({**job, **updates}, include_result=False)


def _start(store: ResearchThreadStore, jobs: FakeJobs, question: str = QUESTION,
           **kwargs) -> dict[str, Any]:
    from app.models import RAGRunRequest

    return research_threads.start_run(jobs, RAGRunRequest(prompt=question),
                                      owner=OWNER, **kwargs)


def _end_attempt(store: ResearchThreadStore, jobs: FakeJobs, job_id: str,
                 status: str, **extra: Any) -> None:
    """Deliver one attempt's own terminal callback (fenced under any remedy)."""
    jobs.jobs[job_id].update(status=status, **extra)
    research_threads.sync_turn_from_job(_finished_callback(jobs.jobs[job_id]))


def _complete_three_attempts(store: ResearchThreadStore, jobs: FakeJobs) -> dict[str, Any]:
    """Drive one turn through three attempts, each ended by its own callback.

    Attempts 1 and 2 are cancelled; attempt 3 (job-3) completes. Every step is a
    legitimate terminal delivery for the attempt that owns the turn at that
    moment, so the sequence is valid before and after remediation. Returns the
    identities the turn must carry once job-3's completion has landed.
    """
    first = _start(store, jobs)
    turn_id, thread_id = first["turn_id"], first["thread_id"]
    _end_attempt(store, jobs, "job-1", "cancelled", stage_detail="RAG job cancelled")
    assert store.get_turn(turn_id, OWNER)["status"] == "cancelled"

    second = _start(store, jobs, retry_turn_id=turn_id)
    assert second["id"] == "job-2"
    _end_attempt(store, jobs, "job-2", "cancelled", stage_detail="RAG job cancelled")
    assert store.get_turn(turn_id, OWNER)["status"] == "cancelled"

    third = _start(store, jobs, retry_turn_id=turn_id)
    assert third["id"] == "job-3"
    assert store.get_turn(turn_id, OWNER)["attempt"] == 3
    _end_attempt(store, jobs, "job-3", "completed",
                 result={"answer": "Answer produced by job three.",
                         "query_metadata": {}},
                 response_cache={"record_id": "resp-3"},
                 stage_detail="RAG pipeline complete")
    return {"turn_id": turn_id, "thread_id": thread_id}


def _deliver_stale_job_two_success(store: ResearchThreadStore,
                                   jobs: FakeJobs, turn_id: str) -> None:
    """Replay job-2's terminal event after attempt 3 superseded it.

    The audit's narrated production path reaches this state through the P30
    defect (the turn wrongly cancelled while J2's job kept running, so J2 could
    finish late and complete). Its own probe used synthetic events for the same
    delivery; the store contract under test is identical: a terminal update for
    a superseded attempt must be fenced by owner/thread/turn/attempt/job.
    """
    jobs.jobs["job-2"].update(
        status="completed",
        result={"answer": "Answer produced by job two.", "query_metadata": {}},
        response_cache={"record_id": "resp-2"},
        stage_detail="RAG pipeline complete",
    )
    research_threads.sync_turn_from_job(_finished_callback(jobs.jobs["job-2"]))


def test_late_cancellation_from_superseded_attempt_must_not_end_the_active_attempt(
    store: ResearchThreadStore,
) -> None:
    """Probe P30: poll terminal J1, retry J2, then deliver J1's cancellation.

    Contract: the terminal update is conditional on the active owner/thread/turn/
    attempt/job, so J2 must remain the turn's active, running attempt. Baseline:
    ``end_turn`` checks only the turn's status, so J1's stale cancellation marks
    the running attempt-2 turn cancelled while J2 is still live.
    """
    jobs = FakeJobs()
    first = _start(store, jobs)
    turn_id = first["turn_id"]

    # J1's job record is terminal (cancelled) but its worker callback has not
    # landed; reconciliation polls the ledger and settles the turn.
    jobs.jobs["job-1"]["status"] = "cancelled"
    assert research_threads.reconcile_active_turns(jobs) == 1
    assert store.get_turn(turn_id, OWNER)["status"] == "cancelled"

    second = _start(store, jobs, retry_turn_id=turn_id)
    assert second["id"] == "job-2"
    assert store.get_turn(turn_id, OWNER)["status"] == "running"

    # Deliver J1's cancellation late — after retry J2 has started.
    research_threads.sync_turn_from_job(_finished_callback(
        jobs.jobs["job-1"], status="cancelled", stage_detail="RAG job cancelled"))

    settled = store.get_turn(turn_id, OWNER)
    assert settled["status"] == "running", (
        "J1's late cancellation ended the running attempt J2 "
        f"(turn status={settled['status']!r}, job_id={settled['job_id']!r}); "
        "terminal updates must be fenced to the attempt that owns the turn"
    )
    assert settled["job_id"] == "job-2"


def test_stale_success_after_newer_completion_must_not_replace_run_identity(
    store: ResearchThreadStore,
) -> None:
    """Probe P31: complete J3, then deliver a stale J2 success.

    Contract: J3's run ID and response record must survive on disk; a terminal
    update from a superseded attempt cannot rewrite identities the newer attempt
    already owns (REP-ID-003: an answer labelled with the wrong run). Baseline:
    ``complete_turn`` has no guard, so the stale J2 delivery replaces J3's run
    ID and response record.
    """
    jobs = FakeJobs()
    identities = _complete_three_attempts(store, jobs)
    turn_id = identities["turn_id"]

    completed = store.get_turn(turn_id, OWNER)
    assert (completed["status"], completed["research_run_id"],
            completed["response_record_id"]) == ("completed", "job-3", "resp-3")

    _deliver_stale_job_two_success(store, jobs, turn_id)

    after = store.get_turn(turn_id, OWNER)
    assert (after["status"], after["research_run_id"],
            after["response_record_id"]) == ("completed", "job-3", "resp-3"), (
        "a stale J2 success replaced J3's identities "
        f"(run={after['research_run_id']!r}, record={after['response_record_id']!r}); "
        "the saved turn must keep the identities of the attempt that owns it"
    )


def test_next_turn_context_never_serves_mixed_attempt_identity(
    store: ResearchThreadStore,
) -> None:
    """REP-ID-005: the live context lookup must not mix two attempts' identities.

    Contract: the advisory context served to the next turn keeps one attempt's
    identity — the answer text and the run ID must agree. Baseline: after the
    stale J2 delivery the turn carries J3's job with J2's run ID, and
    ``select_thread_context`` serves J3's answer text labelled with J2's run ID,
    silently. (The saved-response recovery path is stricter, but it does not
    protect this live lookup.)
    """
    jobs = FakeJobs()
    identities = _complete_three_attempts(store, jobs)
    turn_id, thread_id = identities["turn_id"], identities["thread_id"]

    _deliver_stale_job_two_success(store, jobs, turn_id)

    nxt = _start(store, jobs, "Synthetic question two?", thread_id=thread_id)
    packet = select_thread_context(store, nxt["turn_id"], OWNER, jobs.get)
    assistants = [item for item in packet.items if item.role == "assistant"]
    assert assistants, "the completed prior turn must contribute its answer"
    served = assistants[0]
    assert served.text == "Answer produced by job three."
    assert served.response_id == "job-3", (
        "the context served J3's answer text under J2's run ID "
        f"(response_id={served.response_id!r}, warnings={packet.warnings!r}); "
        "served text and run identity must agree"
    )
