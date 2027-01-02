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
import json
import logging
import re
import threading
import time
from datetime import UTC, datetime
from threading import Thread
from typing import Any

from ..persistence import job_repository

JobPayload = dict[str, Any]
JobPayloadList = list[JobPayload]

# The shared job-failure contract (cELF remediation R34 residual). A failed
# job's persisted surfaces — the job record, its events, exports, and every
# UI projection — carry a bounded coded diagnostic: a stable code, the
# exception type, and the resolved HTTP status. An exception's own text and a
# provider's response body can quote the prompts, source material, evidence,
# or credentials carried by the failed payload, so they never ride those
# surfaces. They are logged bounded, server-side only (this module is the
# single logging point), and they keep driving in-process control flow such
# as retry classification.
_JOB_ERROR_CODE_FAMILY = "job_error"
_STRUCTURED_ERROR_TYPE = "structured_error"
# Code fields are identifiers the UI and operators key on. A caller-supplied
# token must stay a bounded, safe identifier so a payload can never smuggle
# content through the coded shape.
_CODE_TOKEN_LIMIT = 96
_CODE_TOKEN_RE = re.compile(r"[A-Za-z0-9_.:-]+")
# The bound on raw exception text in the server-side log line.
RAW_ERROR_LOG_LIMIT = 2000

logger = logging.getLogger(__name__)


def iso_now() -> str:
    """Return the current UTC timestamp in ISO 8601 form."""
    return datetime.now(UTC).isoformat()


def _bounded_code_token(value: object) -> str | None:
    """Return ``value`` as a bounded, code-safe identifier token, else ``None``."""
    token = str(value or "").strip()
    if not token or len(token) > _CODE_TOKEN_LIMIT or not _CODE_TOKEN_RE.fullmatch(token):
        return None
    return token


def raw_error_text(exc: BaseException) -> str:
    """Return the raw exception text, bounded, for server-side use only.

    The text can quote prompts, source material, or credentials carried by
    the failed payload. It feeds the bounded server-side log line and
    in-process decisions such as retry classification; it must never be
    written to a job payload, event, export, or UI surface.
    """
    text = str(getattr(exc, "message", None) or str(exc) or exc.__class__.__name__)
    return text[:RAW_ERROR_LOG_LIMIT]


def error_details(exc: Exception | dict[str, Any]) -> dict[str, Any]:
    """Normalize upstream and local failures into bounded, coded job-error metadata.

    The returned shape carries the stable code, the exception type, the
    resolved HTTP status, and a summary derived only from those three. Raw
    exception text and provider response bodies never enter it: this function
    logs them bounded, server-side only, while the embedded-status resolution
    below keeps using them in-process exactly as before.

    A dict input may supply ``code`` and ``exception_type`` tokens; anything
    unsafe or oversized falls back to the shared code family. Its raw
    ``message``/``error``/``diagnostic`` content stays server-side like every
    other raw fragment.
    """
    if isinstance(exc, dict):
        raw_message = str(exc.get("message") or exc.get("error") or "")
        status = exc.get("status_code") or exc.get("http_status")
        diagnostic = exc.get("diagnostic")
        exception_type = (
            _bounded_code_token(exc.get("exception_type")) or _STRUCTURED_ERROR_TYPE
        )
        code = (
            _bounded_code_token(exc.get("code"))
            or f"{_JOB_ERROR_CODE_FAMILY}:{exception_type}"
        )
    else:
        response = getattr(exc, "response", None)
        status = (
            getattr(exc, "status_code", None)
            or getattr(exc, "status", None)
            or getattr(response, "status_code", None)
        )
        exception_type = type(exc).__name__
        code = f"{_JOB_ERROR_CODE_FAMILY}:{exception_type}"
        raw_message = str(getattr(exc, "message", None) or str(exc) or exception_type)
        diagnostic = getattr(exc, "diagnostic", None)
        if not diagnostic and response is not None:
            try:
                diagnostic = str(getattr(response, "text", "") or "").strip() or None
            except Exception:
                diagnostic = None

    match = re.search(
        r"(?:returned\s+HTTP|HTTP(?:Error)?\s*[: ]?|status(?:_code)?[=: ]+)([45]\d\d)",
        raw_message,
        re.I,
    )
    if match:
        embedded = int(match.group(1))
        if status is None or int(status) == 502 or embedded != 502:
            status = embedded

    try:
        status = int(status) if status is not None else None
    except (TypeError, ValueError):
        status = None

    message = f"{code} (HTTP {status})" if status is not None else code

    # The single raw-text destination: a bounded server-side log line. What
    # it carries never reaches a job record, event, export, or UI surface.
    excerpt = raw_message[:RAW_ERROR_LOG_LIMIT]
    if diagnostic:
        excerpt = f"{excerpt} | response excerpt: {str(diagnostic)[:RAW_ERROR_LOG_LIMIT]}"
    logger.warning(
        "Job failure coded %s; bounded raw content (server-side only): %s",
        code,
        excerpt,
    )

    return {
        "code": code,
        "exception_type": exception_type,
        "http_status": status,
        "message": message,
    }


