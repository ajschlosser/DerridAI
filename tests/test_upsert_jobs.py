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

"""Upsert job admission: one active sync, and no phantom jobs after failures.

Why: a queue of huge browser submissions must not retain several corpora in
process memory simultaneously, and a job that fails to queue must never stay
resident as a blocked "queued" job with no spool and no executor task.
How: lightweight managers (no Chroma, no executor threads) with the durable
spool pointed at a temp directory; the admission-footprint suite additionally
runs against a real SQLite ledger on a temp database, because the durable row
written before executor submission is part of the phantom under test.
"""

from __future__ import annotations

import sys
import threading
import types
from pathlib import Path

import pytest

try:
    import chromadb  # type: ignore  # noqa: F401
except ModuleNotFoundError:
    sys.modules["chromadb"] = types.SimpleNamespace()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))
from app.jobs import job_state
from app.jobs.job_upsert import UpsertJobManager
from app.models import UpsertJobCreate
from app.persistence import SQLiteJobRepository


class FakeStore:
    def __init__(self) -> None:
        self.statuses: list[tuple[str, str]] = []

    def set_build_status(self, store_name: str, status: str) -> None:
        self.statuses.append((store_name, status))

    def fail_sync(self, store_name: str, error: str) -> None:
        self.statuses.append((store_name, f"failed:{error}"))


class RecordingExecutor:
    def __init__(self) -> None:
        self.submitted: list[tuple[object, tuple[object, ...]]] = []

    def submit(self, fn: object, *args: object) -> None:
        self.submitted.append((fn, args))


class FailingOnceExecutor(RecordingExecutor):
    """Records submissions but rejects the first one, as a shut-down or
    resource-exhausted executor would."""

    def __init__(self) -> None:
        super().__init__()
        self.fail_next = True

    def submit(self, fn: object, *args: object) -> None:
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("executor unavailable")
        super().submit(fn, *args)


class FailingOnceUpsertProxy:
    """Delegates to the real SQLite ledger but rejects the very first upsert,
    as a full or failing database would. Every other operation — including
    the rollback's durable withdrawal — runs against the real ledger."""

    def __init__(self, inner: SQLiteJobRepository) -> None:
        self._inner = inner
        self.fail_next = True

    def upsert(self, job: dict) -> None:
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("disk unavailable")
        self._inner.upsert(job)

    def __getattr__(self, name: str) -> object:
        return getattr(self._inner, name)


class WithdrawFailureProxy:
    """Writes to the real SQLite ledger but rejects the durable withdrawal,
    so the rollback's ledger cleanup fails while the row exists."""

    def __init__(self, inner: SQLiteJobRepository) -> None:
        self._inner = inner

    def delete(self, job_id: str) -> bool:
        raise RuntimeError("ledger locked")

    def __getattr__(self, name: str) -> object:
        return getattr(self._inner, name)


def _body(label: str) -> UpsertJobCreate:
    return UpsertJobCreate(
        store_name="test-store",
        label=label,
        items=[{"key": "k1", "record": {"record_id": "r1"}}],
    )


def _manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> UpsertJobManager:
    manager = UpsertJobManager.__new__(UpsertJobManager)
    manager._lock = threading.RLock()
    manager._jobs = {}
    manager._executor = RecordingExecutor()
    manager._spool_dir = tmp_path
    manager._store = FakeStore()
    monkeypatch.setattr(manager, "_persist_job", lambda job_id: None)
    return manager


def _real_manager(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    repository: SQLiteJobRepository,
    *,
    executor: RecordingExecutor | None = None,
) -> UpsertJobManager:
    """A manager backed by a REAL SQLite ledger on a temp database.

    The durable ledger is part of the admission footprint under test, so it is
    never stubbed here: persistence, listings, and restart hydration all run
    against the temp database. The checkpoint daemon loop is left unstarted
    (nothing calls _start_persistent_state on this manager); tests that need
    startup hydration opt in explicitly.
    """
    monkeypatch.setattr(job_state, "job_repository", repository)
    manager = UpsertJobManager.__new__(UpsertJobManager)
    manager._lock = threading.RLock()
    manager._jobs = {}
    manager._executor = executor or RecordingExecutor()
    manager._spool_dir = tmp_path / "spool"
    manager._spool_dir.mkdir(parents=True, exist_ok=True)
    manager._store = FakeStore()
    manager._recent_terminal_summaries = {}
    manager._persistence_io_lock = threading.Lock()
    manager._persistent_state_started = True
    return manager


