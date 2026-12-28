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
How: a lightweight manager (no Chroma, no executor threads) with the durable
spool pointed at a temp directory.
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
from app.job_upsert import UpsertJobManager
from app.models import UpsertJobCreate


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