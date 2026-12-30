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

from __future__ import annotations

import copy
import threading

from app.jobs import job_state
from app.jobs.job_state import PersistentJobStateMixin
from app.persistence import SQLiteJobRepository


class FakeJobRepository:
    def __init__(self, jobs):
        self.jobs = {str(job["id"]): copy.deepcopy(job) for job in jobs}
        self.upsert_many_calls = []

    def load_active(self, job_type):
        return [
            copy.deepcopy(job)
            for job in self.jobs.values()
            if job.get("type") == job_type
            and job.get("status") in {"queued", "running", "cancelling"}
        ]

    def load(self, job_type):
        return [
            copy.deepcopy(job)
            for job in self.jobs.values()
            if job.get("type") == job_type
        ]

    def load_summaries(self, job_type):
        rows = [
            copy.deepcopy(job)
            for job in self.jobs.values()
            if job.get("type") == job_type
        ]
        for job in rows:
            for key in ("result", "results", "_resume_dictionary", "_resume_failed_keys"):
                job.pop(key, None)
        return rows

    def get(self, job_id, *, job_type=None):
        job = self.jobs.get(str(job_id))
        if job is None or (job_type is not None and job.get("type") != job_type):
            return None
        return copy.deepcopy(job)

    def upsert(self, job):
        self.jobs[str(job["id"])] = copy.deepcopy(job)

    def upsert_many(self, jobs):
        snapshots = [copy.deepcopy(job) for job in jobs]
        self.upsert_many_calls.append(snapshots)
        for job in snapshots:
            self.jobs[str(job["id"])] = copy.deepcopy(job)

    def footprints(self, job_type):
        out = []
        for job in self.jobs.values():
            if job.get("type") != job_type:
                continue
            size = len(job_state.json.dumps(job, ensure_ascii=False, separators=(",", ":")).encode())
            out.append(
                (
                    str(job["id"]),
                    str(job.get("created_at") or ""),
                    size,
                    str(job.get("status") or "") in {"queued", "running", "cancelling"},
                )
            )
        return out

    def delete(self, job_id):
        return self.jobs.pop(str(job_id), None) is not None

    def clear_finished(self, job_type):
        ids = [
            job_id
            for job_id, job in self.jobs.items()
            if job.get("type") == job_type
            and job.get("status") not in {"queued", "running", "cancelling"}
        ]
        for job_id in ids:
            del self.jobs[job_id]
        return len(ids)

    def replace_finished(self, job_type, jobs):
        # Mirrors the durable repository: drop every finished record of the
        # type, then persist the payload's finished jobs verbatim.
        self.clear_finished(job_type)
        restored = 0
        for job in jobs or []:
            job_id = str(job.get("id") or "").strip()
            if not job_id or job.get("status") in {"queued", "running", "cancelling"}:
                continue
            entry = copy.deepcopy(job)
            entry["type"] = job_type
            self.jobs[job_id] = entry
            restored += 1
        return restored

    def clear_type(self, job_type):
        ids = [job_id for job_id, job in self.jobs.items() if job.get("type") == job_type]
        for job_id in ids:
            del self.jobs[job_id]
        return len(ids)


class Jobs(PersistentJobStateMixin):
    JOB_TYPE = "test"

    def __init__(self):
        self._lock = threading.RLock()
        self._persistence_io_lock = threading.Lock()
        self._jobs = {}

    def _persistence_loop(self):
        # Startup behavior is under test, not the immortal daemon loop.
        return


def _job(job_id, status, *, payload="x", job_type="test"):
    return {
        "id": job_id,
        "type": job_type,
        "status": status,
        "created_at": f"2026-10-06T00:00:0{len(job_id)}+00:00",
        "events": [],
        "payload": payload,
    }


def test_manager_startup_hydrates_only_active_jobs(monkeypatch):
    repository = FakeJobRepository(
        [
            _job("active", "running"),
            _job("finished", "completed", payload="large historical result"),
        ]
    )
    monkeypatch.setattr(job_state, "job_repository", repository)

    manager = Jobs()
    manager._start_persistent_state()

    assert set(manager._jobs) == {"active"}
    assert {job["id"] for job in manager._all_job_records()} == {"active", "finished"}
    assert manager._get_job_record("finished")["payload"] == "large historical result"