def test_concurrent_creates_cannot_both_be_admitted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The single-sync admission is atomic across the spool-write window.

    The second create runs inside the first create's window between its early
    check and its admission insert. The early check is a fast path only; the
    authoritative re-check at the insert must reject the outer create, so at
    most one sync is ever resident.
    """
    manager = _manager(tmp_path, monkeypatch)
    state = {"intercepted": False}
    real_write_spool = manager._write_spool
    inner_result: list[dict] = []

    def intercepted(job_id: str, body: UpsertJobCreate) -> None:
        if not state["intercepted"]:
            state["intercepted"] = True
            inner_result.append(manager.create(_body("second")))
        real_write_spool(job_id, body)

    monkeypatch.setattr(manager, "_write_spool", intercepted)

    with pytest.raises(ValueError, match="Another vector sync is already active"):
        manager.create(_body("first"))

    assert len(manager._jobs) == 1
    job = next(iter(manager._jobs.values()))
    assert job["label"] == "second"
    assert len(inner_result) == 1 and inner_result[0]["label"] == "second"
    assert len(manager._executor.submitted) == 1
    # The rejected create cleaned up its own spool; only the winner remains.
    assert [path.name for path in tmp_path.iterdir()] == [f"{job['id']}.json"]


def test_queue_failure_leaves_no_phantom_active_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A job that fails to queue is removed everywhere it was admitted.

    Leaving it resident (or durable) as "queued" with no spool and no executor
    task would block every later sync as a phantom.
    """
    manager = _manager(tmp_path, monkeypatch)

    def broken_submit(fn: object, *args: object) -> None:
        raise RuntimeError("executor unavailable")

    monkeypatch.setattr(manager._executor, "submit", broken_submit)

    with pytest.raises(RuntimeError, match="executor unavailable"):
        manager.create(_body("first"))

    assert manager._jobs == {}
    assert list(tmp_path.iterdir()) == []
    assert manager._store.statuses == [
        ("test-store", "queued"),
        ("test-store", "failed:Vector build could not be queued."),
    ]


