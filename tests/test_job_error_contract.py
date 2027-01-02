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

"""Acceptance: the shared job-failure contract is bounded and coded.

Why: R34 coded every job-write surface around a completed answer, but the
generic job-failure contract — ``job_state.error_details`` / ``store_job_error``,
used by every manager — still persisted raw exception text and provider
response bodies into ``fatal_error``/``error_message``/``error_diagnostic``.
Those fields ride the job record the REST projection serves, the job events,
the durable ledger an export restores, and the UI. A provider error can quote
the prompts, source text, evidence, credentials, or sealed values carried by
the failed payload, so none of that material may persist.

How: the coded shape is exercised on both ``error_details`` paths (exception
and dict) and on ``store_job_error``, then a real manager failure is forced at
a real seam (a capture job whose service raises a poisoned error, driven
through the real durable SQLite ledger) with synthetic credentials, source
text, a prompt, and a sealed value planted in the exception message and the
response body. Every surface the contract owns is inspected: the job payload,
the realtime summary, the durable ledger rows, and the capture-store errors.
A subsequent job must progress while the failure stays visibly a failure.
The raw text's one allowed destination — the bounded server-side log — is
asserted with ``caplog``.
"""
from __future__ import annotations

import json
import logging
import threading
from types import SimpleNamespace
from typing import Any

import pytest
from app.jobs import job_state
from app.jobs.job_capture import CaptureJobManager
from app.jobs.job_state import RAW_ERROR_LOG_LIMIT, error_details, store_job_error
from app.persistence import SQLiteJobRepository
from app.source.source_identity import CaptureError, CaptureErrorCode

# Synthetic material planted in forced error messages, mirroring the R34
# acceptance vocabulary. None of it may ever ride a job payload, event,
# export, or UI surface; only the bounded codes may.
SYNTHETIC_CREDENTIAL = "sk-TESTFAKE-credential-000"
SYNTHETIC_SOURCE_TEXT = "Synthetic source passage that must never ride an operational record."
SYNTHETIC_PROMPT = "Synthetic research prompt that must never ride an operational record."
SYNTHETIC_SEALED = "Synthetic sealed reviewer value that must never ride an operational record."
SYNTHETIC_FRAGMENTS = (
    SYNTHETIC_CREDENTIAL,
    SYNTHETIC_SOURCE_TEXT,
    SYNTHETIC_PROMPT,
    SYNTHETIC_SEALED,
)

POISONED_MESSAGE = (
    f"provider rejected the request: api_key={SYNTHETIC_CREDENTIAL}; payload: "
    f"{SYNTHETIC_SOURCE_TEXT} {SYNTHETIC_PROMPT} {SYNTHETIC_SEALED}"
)


def _assert_no_synthetic_content(blob: str) -> None:
    for fragment in SYNTHETIC_FRAGMENTS:
        assert fragment not in blob, (
            f"forced-error content leaked into a persisted surface: {fragment!r}"
        )


def _poisoned_error() -> RuntimeError:
    """A fatal error whose message AND response body carry synthetic material."""
    exc = RuntimeError(POISONED_MESSAGE)
    exc.response = SimpleNamespace(
        text=f"provider body echoing {SYNTHETIC_SOURCE_TEXT} {SYNTHETIC_SEALED}"
    )
    return exc


# --- The exception path ------------------------------------------------------

def test_exception_path_returns_the_coded_shape() -> None:
    """The raw message and response body never enter the returned shape."""
    details = error_details(_poisoned_error())
    assert details == {
        "code": "job_error:RuntimeError",
        "exception_type": "RuntimeError",
        "http_status": None,
        "message": "job_error:RuntimeError",
    }
    _assert_no_synthetic_content(json.dumps(details))


def test_status_resolution_keeps_the_embedded_regex_behavior() -> None:
    """HTTP status resolution is unchanged: attributes, embedded text, 502 override."""
    # No status anywhere: the embedded status in the raw text still resolves.
    assert error_details(RuntimeError("provider returned HTTP 503"))["http_status"] == 503
    # A response object's status is read like an attribute status.
    exc = ConnectionError("upstream failed")
    exc.response = SimpleNamespace(status_code=429)
    assert error_details(exc)["http_status"] == 429
    # The documented 502 override: an embedded real status beats a 502 placeholder.
    placeholder = RuntimeError("HTTP 502 gateway error")
    assert error_details(placeholder)["http_status"] == 502
    # A concrete status is kept unless it is the 502 placeholder.
    concrete = RuntimeError("HTTP 502 error")
    concrete.status_code = 500
    assert error_details(concrete)["http_status"] == 500
    # The coded summary carries the resolved status, derived only from code/status.
    details = error_details(RuntimeError("provider returned HTTP 503"))
    assert details["message"] == "job_error:RuntimeError (HTTP 503)"
    _assert_no_synthetic_content(json.dumps(details))