def test_checkpoint_writes_only_active_jobs(monkeypatch):
    repository = FakeJobRepository([])
    monkeypatch.setattr(job_state, "job_repository", repository)
    manager = Jobs()
    manager._recent_terminal_summaries = {}
    manager._jobs = {
        "active": _job("active", "running"),
        "finished": _job("finished", "completed", payload="do not rewrite me"),
    }

    manager._checkpoint_active_jobs()

    assert len(repository.upsert_many_calls) == 1
    assert [job["id"] for job in repository.upsert_many_calls[0]] == ["active"]


def test_terminal_job_is_persisted_once_then_evicted_from_full_resident_state(monkeypatch):
    repository = FakeJobRepository([])
    monkeypatch.setattr(job_state, "job_repository", repository)
    manager = Jobs()
    manager._recent_terminal_summaries = {}
    manager._jobs = {
        "done": _job("done", "completed", payload="z" * 1_000_000),
    }

    repository.footprints = lambda _job_type: (_ for _ in ()).throw(
        AssertionError("zero-resident policy must not scan durable footprints")
    )
    manager._persist_job("done")

    assert "done" not in manager._jobs
    assert "done" in manager._recent_terminal_summaries
    assert manager._get_job_record("done")["payload"] == "z" * 1_000_000


def test_clear_finished_uses_durable_count_even_when_history_is_not_resident(monkeypatch):
    repository = FakeJobRepository(
        [
            _job("active", "running"),
            _job("done-a", "completed"),
            _job("done-b", "failed"),
        ]
    )
    monkeypatch.setattr(job_state, "job_repository", repository)
    manager = Jobs()
    manager._recent_terminal_summaries = {}
    manager._jobs = {"active": _job("active", "running")}

    assert manager._clear_finished_records() == 2
    assert set(repository.jobs) == {"active"}
    assert set(manager._jobs) == {"active"}


def test_llm_history_list_uses_compact_sqlite_summaries(monkeypatch):
    from app.jobs.job_llm import LLMJobManager

    repository = FakeJobRepository([])
    monkeypatch.setattr(job_state, "job_repository", repository)

    manager = object.__new__(LLMJobManager)
    manager._lock = threading.RLock()
    manager._persistence_io_lock = threading.Lock()
    manager._recent_terminal_summaries = {}
    manager._jobs = {
        "llm-done": {
            "id": "llm-done",
            "type": "llm",
            "status": "completed",
            "created_at": "2026-10-06T00:00:00+00:00",
            "events": [],
            "total": 2,
            "completed": 2,
            "failed": 1,
            "dismissed": False,
            "results": [
                {
                    "proposal": {
                        "changes": {"speaker": "Derrida", "discourse_role": "assertion"}
                    },
                    "error": None,
                },
                {"proposal": None, "error": {"message": "provider failed"}},
            ],
        }
    }

    manager._persist_job("llm-done")

    assert manager._jobs == {}
    persisted = repository.jobs["llm-done"]
    assert persisted["pending_result_count"] == 1
    assert persisted["pending_change_count"] == 2
    assert persisted["failure_result_count"] == 1

    repository.load = lambda _job_type: (_ for _ in ()).throw(
        AssertionError("list must not hydrate full historical LLM results")
    )
    listed = manager.list()

    assert len(listed) == 1
    assert listed[0]["pending_result_count"] == 1
    assert listed[0]["pending_change_count"] == 2
    assert listed[0]["failure_result_count"] == 1
    assert "results" not in listed[0]


