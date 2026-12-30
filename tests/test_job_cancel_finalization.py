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

"""A queued job cancelled before it holds a capacity slot stays finalized as cancelled.

cancel() on a queued job finalizes it immediately (status, finished_at, event).
The worker's "cancelled while waiting for a provider/Ollama slot" path must not
then re-finalize it with a later finished_at: the durable ledger would carry a
finished_at that contradicts its own cancellation event. The Ollama path in
RAGJobManager already guarded this; these tests pin the same guard on every
remaining slot-wait finalization across the job managers.
"""

from __future__ import annotations

import sys
import threading
import types
from pathlib import Path
from typing import Any

import pytest

try:
    import chromadb  # type: ignore  # noqa: F401
except ModuleNotFoundError:
    sys.modules["chromadb"] = types.SimpleNamespace()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))
from app.concurrency import CapacityCancelled, capacity_coordinator
from app.jobs.job_llm import LLMJobManager
from app.jobs.job_rag import RAGJobManager
from app.jobs.job_tools import LLMToolJobManager
from app.models import (
    LLMJobCreate,
    LLMJobItem,
    LLMToolJobCreate,
    RAGGradeRequest,
    RAGRunRequest,
)

CANCELLED_STAMP = "2026-12-28T00:00:00+00:00"


def _cancelled_queued_job(job_id: str = "j1") -> dict[str, Any]:
    """Resident state after cancel() finalized a queued job."""
    return {
        "id": job_id,
        "status": "cancelled",
        "cancel_requested": True,
        "cancel_requested_at": CANCELLED_STAMP,
        "finished_at": CANCELLED_STAMP,
        "stage_detail": "Cancelled while queued",
        "started_at": None,
        "completed": 0,
        "failed": 0,
        "total": 8,
        "events": [],
        "result": None,
        "owner": None,
    }


class _FakePermit:
    waited_seconds = 0.0
    active_when_acquired = 1
    limit = 1

    def __init__(self) -> None:
        self.releases = 0

    def release(self) -> None:
        self.releases += 1


def _patch_acquire(monkeypatch: pytest.MonkeyPatch, outcomes: list[Any]) -> list[tuple[Any, dict[str, Any]]]:
    """Make capacity_coordinator.acquire return/raise each outcome in order."""
    calls: list[tuple[Any, dict[str, Any]]] = []

    def fake_acquire(*args: Any, **kwargs: Any) -> Any:
        calls.append((args, kwargs))
        outcome = outcomes[len(calls) - 1]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(capacity_coordinator, "acquire", fake_acquire)
    return calls


def _assert_still_finalized(job: dict[str, Any]) -> None:
    assert job["status"] == "cancelled"
    assert job["finished_at"] == CANCELLED_STAMP
    assert job["stage_detail"] == "Cancelled while queued"


def test_rag_provider_slot_cancel_keeps_finalized_stamp(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = RAGJobManager.__new__(RAGJobManager)
    manager._lock = threading.RLock()
    manager._jobs = {"j1": _cancelled_queued_job()}
    manager._threads = {}
    manager._store = None
    monkeypatch.setattr(manager, "_persist_job", lambda job_id: None)
    _patch_acquire(monkeypatch, [CapacityCancelled()])

    manager._run("j1", RAGRunRequest(prompt="q"))

    _assert_still_finalized(manager._jobs["j1"])


def test_llm_provider_slot_cancel_keeps_finalized_stamp(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = LLMJobManager.__new__(LLMJobManager)
    manager._lock = threading.RLock()
    manager._jobs = {"j1": _cancelled_queued_job()}
    monkeypatch.setattr(manager, "_persist_job", lambda job_id: None)
    _patch_acquire(monkeypatch, [CapacityCancelled()])

    body = LLMJobCreate(items=[LLMJobItem(key="k", record={})], fields=["speaker"])
    manager._run("j1", body)

    _assert_still_finalized(manager._jobs["j1"])


def test_llm_ollama_slot_cancel_keeps_finalized_stamp(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = LLMJobManager.__new__(LLMJobManager)
    manager._lock = threading.RLock()
    manager._jobs = {"j1": _cancelled_queued_job()}
    persisted: list[str] = []
    monkeypatch.setattr(manager, "_persist_job", lambda job_id: persisted.append(job_id))
    provider_permit = _FakePermit()
    _patch_acquire(monkeypatch, [provider_permit, CapacityCancelled()])

    body = LLMJobCreate(
        items=[LLMJobItem(key="k", record={})], fields=["speaker"], provider="ollama"
    )
    manager._run("j1", body)

    _assert_still_finalized(manager._jobs["j1"])
    # The provider slot was still released and the terminal state persisted.
    assert provider_permit.releases == 1
    assert persisted == ["j1"]


def test_tools_provider_slot_cancel_keeps_finalized_stamp(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = LLMToolJobManager.__new__(LLMToolJobManager)
    manager._lock = threading.RLock()
    manager._jobs = {"j1": _cancelled_queued_job()}
    monkeypatch.setattr(manager, "_persist_job", lambda job_id: None)
    _patch_acquire(monkeypatch, [CapacityCancelled()])

    body = LLMToolJobCreate(task="rag_grade", grade=RAGGradeRequest(question="q", answer="a"))
    manager._run("j1", body)

    _assert_still_finalized(manager._jobs["j1"])


def test_tools_ollama_slot_cancel_keeps_finalized_stamp(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = LLMToolJobManager.__new__(LLMToolJobManager)
    manager._lock = threading.RLock()
    manager._jobs = {"j1": _cancelled_queued_job()}
    manager._threads = {}
    persisted: list[str] = []
    monkeypatch.setattr(manager, "_persist_job", lambda job_id: persisted.append(job_id))
    provider_permit = _FakePermit()
    _patch_acquire(monkeypatch, [provider_permit, CapacityCancelled()])

    body = LLMToolJobCreate(task="rag_grade", grade=RAGGradeRequest(question="q", answer="a"))
    manager._run("j1", body)

    _assert_still_finalized(manager._jobs["j1"])
    assert provider_permit.releases == 1
    assert persisted == ["j1"]