# --- The dict path -----------------------------------------------------------

def test_dict_path_is_coded_and_bounded() -> None:
    """A structured upstream error normalizes to the same coded shape."""
    details = error_details({
        "message": f"upstream error quoting {SYNTHETIC_PROMPT}",
        "status_code": 429,
        "diagnostic": f"body quoting {SYNTHETIC_SEALED}",
    })
    assert details == {
        "code": "job_error:structured_error",
        "exception_type": "structured_error",
        "http_status": 429,
        "message": "job_error:structured_error (HTTP 429)",
    }
    _assert_no_synthetic_content(json.dumps(details))


def test_dict_path_honors_safe_tokens_and_rejects_unsafe_ones() -> None:
    """Caller-supplied code/type tokens stay bounded identifiers, never content."""
    honored = error_details({
        "code": "capture_error:rate_limited",
        "exception_type": "RateLimitError",
        "message": "slow down",
        "http_status": 429,
    })
    assert honored["code"] == "capture_error:rate_limited"
    assert honored["exception_type"] == "RateLimitError"

    # Whitespace, oversize tokens, and payload fragments cannot ride the code.
    unsafe = error_details({
        "code": f"leak {SYNTHETIC_CREDENTIAL}",
        "exception_type": "x" * 200,
        "message": "boom",
    })
    assert unsafe["code"] == "job_error:structured_error"
    assert unsafe["exception_type"] == "structured_error"
    _assert_no_synthetic_content(json.dumps(unsafe))

    # An empty dict stays sane: no raw content, generic family code.
    empty = error_details({})
    assert empty["code"] == "job_error:structured_error"
    assert empty["http_status"] is None


# --- store_job_error ---------------------------------------------------------

def test_store_job_error_writes_only_the_coded_contract() -> None:
    job: dict[str, Any] = {"id": "j1", "status": "running"}
    details = store_job_error(job, _poisoned_error())
    assert job["fatal_error"] == details["message"] == "job_error:RuntimeError"
    assert job["error_message"] == job["fatal_error"]
    assert job["error_code"] == "job_error:RuntimeError"
    assert job["error_exception_type"] == "RuntimeError"
    assert job["http_status"] is None
    # The raw provider response body has no home in the job payload anymore.
    assert "error_diagnostic" not in job
    _assert_no_synthetic_content(json.dumps(job))


# --- The bounded server-side log ---------------------------------------------

def test_raw_text_reaches_the_server_log_bounded(caplog: pytest.LogCaptureFixture) -> None:
    """The one allowed raw-text destination is the bounded server log."""
    with caplog.at_level(logging.WARNING, logger="app.jobs.job_state"):
        error_details(_poisoned_error())
    logged = caplog.text
    # The raw excerpt is visible server-side (that is its destination)...
    assert SYNTHETIC_CREDENTIAL in logged
    # ...but bounded: a far-overlong tail never reaches the log line.
    long_tail = "A" * (RAW_ERROR_LOG_LIMIT + 500)
    with caplog.at_level(logging.WARNING, logger="app.jobs.job_state"):
        error_details(RuntimeError(f"{SYNTHETIC_CREDENTIAL} {long_tail}"))
    assert SYNTHETIC_CREDENTIAL in caplog.text
    assert long_tail not in caplog.text


# --- End-to-end through a real manager and the durable ledger ----------------

class _RecordingCaptureStore:
    def __init__(self) -> None:
        self.errors: list[dict[str, str]] = []

    def update_capture(
        self,
        capture_id: str,
        *,
        status: str,
        phase: str,
        errors: list[dict[str, str]],
    ) -> None:
        self.errors.extend(errors)


class _PoisonedCaptureService:
    """A capture service whose discovery raises the poisoned fatal error."""

    def __init__(self) -> None:
        self.store = _RecordingCaptureStore()

    def discover(self, capture_id: str, *, cancelled: Any = None, progress: Any = None) -> dict[str, Any]:
        raise _poisoned_error()


class _HealthyCaptureService:
    def __init__(self) -> None:
        self.store = _RecordingCaptureStore()

    def discover(self, capture_id: str, *, cancelled: Any = None, progress: Any = None) -> dict[str, Any]:
        return {"status": "completed", "summary": {"sources": 1}, "progress": {}}