def test_llm_snapshot_preserves_dismissed_jobs_for_backup_and_rollback(monkeypatch):
    """Dismissed jobs must survive into backup and rollback payloads.

    A restore replaces the whole finished-job history with the payload, and
    rollback can only put back what the pre-restore snapshot captured. A
    snapshot that drops dismissed jobs silently destroys the reviewer's
    dismissal record across any restore, successful or failed. The UI list
    keeps hiding dismissed jobs; only the backup/rollback view must be
    complete.
    """
    from app.jobs.job_llm import LLMJobManager

    repository = FakeJobRepository([])
    monkeypatch.setattr(job_state, "job_repository", repository)

    manager = object.__new__(LLMJobManager)
    manager._lock = threading.RLock()
    manager._persistence_io_lock = threading.Lock()
    manager._recent_terminal_summaries = {}
    manager._jobs = {
        "llm-dismissed": {
            "id": "llm-dismissed",
            "type": "llm",
            "status": "completed",
            "created_at": "2026-10-06T00:00:00+00:00",
            "events": [],
            "dismissed": True,
            "results": [],
        },
        "llm-kept": {
            "id": "llm-kept",
            "type": "llm",
            "status": "completed",
            "created_at": "2026-10-06T00:00:01+00:00",
            "events": [],
            "dismissed": False,
            "results": [],
        },
    }
    # One durable write for both jobs: a single _persist_job would prune the
    # other finished job out of residency before it was ever persisted.
    manager._persist_all_jobs()

    snapshot = manager.snapshot()
    assert {job["id"] for job in snapshot} == {"llm-dismissed", "llm-kept"}
    dismissed_entry = next(job for job in snapshot if job["id"] == "llm-dismissed")
    assert dismissed_entry["dismissed"] is True

    # The UI list keeps hiding dismissed jobs.
    listed_ids = {job["id"] for job in manager.list()}
    assert "llm-dismissed" not in listed_ids

    # A restore built from this snapshot keeps the dismissal record.
    manager.restore_snapshot(snapshot)
    assert repository.jobs["llm-dismissed"]["dismissed"] is True


def test_repository_recovery_preserves_restart_resumable_upserts(tmp_path):
    repository = SQLiteJobRepository(tmp_path / "jobs.sqlite3")
    repository.upsert(_job("upsert-running", "running", job_type="upsert"))
    repository.upsert(_job("llm-running", "running", job_type="llm"))

    assert repository.recover_interrupted() == 1
    assert repository.get("upsert-running", job_type="upsert")["status"] == "running"
    llm = repository.get("llm-running", job_type="llm")
    assert llm["status"] == "failed"
    assert "restart" in llm["fatal_error"].lower()


def test_repository_footprints_measure_utf8_bytes_without_deserializing(tmp_path):
    repository = SQLiteJobRepository(tmp_path / "jobs.sqlite3")
    job = _job("unicode", "completed", payload="Derrida — différance")
    repository.upsert(job)

    footprints = repository.footprints("test")

    expected = len(job_state.json.dumps(job, ensure_ascii=False, separators=(",", ":")).encode())
    assert footprints == [("unicode", job["created_at"], expected, False)]


def test_repository_list_summaries_drop_heavy_results(tmp_path):
    repository = SQLiteJobRepository(tmp_path / "jobs.sqlite3")
    job = {
        **_job("rag-finished", "completed", job_type="rag"),
        "result": {"answer": "x" * 100_000},
        "results": [{"proposal": {"changes": {"speaker": "Derrida"}}}],
        "request": {"prompt": "What is différance?"},
        "_resume_dictionary": {"heavy": "y" * 100_000},
        "_resume_failed_keys": ["heavy"],
    }
    repository.upsert(job)

    summaries = repository.load_summaries("rag")

    assert summaries == [
        {
            key: value
            for key, value in job.items()
            if key
            not in {
                "result",
                "results",
                "_resume_dictionary",
                "_resume_failed_keys",
            }
        }
    ]


def test_checkpoint_failure_trail_is_bounded_and_active_only():
    """A sustained checkpoint failure must not bloat the durable payload per tick.

    The failure stays visible on every active job (deduplicated within the
    last three entries), finished jobs are untouched, and the trail is
    bounded like every other warnings list.
    """
    manager = Jobs()
    manager._recent_terminal_summaries = {}
    active = _job("active", "running")
    active["warnings"] = [f"earlier warning {i}" for i in range(250)]
    manager._jobs = {"active": active, "done": _job("done", "completed")}

    manager._record_checkpoint_failure(RuntimeError("disk busy"))
    warnings = manager._jobs["active"]["warnings"]
    assert len(warnings) == 200
    assert warnings[-1] == "Durable job checkpoint failed and will be retried: disk busy"
    assert manager._jobs["done"].get("warnings") is None

    manager._record_checkpoint_failure(RuntimeError("disk busy"))
    assert len(manager._jobs["active"]["warnings"]) == 200

    manager._record_checkpoint_failure(OSError("different"))
    warnings = manager._jobs["active"]["warnings"]
    assert len(warnings) == 200
    assert warnings[-1].endswith("different")