def test_submit_failure_leaves_no_durable_phantom(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An executor-submission failure must withdraw the whole admission.

    The durable ledger row is written before the executor task is scheduled.
    If scheduling fails, a persisted "queued" row with no spool and no
    executor task would resurface in every listing and hold the single-sync
    admission slot across a restart. The ledger here is a real SQLite
    database on a temp path — the phantom assertion is only meaningful
    against real persistence.
    """
    repository = SQLiteJobRepository(tmp_path / "jobs.sqlite3")
    manager = _real_manager(tmp_path, monkeypatch, repository, executor=FailingOnceExecutor())

    with pytest.raises(RuntimeError, match="executor unavailable"):
        manager.create(_body("first"))

    # No active durable job remains behind the failed admission.
    assert repository.load_active("upsert") == []
    # Resident state and spool are clean.
    assert manager._jobs == {}
    assert list((tmp_path / "spool").iterdir()) == []
    # The listing returns no phantom.
    assert manager.list() == []
    # A freshly constructed manager does not resurrect it.
    fresh = _real_manager(tmp_path, monkeypatch, repository)
    fresh._persistence_loop = lambda: None  # startup hydration is under test, not the daemon loop.
    fresh._start_persistent_state()
    assert fresh._jobs == {}
    assert fresh._active_job() is None
    # A later sync is admitted, queued, and durably recorded.
    later = manager.create(_body("later"))
    assert later["label"] == "later"
    assert later["status"] == "queued"
    assert [item["id"] for item in repository.load_active("upsert")] == [later["id"]]
    assert [path.name for path in (tmp_path / "spool").iterdir()] == [f"{later['id']}.json"]


def test_persistence_failure_withdraws_without_a_durable_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failure at the durable-write step leaves no row to withdraw.

    The ledger stays real SQLite; only the very first upsert fails, as a full
    or failing database would. The rollback must not crash withdrawing a row
    that was never written, and the original error must still surface.
    """
    repository = SQLiteJobRepository(tmp_path / "jobs.sqlite3")
    manager = _real_manager(tmp_path, monkeypatch, repository)
    monkeypatch.setattr(job_state, "job_repository", FailingOnceUpsertProxy(repository))

    with pytest.raises(RuntimeError, match="disk unavailable"):
        manager.create(_body("first"))

    assert manager._jobs == {}
    assert list((tmp_path / "spool").iterdir()) == []
    assert repository.load_active("upsert") == []
    assert manager.list() == []
    assert manager._store.statuses == [
        ("test-store", "queued"),
        ("test-store", "failed:Vector build could not be queued."),
    ]


def test_rollback_reports_every_cleanup_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both rollback steps always run, and every failure is surfaced together.

    If the durable withdrawal and the collection failure status both fail,
    neither may be skipped and the reported error must name both causes. The
    un-withdrawable row remains in the ledger — loudly reported, never
    silently "fixed".
    """
    repository = SQLiteJobRepository(tmp_path / "jobs.sqlite3")
    manager = _real_manager(tmp_path, monkeypatch, repository, executor=FailingOnceExecutor())
    monkeypatch.setattr(job_state, "job_repository", WithdrawFailureProxy(repository))

    def broken_fail_sync(store_name: str, error: str) -> None:
        raise RuntimeError("collection store offline")

    monkeypatch.setattr(manager._store, "fail_sync", broken_fail_sync)

    with pytest.raises(RuntimeError) as excinfo:
        manager.create(_body("first"))

    message = str(excinfo.value)
    assert "executor unavailable" in message
    assert "durable job record could not be withdrawn (ledger locked)" in message
    assert "collection failure status could not be persisted (collection store offline)" in message
    # Both cleanup steps ran: resident state and spool are cleared regardless.
    assert manager._jobs == {}
    assert list((tmp_path / "spool").iterdir()) == []
    # The failed withdrawal left the row in place; the error above is the report.
    assert [item["id"] for item in repository.load_active("upsert")] != []


def test_successful_admission_is_durable_and_listed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The happy path still admits, persists, spools, and lists one job."""
    repository = SQLiteJobRepository(tmp_path / "jobs.sqlite3")
    manager = _real_manager(tmp_path, monkeypatch, repository)

    job = manager.create(_body("first"))
    job_id = str(job["id"])

    assert job["status"] == "queued"
    assert [item["id"] for item in repository.load_active("upsert")] == [job_id]
    assert [item["id"] for item in manager.list()] == [job_id]
    assert [path.name for path in (tmp_path / "spool").iterdir()] == [f"{job_id}.json"]
    # The durable row is a real queued job, hydrated identically by a restart.
    fresh = _real_manager(tmp_path, monkeypatch, repository)
    fresh._persistence_loop = lambda: None
    fresh._start_persistent_state()
    assert [item["id"] for item in fresh._jobs.values()] == [job_id]
    assert fresh._active_job() is not None


def test_concurrent_creates_admit_exactly_one_with_real_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The single-sync admission stays atomic with the real ledger underneath.

    The inner create runs inside the outer create's window between its early
    check and its authoritative re-check; exactly one create may win, and the
    durable ledger must mirror the resident state (one active row, one spool).
    """
    repository = SQLiteJobRepository(tmp_path / "jobs.sqlite3")
    manager = _real_manager(tmp_path, monkeypatch, repository)
    state = {"intercepted": False}
    real_write_spool = manager._write_spool
    inner_result: list[dict] = []

    def intercepted(job_id: str, body: UpsertJobCreate) -> None:
        if not state["intercepted"]:
            state["intercepted"] = True
            inner_result.append(manager.create(_body("second")))
        real_write_spool(job_id, body)

    monkeypatch.setattr(manager, "_write_spool", intercepted)

    with pytest.raises(ValueError, match="Another vector sync is already active"):
        manager.create(_body("first"))

    assert len(manager._jobs) == 1
    job = next(iter(manager._jobs.values()))
    assert job["label"] == "second"
    assert len(inner_result) == 1 and inner_result[0]["label"] == "second"
    assert len(manager._executor.submitted) == 1
    # The durable ledger mirrors the resident state: exactly the winner.
    assert [item["id"] for item in repository.load_active("upsert")] == [job["id"]]
    # The rejected create cleaned up its own spool; only the winner remains.
    assert [path.name for path in (tmp_path / "spool").iterdir()] == [f"{job['id']}.json"]