def store_job_error(job: JobPayload, exc: Exception) -> dict[str, Any]:
    """Attach bounded, coded fatal-error metadata to a live job payload.

    The persisted fields carry the coded contract only. A raw exception text
    or provider response body is logged bounded by :func:`error_details` and
    never written here, so the job record, its events, its exports, and the
    UI cannot quote the failed payload.
    """
    details = error_details(exc)
    job["fatal_error"] = details["message"]
    job["error_message"] = details["message"]
    job["error_code"] = details["code"]
    job["error_exception_type"] = details["exception_type"]
    job["http_status"] = details["http_status"]
    return details


# Small, text-free fields that describe a job's live state. The realtime plane
# publishes only these; clients fetch full job detail (results, requests,
# evidence, diagnostics) through the owner-scoped REST endpoints.
_REALTIME_SCALAR_KEYS = (
    "id",
    "type",
    "tool",
    "mode",
    "owner",
    "status",
    "stage",
    "total",
    "completed",
    "failed",
    "cancel_requested",
    "created_at",
    "started_at",
    "finished_at",
    "store_name",
    "build_id",
    "dismissed",
)
_REALTIME_TEXT_LIMIT = 240
# Grading details quote the research question; it stays in the owner-scoped REST
# job detail rather than generic progress events.
_REALTIME_DETAIL_EXCLUDED_TOOLS = frozenset({"rag_grade", "rag_grade_batch"})
_REALTIME_ACTIVE_STATUSES = frozenset({"queued", "running", "cancelling"})


def job_realtime_summary(job: JobPayload) -> JobPayload:
    """Bounded live-state summary shared by every manager's realtime feed."""
    summary: JobPayload = {key: job.get(key) for key in _REALTIME_SCALAR_KEYS if key in job}
    detail = job.get("stage_detail")
    # Only live operational detail is published. A finished job's detail can be
    # an upstream error message, which clients read from REST with the rest of
    # the error metadata.
    if (
        detail not in (None, "")
        and job.get("status") in _REALTIME_ACTIVE_STATUSES
        and (job.get("tool") or job.get("mode")) not in _REALTIME_DETAIL_EXCLUDED_TOOLS
    ):
        summary["stage_detail"] = str(detail)[:_REALTIME_TEXT_LIMIT]
    summary["warnings_count"] = len(job.get("warnings") or [])
    summary["has_error"] = bool(job.get("fatal_error") or job.get("error_message") or job.get("error"))
    results = job.get("results")
    if job.get("type") == "llm" and isinstance(results, list):
        summary["pending_result_count"] = sum(
            1 for result in results
            if isinstance(result, dict) and not result.get("error") and result.get("proposal")
        )
    return summary


