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
import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from ..concurrency import (
    CapacityCancelled,
    CapacityPermit,
    capacity_coordinator,
    provider_capacity_key,
    provider_limit,
)
from ..config import settings
from ..llm import TouchupFailure, propose_touchup
from ..models import LLMJobCreate
from ..persistence import job_repository
from .job_state import (
    RAW_ERROR_LOG_LIMIT,
    JobPayloadList,
    PersistentJobStateMixin,
    iso_now,
    store_job_error,
)

logger = logging.getLogger(__name__)


class LLMJobManager(PersistentJobStateMixin):
    JOB_TYPE = "llm"
    def __init__(self, max_workers: int = 64) -> None:
        self._jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._executor = ThreadPoolExecutor(
            max_workers=max(4, min(64, int(max_workers))),
            thread_name_prefix="derridai-llm",
        )
        self._start_persistent_state()

    def create(self, body: LLMJobCreate, *, owner: str | None = None) -> dict[str, Any]:
        job_id = str(uuid.uuid4())
        request_summary = {
            "mode": body.mode,
            "owner": owner,
            "provider": body.provider,
            "model": body.model,
            "base_url": body.base_url,
            "provider_profile_id": body.provider_profile_id,
            "max_concurrent_requests": body.max_concurrent_requests,
            "fields": list(body.fields),
            "instructions": body.instructions,
            "generation": (
                body.ollama.model_dump(exclude_none=True)
                if body.ollama is not None
                else {}
            ),
            "records": [
                {
                    "key": item.key,
                    "record_id": item.record.get("record_id"),
                    "work": item.record.get("work"),
                    "pages": [
                        item.record.get("page_start"),
                        item.record.get("page_end"),
                    ],
                }
                for item in body.items
            ],
        }
        job = {
            "id": job_id,
            "type": "llm",
            "mode": body.mode,
            "owner": owner,
            "provider": body.provider,
            "model": body.model,
            "provider_profile_id": body.provider_profile_id,
            "max_concurrent_requests": body.max_concurrent_requests,
            "fields": list(body.fields),
            "status": "queued",
            "created_at": iso_now(),
            "started_at": None,
            "finished_at": None,
            "total": len(body.items),
            "completed": 0,
            "failed": 0,
            "cancel_requested": False,
            "cancel_requested_at": None,
            "current_record_id": None,
            "request": request_summary,
            "events": [{
                "timestamp": iso_now(),
                "stage": "queued",
                "detail": f"{len(body.items)} records queued",
            }],
            "results": [],
            "accepted_results": 0,
            "accepted_fields": 0,
            "rejected_results": 0,
            "rejected_fields": 0,
            "resolution_state": "pending",
            "dismissed": False,
            "last_resolution_at": None,
        }
        # LLM jobs are intentionally not spooled to disk: request bodies may
        # contain provider API keys. Provider-specific concurrency gates below
        # already bound parallel work safely, so keep the sensitive request only
        # in the executor closure for the lifetime of the job. Persisted job
        # state contains the redacted request summary, never credentials.
        with self._lock:
            self._jobs[job_id] = job
        self._persist_job(job_id)
        self._executor.submit(self._run, job_id, body)
        return self.get(job_id)

    @staticmethod
    def _provider_key(body: LLMJobCreate) -> str:
        return provider_capacity_key(
            provider_profile_id=body.provider_profile_id,
            provider=body.provider,
            base_url=body.base_url,
            model=body.model,
        )

    def _acquire_provider_slot(self, job_id: str, body: LLMJobCreate) -> CapacityPermit | None:
        key = self._provider_key(body)
        limit = provider_limit(body.max_concurrent_requests, default=1, maximum=64)

        def cancelled() -> bool:
            with self._lock:
                return bool(self._jobs.get(job_id, {}).get("cancel_requested"))

        def waiting(snapshot) -> None:  # noqa: ANN001 - small operational callback
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job["status"] = "queued"
                    job["stage_detail"] = (
                        f"Waiting for provider slot "
                        f"({snapshot.active}/{snapshot.limit} active)"
                    )

        try:
            return capacity_coordinator.acquire(
                "provider_generation",
                key,
                limit,
                cancelled=cancelled,
                on_wait=waiting,
            )
        except CapacityCancelled:
            return None

    def _run(self, job_id: str, body: LLMJobCreate) -> None:
        provider_permit = self._acquire_provider_slot(job_id, body)
        if provider_permit is None:
            with self._lock:
                job = self._jobs[job_id]
                # A cancel() on a queued job already finalized it; keep that
                # stamp instead of overwriting it with a later one.
                if not job["finished_at"]:
                    job["status"] = "cancelled"
                    job["finished_at"] = iso_now()
            self._persist_job(job_id)
            return

        ollama_permit: CapacityPermit | None = None
        try:
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job.setdefault("scheduling", {})["provider_wait_ms"] = int(
                        round(provider_permit.waited_seconds * 1000)
                    )
                    job["scheduling"]["active_when_started"] = provider_permit.active_when_acquired
                    job["scheduling"]["limit"] = provider_permit.limit

            if body.provider == "ollama":
                ollama_limit = capacity_coordinator.configured_limit(
                    "ollama_runtime",
                    "global",
                    fallback=max(1, int(settings.rag_ollama_max_concurrent)),
                )

                def cancelled() -> bool:
                    return self._is_cancel_requested(job_id)

                def waiting(snapshot) -> None:  # noqa: ANN001 - operational callback
                    with self._lock:
                        job = self._jobs.get(job_id)
                        if job is not None:
                            job["stage_detail"] = (
                                f"Waiting for Ollama slot "
                                f"({snapshot.active}/{snapshot.limit} active)"
                            )

                try:
                    ollama_permit = capacity_coordinator.acquire(
                        "ollama_runtime",
                        "global",
                        ollama_limit,
                        cancelled=cancelled,
                        on_wait=waiting,
                    )
                except CapacityCancelled:
                    with self._lock:
                        job = self._jobs[job_id]
                        # A cancel() on a queued job already finalized it;
                        # keep that stamp instead of overwriting it.
                        if not job["finished_at"]:
                            job["status"] = "cancelled"
                            job["finished_at"] = iso_now()
                    return
                with self._lock:
                    job = self._jobs.get(job_id)
                    if job is not None:
                        job.setdefault("scheduling", {})["ollama_wait_ms"] = int(
                            round(ollama_permit.waited_seconds * 1000)
                        )
                        job["scheduling"]["ollama_active_when_started"] = (
                            ollama_permit.active_when_acquired
                        )
                        job["scheduling"]["ollama_limit"] = ollama_permit.limit

            self._run_with_provider_slot(job_id, body)
        finally:
            if ollama_permit is not None:
                ollama_permit.release()
            provider_permit.release()
            self._persist_job(job_id)

    def _run_with_provider_slot(self, job_id: str, body: LLMJobCreate) -> None:
        with self._lock:
            job = self._jobs[job_id]
            if job["cancel_requested"] or job["status"] == "cancelled":
                if not job["finished_at"]:
                    job["status"] = "cancelled"
                    job["finished_at"] = iso_now()
                    job["events"].append({
                        "timestamp": job["finished_at"],
                        "stage": "cancelled",
                        "detail": "Cancelled before execution began",
                    })
                return
            job["status"] = "running"
            job["started_at"] = iso_now()
            job["events"].append({
                "timestamp": job["started_at"],
                "stage": "running",
                "detail": "Background LLM review started",
            })

        try:
            for item in body.items:
                with self._lock:
                    job = self._jobs[job_id]
                    if job["cancel_requested"]:
                        job["status"] = "cancelled"
                        break

                with self._lock:
                    job = self._jobs[job_id]
                    job["current_record_id"] = item.record.get("record_id")
                    job["events"].append({
                        "timestamp": iso_now(),
                        "stage": "reviewing",
                        "detail": str(item.record.get("record_id") or item.key),
                    })

                result: dict[str, Any] = {
                    "key": item.key,
                    "fingerprint": item.fingerprint,
                    "record_id": item.record.get("record_id"),
                    "proposal": None,
                    "error": None,
                    "completed_at": None,
                }
                try:
                    result["proposal"] = propose_touchup(
                        item.record,
                        body.fields,
                        body.instructions,
                        body.model,
                        body.ollama,
                        provider=body.provider,
                        base_url=body.base_url,
                        api_key=body.api_key,
                        cancelled=lambda: self._is_cancel_requested(job_id),
                    )
                except InterruptedError:
                    with self._lock:
                        job = self._jobs[job_id]
                        job["status"] = "cancelled"
                        job["events"].append({
                            "timestamp": iso_now(),
                            "stage": "cancelled",
                            "detail": "Current model request was interrupted by cancellation.",
                        })
                    break
                except TouchupFailure as exc:
                    # The model-response excerpt can echo record content, so it
                    # is logged bounded server-side only; the persisted
                    # diagnostic stays a bounded code (shared job-failure
                    # contract). The message itself is controlled copy.
                    diagnostic_code = f"touchup_response_{exc.kind or 'invalid'}"
                    logger.warning(
                        "LLM review record failed [%s]: %s",
                        diagnostic_code,
                        str(exc.diagnostic or "")[:RAW_ERROR_LOG_LIMIT],
                    )
                    result["error"] = {
                        "status_code": exc.status_code,
                        "message": exc.message,
                        "diagnostic": diagnostic_code,
                    }
                except Exception as exc:
                    logger.warning(
                        "LLM review record failed [%s]: %s",
                        type(exc).__name__,
                        str(exc)[:RAW_ERROR_LOG_LIMIT],
                    )
                    result["error"] = {
                        "status_code": 500,
                        "message": "Unexpected LLM job failure.",
                        "diagnostic": f"job_error:{type(exc).__name__}",
                    }

                result["completed_at"] = iso_now()
                with self._lock:
                    job = self._jobs[job_id]
                    job["results"].append(result)
                    job["completed"] += 1
                    if result["error"]:
                        job["failed"] += 1
                    job["events"].append({
                        "timestamp": iso_now(),
                        "stage": "record_complete",
                        "detail": (
                            f"{result['record_id'] or item.key}: failed"
                            if result["error"]
                            else f"{result['record_id'] or item.key}: complete"
                        ),
                    })

            with self._lock:
                job = self._jobs[job_id]
                if job["cancel_requested"] or job["status"] in {"cancelled", "cancelling"}:
                    job["status"] = "cancelled"
                else:
                    job["status"] = "completed"
                unresolved = [
                    result
                    for result in (job.get("results") or [])
                    if not result.get("error") and result.get("proposal")
                ]
                if not unresolved:
                    if job.get("resolution_state") == "partially_accepted":
                        job["resolution_state"] = "accepted"
                    elif job.get("resolution_state") == "partially_rejected":
                        job["resolution_state"] = "rejected"
                job["current_record_id"] = None
                job["finished_at"] = iso_now()
                job["events"].append({
                    "timestamp": job["finished_at"],
                    "stage": job["status"],
                    "detail": f"{job['completed']} of {job['total']} records processed",
                })
        except Exception as exc:
            with self._lock:
                job = self._jobs[job_id]
                job["status"] = "failed"
                store_job_error(job, exc)
                job["finished_at"] = iso_now()

    def _is_cancel_requested(self, job_id: str) -> bool:
        with self._lock:
            return bool(self._jobs.get(job_id, {}).get("cancel_requested"))

    def list(self) -> JobPayloadList:
        jobs = [
            self._copy(job, include_results=False)
            for job in self._list_job_records()
            if not job.get("dismissed")
        ]
        return sorted(jobs, key=lambda job: job["created_at"], reverse=True)

    def get(self, job_id: str) -> dict[str, Any]:
        return self._copy(self._get_job_record(job_id), include_results=True)

    def resolve_results(
        self,
        job_id: str,
        *,
        action: str,
        items: JobPayloadList,
        dismiss_job: bool = False,
    ) -> dict[str, Any]:
        if action not in {"accept", "reject"}:
            raise ValueError("action must be accept or reject")
        requested = {str(item.get("key")): item for item in items if item.get("key")}
        if not requested:
            return self.get(job_id)
        self._load_job_for_mutation(job_id)
        with self._lock:
            job = self._jobs[job_id]

            kept: JobPayloadList = []
            resolved_records = 0
            resolved_fields = 0
            for result in job["results"]:
                key = str(result.get("key"))
                spec = requested.get(key)
                if not spec:
                    kept.append(result)
                    continue

                proposal = result.get("proposal") or {}
                changes = dict(proposal.get("changes") or {})
                rationale = dict(proposal.get("rationale") or {})
                requested_fields = spec.get("fields")
                resolve_record = bool(spec.get("resolve_record"))

                if resolve_record or requested_fields is None:
                    field_names = list(changes)
                    resolved_fields += len(field_names)
                    resolved_records += 1
                    continue

                field_set = {str(field) for field in requested_fields}
                removed = [field for field in list(changes) if field in field_set]
                for field in removed:
                    changes.pop(field, None)
                    rationale.pop(field, None)
                resolved_fields += len(removed)

                if changes:
                    next_result = dict(result)
                    next_proposal = dict(proposal)
                    next_proposal["changes"] = changes
                    next_proposal["rationale"] = rationale
                    next_result["proposal"] = next_proposal
                    kept.append(next_result)
                else:
                    resolved_records += 1

            job["results"] = kept
            if action == "accept":
                job["accepted_results"] += resolved_records
                job["accepted_fields"] += resolved_fields
            else:
                job["rejected_results"] += resolved_records
                job["rejected_fields"] += resolved_fields
            job["last_resolution_at"] = iso_now()

            pending = sum(
                1
                for result in job["results"]
                if not result.get("error") and result.get("proposal")
            )
            if action == "accept":
                if job["status"] in {"completed", "cancelled", "failed"} and pending == 0:
                    job["resolution_state"] = "accepted"
                else:
                    job["resolution_state"] = "partially_accepted"
            else:
                if job["status"] in {"completed", "cancelled", "failed"} and pending == 0:
                    job["resolution_state"] = "rejected"
                else:
                    job["resolution_state"] = "partially_rejected"

            job["events"].append({
                "timestamp": job["last_resolution_at"],
                "stage": f"results_{action}ed",
                "detail": (
                    f"{resolved_records} result record(s), {resolved_fields} field change(s) "
                    f"{action}ed; {pending} pending result record(s)"
                ),
            })
            if dismiss_job:
                job["dismissed"] = True
            result = self._copy(job, include_results=True)
        self._persist_job(job_id)
        return result

    def reject_and_dismiss(self, job_id: str) -> dict[str, Any]:
        self._load_job_for_mutation(job_id)
        with self._lock:
            job = self._jobs[job_id]
            pending_records = len(job["results"])
            pending_fields = sum(
                len((result.get("proposal") or {}).get("changes") or {})
                for result in job["results"]
            )
            job["results"] = []
            job["rejected_results"] += pending_records
            job["rejected_fields"] += pending_fields
            job["resolution_state"] = "rejected"
            job["dismissed"] = True
            job["last_resolution_at"] = iso_now()
            job["events"].append({
                "timestamp": job["last_resolution_at"],
                "stage": "job_rejected",
                "detail": (
                    f"Rejected {pending_records} pending result record(s) / "
                    f"{pending_fields} proposed field change(s) and dismissed operation"
                ),
            })
            if job["status"] == "queued":
                job["cancel_requested"] = True
                job["cancel_requested_at"] = job["last_resolution_at"]
                job["status"] = "cancelled"
                job["finished_at"] = job["finished_at"] or job["last_resolution_at"]
            elif job["status"] == "running":
                job["cancel_requested"] = True
                job["cancel_requested_at"] = job["last_resolution_at"]
                job["status"] = "cancelling"
            result = self._copy(job, include_results=True)
        self._persist_job(job_id)
        return result

    def snapshot(self) -> JobPayloadList:
        # The full finished history, dismissed jobs included: a restore
        # replaces this set and a rollback can only put back what was
        # captured, so dropping dismissals here would destroy the reviewer's
        # dismissal record across any restore. The UI list hides them.
        return [
            copy.deepcopy(self._copy(job, include_results=True))
            for job in self._snapshot_finished_records()
        ]

    def restore_snapshot(self, jobs: JobPayloadList) -> int:
        restored_jobs: JobPayloadList = []
        for raw in jobs or []:
            if not isinstance(raw, dict):
                continue
            job_id = str(raw.get("id") or "").strip()
            if not job_id or raw.get("status") in self.ACTIVE_STATUSES:
                continue
            job = copy.deepcopy(raw)
            job.setdefault("results", [])
            job.setdefault("events", [])
            job.setdefault("accepted_results", 0)
            job.setdefault("accepted_fields", 0)
            job.setdefault("rejected_results", 0)
            job.setdefault("rejected_fields", 0)
            job.setdefault("resolution_state", "pending")
            job.setdefault("dismissed", False)
            restored_jobs.append(job)
        restored = job_repository.replace_finished(self.JOB_TYPE, restored_jobs)
        with self._lock:
            for job_id, job in list(self._jobs.items()):
                if str(job.get("status") or "") not in self.ACTIVE_STATUSES:
                    self._jobs.pop(job_id, None)
            self._recent_terminal_summaries.clear()
        return restored

    def cancel(self, job_id: str) -> dict[str, Any]:
        self._load_job_for_mutation(job_id)
        with self._lock:
            job = self._jobs[job_id]
            if job["status"] == "queued":
                job["cancel_requested"] = True
                job["cancel_requested_at"] = iso_now()
                job["status"] = "cancelled"
                job["finished_at"] = job["cancel_requested_at"]
                job["events"].append({
                    "timestamp": job["cancel_requested_at"],
                    "stage": "cancelled",
                    "detail": "Cancelled while queued",
                })
            elif job["status"] == "running" and not job["cancel_requested"]:
                job["cancel_requested"] = True
                job["cancel_requested_at"] = iso_now()
                job["status"] = "cancelling"
                job["events"].append({
                    "timestamp": job["cancel_requested_at"],
                    "stage": "cancellation_requested",
                    "detail": (
                        "Cancellation requested; the current model stream is being "
                        "interrupted. Providers that cannot abort immediately stop at "
                        "the next safe checkpoint."
                    ),
                })
            result = self._copy(job, include_results=True)
        self._persist_job(job_id)
        return result

    def delete(self, job_id: str) -> None:
        self._delete_finished_record(
            job_id,
            active_error="Running jobs must be cancelled before they can be removed.",
        )

    def active_count(self) -> int:
        with self._lock:
            return sum(
                1
                for job in self._jobs.values()
                if job["status"] in {"queued", "running", "cancelling"}
            )

    def clear_finished(self) -> int:
        return self._clear_finished_records()

    @staticmethod
    def _result_summary(job: dict[str, Any]) -> dict[str, int]:
        """Return compact review counts without requiring full result transport."""

        if "results" not in job:
            return {
                "pending_result_count": int(job.get("pending_result_count") or 0),
                "pending_change_count": int(job.get("pending_change_count") or 0),
                "failure_result_count": int(
                    job.get("failure_result_count")
                    if job.get("failure_result_count") is not None
                    else job.get("failed") or 0
                ),
                "remaining_record_count": max(
                    0,
                    int(job.get("total") or 0) - int(job.get("completed") or 0),
                ),
            }

        all_results = list(job.get("results") or [])
        pending_results = [
            result
            for result in all_results
            if not result.get("error") and result.get("proposal")
        ]
        return {
            "pending_result_count": len(pending_results),
            "pending_change_count": sum(
                len((result.get("proposal") or {}).get("changes") or {})
                for result in pending_results
            ),
            "failure_result_count": sum(
                1 for result in all_results if result.get("error")
            ),
            "remaining_record_count": max(
                0,
                int(job.get("total") or 0) - int(job.get("completed") or 0),
            ),
        }

    def _persist_job(self, job_id: str) -> None:
        # Persist the lightweight counts used by Operations alongside the full
        # durable job. SQLite can then remove the heavy results array for list
        # reads without losing review-state information.
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job.update(self._result_summary(job))
        super()._persist_job(job_id)

    @classmethod
    def _copy(cls, job: dict[str, Any], *, include_results: bool) -> dict[str, Any]:
        out = {
            key: value
            for key, value in job.items()
            if key != "results"
        }
        out.update(cls._result_summary(job))
        if include_results:
            out["results"] = list(job.get("results") or [])
        elif "events" in out:
            out["events"] = list(out.get("events") or [])[-12:]
        return out