def _capture_manager(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    service: Any,
) -> CaptureJobManager:
    """A capture manager on a real durable ledger, without the startup threads."""
    repository = SQLiteJobRepository(tmp_path / "jobs.sqlite3")
    monkeypatch.setattr(job_state, "job_repository", repository)
    manager = CaptureJobManager.__new__(CaptureJobManager)
    manager.service = service
    manager._lock = threading.RLock()
    manager._jobs = {}
    manager._cancel = {}
    manager._threads = {}
    manager._recent_terminal_summaries = {}
    manager._persistence_io_lock = threading.Lock()
    manager._persistent_state_started = True
    return manager


def _inject_capture_job(manager: CaptureJobManager, job_id: str) -> None:
    with manager._lock:
        manager._jobs[job_id] = {
            "id": job_id,
            "type": "corpus_capture",
            "mode": "discover",
            "capture_id": "cap-1",
            "label": "",
            "status": "queued",
            "owner": "alice",
            "created_at": "2027-01-01T00:00:00+00:00",
            "started_at": None,
            "finished_at": None,
            "stage": "discover",
            "stage_detail": "",
            "completed": 0,
            "total": 0,
            "warnings": [],
            "events": [],
        }
        manager._cancel[job_id] = threading.Event()


def test_fatal_manager_failure_stays_coded_and_a_later_job_progresses(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A forced fatal capture failure leaves only coded diagnostics everywhere,
    and a subsequent job progresses while the failure stays visibly a failure."""
    manager = _capture_manager(tmp_path, monkeypatch, _PoisonedCaptureService())
    failed_id = "capture-contract-failed"
    _inject_capture_job(manager, failed_id)
    manager._run(failed_id)

    # The job payload is what the owner-scoped REST projection serves.
    job = manager.get(failed_id)
    assert job["status"] == "failed"
    assert job["fatal_error"] == job["error_message"] == "job_error:RuntimeError"
    assert job["error_code"] == "job_error:RuntimeError"
    assert job["error_exception_type"] == "RuntimeError"
    assert "error_diagnostic" not in job
    _assert_no_synthetic_content(json.dumps(job, default=str))

    # The capture-store errors entry carries the coded message too.
    assert manager.service.store.errors == [
        {"code": "acquisition_failed", "message": "job_error:RuntimeError"}
    ]
    _assert_no_synthetic_content(json.dumps(manager.service.store.errors))
    # The realtime plane still flags the failure, without any raw content.
    summary = manager.realtime_job_summary(failed_id)
    assert summary is not None
    assert summary["status"] == "failed"
    assert summary["has_error"] is True
    _assert_no_synthetic_content(json.dumps(summary, default=str))

    # The durable ledger (what an export restores) carries only coded content.
    durable = job_state.job_repository.load("corpus_capture")
    assert [item["id"] for item in durable] == [failed_id]
    _assert_no_synthetic_content(json.dumps(durable, default=str))
    assert durable[0]["error_code"] == "job_error:RuntimeError"

    # A subsequent job progresses; the failure stays visibly a failure.
    manager.service = _HealthyCaptureService()
    later_id = "capture-contract-later"
    _inject_capture_job(manager, later_id)
    manager._run(later_id)
    later = manager.get(later_id)
    assert later["status"] == "completed"
    assert later.get("error_code") is None
    settled = manager.get(failed_id)
    assert settled["status"] == "failed"
    assert settled["error_code"] == "job_error:RuntimeError"
    _assert_no_synthetic_content(json.dumps(settled, default=str))


def test_classified_capture_error_keeps_its_controlled_message(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A classified, user-presentable domain failure is not recoded.

    CaptureError copy is controlled by the capture service, so the job keeps
    it verbatim; the coded contract applies to unexpected failures only.
    """

    class ClassifiedCaptureService:
        def __init__(self) -> None:
            self.store = _RecordingCaptureStore()

        def discover(self, capture_id: str, *, cancelled: Any = None, progress: Any = None) -> dict[str, Any]:
            raise CaptureError(
                CaptureErrorCode.PROVIDER_UNAVAILABLE,
                "The provider is temporarily unavailable.",
            )

    manager = _capture_manager(tmp_path, monkeypatch, ClassifiedCaptureService())
    job_id = "capture-contract-classified"
    _inject_capture_job(manager, job_id)
    manager._run(job_id)

    job = manager.get(job_id)
    assert job["status"] == "failed"
    assert job["fatal_error"] == "The provider is temporarily unavailable."
    assert "error_code" not in job