class PersistentJobStateMixin:
    """Keep active job state resident while SQLite owns historical operation data.

    Active jobs stay in memory for low-latency worker coordination. Finished
    history is durable and loaded on demand instead of being permanently
    deserialized into every manager. The checkpoint loop persists active jobs
    only, so an idle DerridAI process performs no recurring historical-job I/O.
    """

    JOB_TYPE = "operation"
    ACTIVE_STATUSES = frozenset({"queued", "running", "cancelling"})
    # SQLite is the sole owner of full terminal payloads. Realtime continuity
    # needs only the bounded summaries below; GET-by-id reads full historical
    # detail from SQLite on demand. Subclasses may opt into a tiny resident
    # terminal cache, but the application default keeps none.
    RESIDENT_FINISHED_MAX_JOBS = 0
    RESIDENT_FINISHED_MAX_BYTES = 0
    RECENT_TERMINAL_SUMMARY_LIMIT = 32

    _lock: threading.RLock
    _jobs: dict[str, JobPayload]

    def _start_persistent_state(self) -> None:
        persisted = job_repository.load_active(self.JOB_TYPE)
        with self._lock:
            self._jobs = {
                str(job["id"]): copy.deepcopy(job)
                for job in persisted
                if job.get("id")
            }
            self._recent_terminal_summaries: dict[str, JobPayload] = {}
            self._persistence_io_lock = threading.Lock()
            self._persistent_state_started = True

        thread = Thread(
            target=self._persistence_loop,
            daemon=True,
            name=f"derridai-{self.JOB_TYPE}-sqlite-checkpoint",
        )
        self._persistence_thread = thread
        thread.start()

    def _terminal_summaries(self) -> dict[str, JobPayload]:
        """Return the bounded terminal-summary cache, including lightweight test managers."""
        summaries = getattr(self, "_recent_terminal_summaries", None)
        if summaries is not None:
            return summaries
        with self._lock:
            summaries = getattr(self, "_recent_terminal_summaries", None)
            if summaries is None:
                summaries = {}
                self._recent_terminal_summaries = summaries
            return summaries

    def _persistence_lock(self) -> threading.Lock:
        """Return the manager's persistence lock, lazily for lightweight test doubles."""
        lock = getattr(self, "_persistence_io_lock", None)
        if lock is not None:
            return lock
        with self._lock:
            lock = getattr(self, "_persistence_io_lock", None)
            if lock is None:
                lock = threading.Lock()
                self._persistence_io_lock = lock
            return lock

    def _active_snapshots(self) -> JobPayloadList:
        """Copy only live jobs for one durable checkpoint."""
        with self._lock:
            return [
                copy.deepcopy(job)
                for job in self._jobs.values()
                if str(job.get("status") or "") in self.ACTIVE_STATUSES
            ]

    def _checkpoint_active_jobs(self) -> None:
        with self._persistence_lock():
            jobs = self._active_snapshots()
            if jobs:
                job_repository.upsert_many(jobs)

    def _record_checkpoint_failure(self, exc: Exception) -> None:
        """Surface a failed checkpoint on active jobs; the loop retries next tick.

        Persistence is allowed to degrade temporarily, but the failure must
        remain visible. The trail stays bounded like every other warnings
        list: a sustained failure must not grow the durable payload once per
        checkpoint tick.
        """
        detail = f"Durable job checkpoint failed and will be retried: {exc}"
        with self._lock:
            for job in self._jobs.values():
                if str(job.get("status") or "") in self.ACTIVE_STATUSES:
                    warnings = job.setdefault("warnings", [])
                    if detail not in warnings[-3:]:
                        warnings.append(detail)
                    if len(warnings) > 200:
                        del warnings[:-200]

    def _persistence_loop(self) -> None:
        while True:
            time.sleep(1.0)
            try:
                self._checkpoint_active_jobs()
            except Exception as exc:
                self._record_checkpoint_failure(exc)

    def _remember_terminal_summary(self, job: JobPayload) -> None:
        summary = job_realtime_summary(job)
        job_id = str(summary.get("id") or "")
        if not job_id:
            return
        summaries = self._terminal_summaries()
        summaries.pop(job_id, None)
        summaries[job_id] = summary
        while len(summaries) > self.RECENT_TERMINAL_SUMMARY_LIMIT:
            oldest = next(iter(summaries))
            summaries.pop(oldest, None)

    @staticmethod
    def _payload_size(job: JobPayload) -> int:
        return len(
            json.dumps(
                job,
                ensure_ascii=False,
                separators=(",", ":"),
                default=str,
            ).encode()
        )

    def _prune_resident_finished(self) -> None:
        """Evict full terminal payloads; SQLite owns historical job detail."""

        # The normal application policy keeps no full finished jobs resident.
        # Evict directly after the durable write rather than scanning SQLite
        # footprints on every completion merely to prove that zero rows may stay.
        if (
            self.RESIDENT_FINISHED_MAX_JOBS <= 0
            or self.RESIDENT_FINISHED_MAX_BYTES <= 0
        ):
            with self._lock:
                for job_id, job in list(self._jobs.items()):
                    if str(job.get("status") or "") in self.ACTIVE_STATUSES:
                        continue
                    self._remember_terminal_summary(job)
                    self._jobs.pop(job_id, None)
            return

        # Optional subclass policy: keep a strictly bounded amount of recent
        # terminal detail resident. Durable byte sizes avoid serializing large
        # results again solely to decide which entries fit.
        durable_sizes = {
            job_id: size
            for job_id, _created_at, size, _active
            in job_repository.footprints(self.JOB_TYPE)
        }
        with self._lock:
            finished = [
                (job_id, job)
                for job_id, job in self._jobs.items()
                if str(job.get("status") or "") not in self.ACTIVE_STATUSES
            ]
            finished.sort(
                key=lambda item: str(item[1].get("created_at") or ""),
                reverse=True,
            )
            keep: set[str] = set()
            kept_bytes = 0
            for job_id, job in finished:
                size = durable_sizes.get(
                    str(job_id),
                    self.RESIDENT_FINISHED_MAX_BYTES + 1,
                )
                if (
                    len(keep) < self.RESIDENT_FINISHED_MAX_JOBS
                    and kept_bytes + size <= self.RESIDENT_FINISHED_MAX_BYTES
                ):
                    keep.add(job_id)
                    kept_bytes += size
                    continue
                self._remember_terminal_summary(job)
                self._jobs.pop(job_id, None)

    def _persist_job(self, job_id: str) -> None:
        with self._lock:
            job = copy.deepcopy(self._jobs.get(job_id))
        if job is None:
            return
        with self._persistence_lock():
            job_repository.upsert(job)
        if str(job.get("status") or "") not in self.ACTIVE_STATUSES:
            self._prune_resident_finished()

    def _persist_all_jobs(self) -> None:
        with self._lock:
            jobs = [copy.deepcopy(job) for job in self._jobs.values()]
        if jobs:
            with self._persistence_lock():
                job_repository.upsert_many(jobs)
        self._prune_resident_finished()

    def _list_job_records(self) -> JobPayloadList:
        """Merge lightweight durable summaries with newer resident live state."""
        persisted = {
            str(job["id"]): job
            for job in job_repository.load_summaries(self.JOB_TYPE)
            if job.get("id")
        }
        with self._lock:
            for job_id, job in self._jobs.items():
                persisted[str(job_id)] = copy.deepcopy(job)
        return list(persisted.values())

    def _all_job_records(self) -> JobPayloadList:
        """Merge durable history with newer resident live state."""
        persisted = {
            str(job["id"]): job
            for job in job_repository.load(self.JOB_TYPE)
            if job.get("id")
        }
        with self._lock:
            for job_id, job in self._jobs.items():
                persisted[str(job_id)] = copy.deepcopy(job)
        return list(persisted.values())

    def _get_job_record(self, job_id: str) -> JobPayload:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                return copy.deepcopy(job)
        persisted = job_repository.get(job_id, job_type=self.JOB_TYPE)
        if persisted is None:
            raise KeyError(job_id)
        return persisted

    def _load_job_for_mutation(self, job_id: str) -> JobPayload:
        """Rehydrate a historical job only for the duration of a mutation."""
        with self._lock:
            existing = self._jobs.get(job_id)
            if existing is not None:
                return existing
        persisted = job_repository.get(job_id, job_type=self.JOB_TYPE)
        if persisted is None:
            raise KeyError(job_id)
        with self._lock:
            return self._jobs.setdefault(job_id, persisted)

    def _delete_finished_record(self, job_id: str, *, active_error: str) -> None:
        with self._persistence_lock():
            job = self._get_job_record(job_id)
            if str(job.get("status") or "") in self.ACTIVE_STATUSES:
                raise ValueError(active_error)
            with self._lock:
                self._jobs.pop(job_id, None)
                self._terminal_summaries().pop(job_id, None)
            if not job_repository.delete(job_id):
                raise KeyError(job_id)

    def _withdraw_job_record(self, job_id: str) -> None:
        """Delete the durable ledger row of an admission that is rolled back.

        Unlike _delete_finished_record this does not require a terminal
        status: it discards a job that was persisted as active but never
        received an executor task, so no "queued" phantom remains for
        listings, restart hydration, or the checkpoint loop to resurrect.
        Deleting a row that was never written is a safe no-op.
        """
        with self._persistence_lock():
            job_repository.delete(job_id)

    def _clear_finished_records(self) -> int:
        with self._persistence_lock():
            with self._lock:
                finished_ids = [
                    job_id
                    for job_id, job in self._jobs.items()
                    if str(job.get("status") or "") not in self.ACTIVE_STATUSES
                ]
                for job_id in finished_ids:
                    self._jobs.pop(job_id, None)
                    self._terminal_summaries().pop(job_id, None)
            return job_repository.clear_finished(self.JOB_TYPE)

    def _snapshot_finished_records(self) -> JobPayloadList:
        return [
            copy.deepcopy(job)
            for job in self._all_job_records()
            if str(job.get("status") or "") not in self.ACTIVE_STATUSES
        ]

    def realtime_job_summaries(self) -> JobPayloadList:
        """Small live/terminal summaries; full history stays in SQLite."""
        with self._lock:
            summaries = {
                str(job_id): job_realtime_summary(job)
                for job_id, job in self._jobs.items()
            }
            for job_id, summary in self._terminal_summaries().items():
                summaries.setdefault(job_id, copy.deepcopy(summary))
            return list(summaries.values())

    def realtime_job_summary(self, job_id: str) -> JobPayload | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                return job_realtime_summary(job)
            summary = self._terminal_summaries().get(job_id)
            return copy.deepcopy(summary) if summary is not None else None

    def job_footprints(self) -> list[tuple[str, str, int, bool]]:
        """Retention metadata without hydrating every historical payload."""
        footprints: dict[str, tuple[str, str, int, bool]] = {}
        # Lightweight managers used by tests and maintenance tooling may opt out
        # of the durable startup path; in that case their resident state is the
        # complete source of truth and must not be mixed with the global ledger.
        if getattr(self, "_persistent_state_started", False):
            footprints.update({
                job_id: (job_id, created_at, size, active)
                for job_id, created_at, size, active
                in job_repository.footprints(self.JOB_TYPE)
            })
        with self._lock:
            for job_id, job in self._jobs.items():
                footprints[str(job_id)] = (
                    str(job_id),
                    str(job.get("created_at") or ""),
                    self._payload_size(job),
                    str(job.get("status") or "") in self.ACTIVE_STATUSES,
                )
        return list(footprints.values())

    def clear_all(self) -> int:
        """Drop in-memory and durable history without checkpoint resurrection."""
        with self._persistence_lock():
            with self._lock:
                resident_count = len(self._jobs)
                self._jobs.clear()
                self._terminal_summaries().clear()

                provider_active = getattr(self, "_provider_active", None)
                if isinstance(provider_active, dict):
                    provider_active.clear()

                active = getattr(self, "_active", None)
                if isinstance(active, dict):
                    active.clear()

            durable_count = job_repository.clear_type(self.JOB_TYPE)

        return max(durable_count, resident_count)
