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
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal

from .. import operation_events
from ..chroma_store import ChromaStore
from ..concurrency import (
    CapacityCancelled,
    CapacityPermit,
    capacity_coordinator,
    provider_capacity_key,
    provider_limit,
)
from ..config import settings
from ..llm_tools import run_rag_grade
from ..models import RAGGradeRequest, RAGRunRequest
from ..persistence import job_repository
from ..pipelines.store import pipeline_store
from ..pipelines.tracing import build_research_trace
from ..rag import run_rag_pipeline
from ..research import research_threads
from ..research.research_evidence_warnings import compute_evidence_warnings
from ..research.research_scope_resolution import _scope_work_summaries
from .job_state import (
    JobPayloadList,
    PersistentJobStateMixin,
    error_details,
    iso_now,
    raw_error_text,
    store_job_error,
)

# Research retrieval/MMR can allocate large native and Python buffers. Running
# that work on a fresh per-job thread lets native allocators retain a new
# thread-local high-water arena after each run. Keep the existing lightweight
# scheduler thread/capacity semantics, but execute the heavy pipeline on reused
# workers so sequential Research runs reuse the same allocator arenas.
_RAG_PIPELINE_EXECUTOR = ThreadPoolExecutor(
    max_workers=64,
    thread_name_prefix="derridai-rag-pipeline",
)


def _failure_code_detail(code: str, exc: BaseException) -> str:
    """Bounded coded diagnostic: the stable code and the exception class only.

    An exception's own text can quote the prompts, source text, evidence, or
    credentials carried by the failed payload, so it never enters a job record,
    event, or warning (R34). The code and class stay actionable: they identify
    the failing write and its failure family for an operator.
    """

    return f"{code} ({type(exc).__name__})"


class RAGJobManager(PersistentJobStateMixin):
    JOB_TYPE = "rag"
    """
    RAG scheduling separates administrator-owned global capacity from
    request-local scheduling (cELF remediation R34, owner decision D25).

    * The shared Ollama runtime ceiling is administrator capacity: only the
      administrative limit action (``set_ollama_limit``) moves it. Every
      Ollama job also passes through this process-wide gate, so the ceiling
      bounds aggregate runtime work no matter what individual runs request.
    * A run's own concurrency request is request-local scheduling: it may ask
      for less work within the shared ceiling, and can never raise the ceiling
      or change it for anyone else. The request value is recorded on the job's
      scheduling block for audit; the job's effective ceiling is the request
      capped by the administrator ceiling.
    * OpenAI-compatible / FreeLLM jobs receive independent daemon threads but
      wait behind the selected provider profile's max_concurrent_requests
      gate. Profile ceilings stay independent of the Ollama gate and of each
      other: a large profile limit preserves high parallelism without forcing
      unrelated provider profiles to share one global bottleneck.

    Failure diagnostics on this manager are bounded and coded (R34): a
    persistence or provider failure is recorded with its stable code and the
    exception's class, never the exception's own text, because the failed
    payload can carry prompts, source text, evidence, or credentials.
    """

    def __init__(
        self,
        store: ChromaStore,
        ollama_max_concurrent: int = 1,
    ) -> None:
        self._store = store
        self._jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._ollama_max_concurrent = max(1, int(ollama_max_concurrent))
        capacity_coordinator.set_limit(
            "ollama_runtime", "global", self._ollama_max_concurrent
        )
        self._threads: dict[str, threading.Thread] = {}
        self._start_persistent_state()

    def set_ollama_limit(self, limit: int) -> dict[str, Any]:
        value = max(1, min(32, int(limit)))
        with self._lock:
            self._ollama_max_concurrent = value
        capacity_coordinator.set_limit("ollama_runtime", "global", value)
        return self.concurrency_status()

    def concurrency_status(self) -> dict[str, Any]:
        with self._lock:
            openai_active = sum(
                1
                for job in self._jobs.values()
                if job.get("provider") == "openai"
                and job.get("status") in {"queued", "running", "cancelling"}
            )
            ollama_limit = self._ollama_max_concurrent
        ollama = capacity_coordinator.snapshot(
            "ollama_runtime", "global", limit=ollama_limit
        )
        provider_active = {
            snapshot.key: snapshot.active
            for snapshot in capacity_coordinator.snapshots()
            if snapshot.resource == "provider_generation" and snapshot.active
        }
        return {
            "openai_mode": "shared_provider_profile_gate",
            "openai_active": openai_active,
            "provider_profile_active": provider_active,
            "ollama_max_concurrent": ollama_limit,
            "ollama_active": ollama.active,
            "ollama_waiting": ollama.waiting,
        }

    def create(
        self,
        body: RAGRunRequest,
        *,
        owner: str | None = None,
        turn_id: str | None = None,
    ) -> dict[str, Any]:
        job_id = str(uuid.uuid4())
        thread_audit = (
            research_threads.run_thread_audit(turn_id, str(owner or ""))
            if turn_id else None
        )
        if thread_audit and (
            body.thread_id not in (None, thread_audit["thread_id"])
            or body.prompt.strip() != thread_audit["original_question"]
        ):
            raise ValueError("Research request does not match its owned turn")
        if turn_id:
            # Bind before the worker can finish so completion always finds the
            # turn. The audited attempt fences the bind: a job prepared for a
            # superseded attempt can never take ownership of the turn.
            research_threads.bind_job(
                turn_id,
                str(owner or ""),
                job_id,
                attempt=thread_audit["attempt"] if thread_audit else None,
            )
        request_summary = body.model_dump(
            exclude={"api_key", "auto_grade_api_key", "selected_evidence"}
        )
        request_summary["selected_evidence"] = [
            {
                "collection": item.collection,
                "chroma_id": item.chroma_id,
                "record_id": (item.record or {}).get("record_id"),
                "work": (item.record or {}).get("work"),
            }
            for item in body.selected_evidence
        ]
        # Request-local scheduling (R34/D25): the run's own Ollama request may
        # reduce work within the administrator-owned shared ceiling. It never
        # moves the ceiling itself; only the administrative limit action does.
        requested_ollama_limit = (
            max(1, min(32, int(body.ollama_concurrency_limit)))
            if body.provider == "ollama" and body.ollama_concurrency_limit is not None
            else None
        )

        with self._lock:
            profile_limit = provider_limit(
                body.max_concurrent_requests, default=32, maximum=64
            )
            scheduling = {
                "mode": "provider_profile_and_ollama_gate" if body.provider == "ollama" else "provider_profile_gate",
                "limit": profile_limit,
                "profile_id": body.provider_profile_id,
            }
            if body.provider == "ollama":
                scheduling["ollama_global_limit"] = self._ollama_max_concurrent
                scheduling["ollama_request_limit"] = requested_ollama_limit
            job = {
                "id": job_id,
                "type": "rag",
                "mode": "rag",
                "provider": body.provider,
                "model": body.model,
                "provider_profile_id": body.provider_profile_id,
                "source_collection": body.source_collection,
                "prompt": body.prompt,
                "owner": owner,
                "turn_id": turn_id,
                **({"research_thread": thread_audit} if thread_audit else {}),
                "status": "queued",
                "created_at": iso_now(),
                "started_at": None,
                "finished_at": None,
                "total": 9 if body.auto_grade else 8,
                "completed": 0,
                "failed": 0,
                "cancel_requested": False,
                "cancel_requested_at": None,
                "stage": "queued",
                "stage_detail": (
                    f"Waiting for provider/Ollama capacity "
                    f"(profile limit {profile_limit}; global Ollama limit {self._ollama_max_concurrent})"
                    if body.provider == "ollama"
                    else (
                        "Waiting for provider capacity if needed "
                        f"(limit {max(1, min(64, int(body.max_concurrent_requests or 32)))})"
                    )
                ),
                "request": request_summary,
                "scheduling": scheduling,
                "events": [{
                    "timestamp": iso_now(),
                    "stage": "queued",
                    "current": 0,
                    "total": 1,
                    "detail": (
                        f"RAG job queued for Ollama; profile limit {profile_limit}; "
                        f"global limit {self._ollama_max_concurrent}"
                        if body.provider == "ollama"
                        else f"RAG job submitted with provider concurrency limit "
                             f"{max(1, min(64, int(body.max_concurrent_requests or 32)))}"
                    ),
                }],
                "result": None,
            }
            self._jobs[job_id] = job
        self._persist_job(job_id)

        # Each RAG job receives its own daemon thread. Provider-profile gates
        # control actual concurrent pipeline execution; Ollama also retains the
        # local GPU concurrency gate.
        thread = threading.Thread(
            target=self._run,
            args=(job_id, body),
            daemon=True,
            name=f"derridai-rag-{body.provider}-{job_id[:8]}",
        )
        with self._lock:
            self._threads[job_id] = thread
        thread.start()
        return self.get(job_id)

    @staticmethod
    def _persist_response_provenance(
        result: dict[str, Any],
        *,
        run_id: str,
        response_record_id: str,
        owner: str | None,
    ) -> dict[str, list[dict[str, Any]]]:
        """Persist citation-marked claims and their support bindings atomically.

        The structured relation is extracted from the raw generation before
        citation rendering removes evidence markers (cELF remediation R23):

        * One declared marker grammar and one declared attachment policy serve
          extraction and presentation alike: a marker attaches to the sentence
          that contains it, a marker-only segment attaches back to the
          preceding claim (the trailing-citation convention), and markers with
          no claim to attach to stay explicitly unresolved.
        * Every claim persists its generation identity (run, response,
          provider, model, attempt — D23), its granularity, the text basis
          its offsets name (D15: raw-answer offsets are preferred; a rendered
          fallback is declared as such), the marker grammar version, the
          extraction contract version, and the intended relation with its
          basis. A marker's existence records intent, never support.
        * Claims and bindings persist as one transaction: a failed write
          leaves no partial claim row and no orphan binding behind.

        Every evidence pin the answer requests receives a disposition (cELF
        remediation R21): a bound pin reports the Record identity, revision
        and source document as bound; a pin that cannot be bound says exactly
        why — no Record identity (direct spans without a Record are
        unsupported and refused explicitly), a cross-document span conflict,
        a marker with no evidence item behind it, or a marker with no claim
        text for it to attach to. Span provenance is preserved: a span keeps
        its own source document and is never relabelled with a conflicting
        parent identity. Unsourced or unversioned material is bound but
        flagged advisory, never presented as sourced support.
        """
        from ..locator_contract import locator_fields
        from ..provenance_memory import (
            EvidenceSpan,
            GeneratedClaim,
            SupportBinding,
            persist_claim_provenance_group,
            resolve_evidence_source,
        )
        from ..rag import (
            CLAIM_EXTRACTION_CONTRACT,
            MARKER_GRAMMAR_VERSION,
            segment_claims,
            strip_evidence_markers,
        )

        # Persist support from the structured/raw generation before citation
        # rendering removes evidence markers. The raw answer is the preferred
        # text basis (D15): its offsets are the answer's real positions. A
        # historical or externally supplied result without a raw answer falls
        # back to the rendered answer, and the persisted text basis declares
        # that degradation instead of presenting rendered offsets as raw ones.
        raw_answer = str(result.get("raw_answer") or "")
        text_basis: Literal["raw_answer", "rendered_fallback"]
        if raw_answer:
            text_basis = "raw_answer"
            answer_text = raw_answer
        else:
            text_basis = "rendered_fallback"
            answer_text = str(result.get("answer") or "")
        query_metadata = result.get("query_metadata")
        language = (
            str(query_metadata.get("response_language") or "") or None
            if isinstance(query_metadata, dict)
            else None
        )
        generation_provider = str(result.get("provider") or "") or None
        generation_model = str(result.get("model") or "") or None
        generation_attempt = None
        for stage in result.get("stages") or []:
            if isinstance(stage, dict) and stage.get("name") == "generation":
                detail = stage.get("detail") if isinstance(stage.get("detail"), dict) else {}
                raw_attempts = detail.get("attempts")
                try:
                    generation_attempt = int(raw_attempts) if raw_attempts else None
                except (TypeError, ValueError):
                    generation_attempt = None
                break

        evidence_by_id = {
            str(item.get("evidence_id") or ""): item
            for item in result.get("evidence") or []
            if isinstance(item, dict) and item.get("evidence_id")
        }
        claims: list[GeneratedClaim] = []
        bindings: list[SupportBinding] = []
        dispositions: dict[str, dict[str, Any]] = {}

        def disposition(evidence_id: str, **fields: Any) -> None:
            # One disposition per distinct requested pin, in first-requested
            # order. The disposition echoes the caller's own identifiers only.
            if evidence_id not in dispositions:
                dispositions[evidence_id] = {"evidence_id": evidence_id, **fields}

        claim_segments, unresolved_markers = segment_claims(answer_text, language)
        for segment in claim_segments:
            evidence_ids: list[str] = []
            for occurrence in segment.markers:
                for evidence_id in occurrence.ids:
                    if evidence_id not in evidence_ids:
                        evidence_ids.append(evidence_id)
            if not evidence_ids:
                continue
            claim = GeneratedClaim(
                run_id=run_id,
                response_record_id=response_record_id or None,
                owner=owner,
                claim_text=strip_evidence_markers(segment.text),
                answer_start=segment.start,
                answer_end=segment.end,
                granularity="sentence",
                text_basis=text_basis,
                marker_grammar_version=MARKER_GRAMMAR_VERSION,
                extraction_contract=CLAIM_EXTRACTION_CONTRACT,
                generation_provider=generation_provider,
                generation_model=generation_model,
                generation_attempt=generation_attempt,
            )
            claims.append(claim)
            for evidence_id in evidence_ids:
                item = evidence_by_id.get(evidence_id)
                if not isinstance(item, dict):
                    disposition(
                        evidence_id,
                        status="unresolved",
                        reason="not_in_evidence",
                        record_id=None,
                        record_revision=None,
                        source_document_id=None,
                    )
                    continue
                record = item.get("record") if isinstance(item.get("record"), dict) else {}
                resolution = resolve_evidence_source(record)
                if resolution["status"] == "missing_record_identity":
                    # Evidence that carries spans but no Record cannot
                    # establish what it supports; refuse it explicitly rather
                    # than dropping the marker silently.
                    disposition(
                        evidence_id,
                        status="unresolved",
                        reason="record_identity_required",
                        record_id=None,
                        record_revision=None,
                        source_document_id=None,
                    )
                    continue
                record_document = resolution["source_document_id"]
                # Never substitute a revision for a missing one: an absent pin
                # stays absent and the resolver treats it as unresolved, while
                # a present pin names the exact evidenced state.
                pinned_revision = resolution["record_revision"]
                conflicting_documents: list[str] = []
                source_spans = []
                for span in record.get("source_spans") or []:
                    if not isinstance(span, dict):
                        continue
                    unit_ids = list(span.get("source_unit_ids") or [])
                    for key in ("source_unit_id", "block_id"):
                        if span.get(key):
                            unit_ids.append(span[key])
                    span_document = str(span.get("source_document_id") or "").strip()
                    if record_document and span_document and span_document != record_document:
                        # The span names a different document than its Record.
                        # Preserve the conflict visibly; never copy the parent
                        # identity over it (R21, C28).
                        if span_document not in conflicting_documents:
                            conflicting_documents.append(span_document)
                        continue
                    # A span without its own document inherits the Record's
                    # document unambiguously; a span with a matching document
                    # keeps it. The locator contract keeps the coordinate
                    # system intact (R08).
                    source_spans.append(EvidenceSpan(
                        source_document_id=span_document or (record_document or ""),
                        source_unit_ids=list(
                            dict.fromkeys(
                                str(value)
                                for value in unit_ids
                                if str(value).strip()
                            )
                        ),
                        **locator_fields(span),
                    ))
                if conflicting_documents:
                    disposition(
                        evidence_id,
                        status="conflict",
                        reason="cross_document_span",
                        record_id=resolution["record_id"],
                        record_revision=pinned_revision,
                        source_document_id=record_document,
                        conflicting_source_document_ids=conflicting_documents,
                    )
                    continue
                bindings.append(SupportBinding(
                    claim_id=claim.claim_id,
                    owner=owner,
                    record_id=str(resolution["record_id"]),
                    record_revision=pinned_revision,
                    source_document_id=record_document,
                    source_spans=source_spans,
                    # The intended relation of a plain citation marker under
                    # the declared grammar. This records the generator's
                    # intent, not validation: the claim's validation status
                    # stays unvalidated until a human decides, and reuse
                    # eligibility requires re-resolution (R22).
                    relation="supports",
                    relation_basis=f"marker-grammar:{MARKER_GRAMMAR_VERSION}",
                    citation={
                        "inline": item.get("inline_citation"),
                        "full": item.get("full_citation"),
                        "evidence_marker": evidence_id,
                    },
                ))
                if record_document is None:
                    reason = "missing_source_document"
                elif pinned_revision is None:
                    reason = "absent_record_revision"
                else:
                    reason = None
                disposition(
                    evidence_id,
                    status="bound",
                    record_id=resolution["record_id"],
                    record_revision=pinned_revision,
                    source_document_id=record_document,
                    advisory=record_document is None or pinned_revision is None,
                    reason=reason,
                )

        for occurrence in unresolved_markers:
            for evidence_id in occurrence.ids:
                if evidence_id in dispositions:
                    continue
                item = evidence_by_id.get(evidence_id)
                record = item.get("record") if isinstance(item, dict) else {}
                resolution = resolve_evidence_source(record) if isinstance(item, dict) else None
                disposition(
                    evidence_id,
                    status="unresolved",
                    reason="no_claim_attachment",
                    record_id=resolution["record_id"] if resolution else None,
                    record_revision=resolution["record_revision"] if resolution else None,
                    source_document_id=resolution["source_document_id"] if resolution else None,
                )

        # Claims and their bindings are one scholarly fact: they persist
        # together, so a failed transaction leaves no claim row without its
        # bindings and no orphan binding behind (R23).
        persist_claim_provenance_group(claims, bindings)
        return {
            "claims": [claim.model_dump(mode="json") for claim in claims],
            "support_bindings": [binding.model_dump(mode="json") for binding in bindings],
            "pin_dispositions": list(dispositions.values()),
        }

    def _acquire_ollama_slot(self, job_id: str) -> CapacityPermit | None:
        with self._lock:
            # The administrator ceiling governs admission for every Ollama job.
            # The job's own request can only reduce work within it (R34/D25):
            # it caps this job's ceiling and is recorded on the job for audit.
            limit = self._ollama_max_concurrent
            job = self._jobs.get(job_id)
            requested = ((job or {}).get("scheduling") or {}).get("ollama_request_limit")
            if isinstance(requested, int) and not isinstance(requested, bool):
                limit = min(limit, max(1, requested))

        def cancelled() -> bool:
            with self._lock:
                job = self._jobs.get(job_id)
                return bool(
                    job is None
                    or job.get("cancel_requested")
                    or job.get("status") == "cancelled"
                )

        def waiting(snapshot) -> None:  # noqa: ANN001 - operational callback
            with self._lock:
                job = self._jobs.get(job_id)
                if job is None:
                    return
                job["status"] = "queued"
                job["stage"] = "queued"
                job["stage_detail"] = (
                    f"Waiting for Ollama slot: {snapshot.active} active / "
                    f"{snapshot.limit} allowed"
                )
                job["events"].append({
                    "timestamp": iso_now(),
                    "stage": "waiting_for_ollama_slot",
                    "current": snapshot.active,
                    "total": snapshot.limit,
                    "detail": job["stage_detail"],
                })

        try:
            permit = capacity_coordinator.acquire(
                "ollama_runtime",
                "global",
                limit,
                cancelled=cancelled,
                on_wait=waiting,
                priority="foreground",
            )
        except CapacityCancelled:
            return None

        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job["scheduling"]["ollama_global_limit"] = permit.limit
                job["scheduling"]["ollama_active_when_started"] = permit.active_when_acquired
                job["scheduling"]["ollama_wait_ms"] = int(
                    round(permit.waited_seconds * 1000)
                )
                job["events"].append({
                    "timestamp": iso_now(),
                    "stage": "ollama_slot_acquired",
                    "current": permit.active_when_acquired,
                    "total": permit.limit,
                    "detail": (
                        f"Ollama execution slot acquired "
                        f"({permit.active_when_acquired}/{permit.limit})"
                    ),
                })
        return permit

    def _release_ollama_slot(self, job_id: str, permit: CapacityPermit) -> None:
        permit.release()
        snapshot = capacity_coordinator.snapshot(
            "ollama_runtime", "global", limit=permit.limit
        )
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job["events"].append({
                    "timestamp": iso_now(),
                    "stage": "ollama_slot_released",
                    "current": snapshot.active,
                    "total": permit.limit,
                    "detail": (
                        f"Ollama execution slot released "
                        f"({snapshot.active}/{permit.limit} active)"
                    ),
                })

    @staticmethod
    def _provider_key(body: RAGRunRequest) -> str:
        return provider_capacity_key(
            provider_profile_id=body.provider_profile_id,
            provider=body.provider,
            base_url=body.base_url,
            model=body.model,
        )

    def _acquire_provider_slot(self, job_id: str, body: RAGRunRequest) -> CapacityPermit | None:
        key = self._provider_key(body)
        limit = provider_limit(body.max_concurrent_requests, default=32, maximum=64)

        def cancelled() -> bool:
            with self._lock:
                job = self._jobs.get(job_id)
                return bool(
                    job is None
                    or job.get("cancel_requested")
                    or job.get("status") == "cancelled"
                )

        def waiting(snapshot) -> None:  # noqa: ANN001 - operational callback
            with self._lock:
                job = self._jobs.get(job_id)
                if job is None:
                    return
                job["status"] = "queued"
                job["stage"] = "queued"
                job["stage_detail"] = (
                    f"Waiting for provider slot: {snapshot.active} active / "
                    f"{snapshot.limit} allowed"
                )

        try:
            permit = capacity_coordinator.acquire(
                "provider_generation",
                key,
                limit,
                cancelled=cancelled,
                on_wait=waiting,
                priority="foreground",
            )
        except CapacityCancelled:
            return None

        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job["scheduling"]["provider_wait_ms"] = int(
                    round(permit.waited_seconds * 1000)
                )
                job["scheduling"]["provider_active_when_started"] = permit.active_when_acquired
                job["scheduling"]["provider_limit"] = permit.limit
        return permit

    def _run(self, job_id: str, body: RAGRunRequest) -> None:
        ollama_permit: CapacityPermit | None = None
        provider_permit: CapacityPermit | None = None
        try:
            # Every profile receives its own concurrency gate, including Ollama.
            # Ollama-provider jobs then also pass through the process-wide GPU
            # gate as a second constraint. This makes a researcher profile's max
            # value authoritative without allowing one profile to raise the
            # global cap. The gate covers this job's generation work: embedding
            # calls resolved to Ollama by a collection's embedding spec are
            # query-sized and do not acquire it, so a non-Ollama generation
            # provider does not bound those a second time. Bounding them needs
            # reentrancy-aware admission (a job that already holds a permit must
            # not queue behind itself), not a call-site acquire.
            provider_permit = self._acquire_provider_slot(job_id, body)
            if provider_permit is None:
                with self._lock:
                    job = self._jobs[job_id]
                    # A cancel() on a queued job already finalized it; keep
                    # that stamp instead of overwriting it with a later one.
                    if not job["finished_at"]:
                        job["status"] = "cancelled"
                        job["finished_at"] = iso_now()
                        job["stage_detail"] = "Cancelled while waiting for provider slot"
                return

            if body.provider == "ollama":
                ollama_permit = self._acquire_ollama_slot(job_id)
                if ollama_permit is None:
                    with self._lock:
                        job = self._jobs[job_id]
                        if not job["finished_at"]:
                            job["status"] = "cancelled"
                            job["finished_at"] = iso_now()
                            job["stage_detail"] = "Cancelled while waiting for Ollama slot"
                            job["events"].append({
                                "timestamp": job["finished_at"],
                                "stage": "cancelled",
                                "current": job["completed"],
                                "total": job["total"],
                                "detail": job["stage_detail"],
                            })
                    return

            with self._lock:
                job = self._jobs[job_id]
                if job["cancel_requested"] or job["status"] == "cancelled":
                    if not job["finished_at"]:
                        job["status"] = "cancelled"
                        job["finished_at"] = iso_now()
                        job["events"].append({
                            "timestamp": job["finished_at"],
                            "stage": "cancelled",
                            "current": job["completed"],
                            "total": job["total"],
                            "detail": "Cancelled before execution began",
                        })
                    return
                job["status"] = "running"
                job["started_at"] = iso_now()
                job["stage"] = "starting"
                job["stage_detail"] = (
                    "RAG pipeline started"
                    if body.provider == "ollama"
                    else "RAG pipeline started in provider-profile concurrency slot"
                )
                job["events"].append({
                    "timestamp": job["started_at"],
                    "stage": "running",
                    "current": job["completed"],
                    "total": job["total"],
                    "detail": job["stage_detail"],
                })

            stage_order = {
                "query_metadata": 0,
                "retrieval": 1,
                "deduplicate": 2,
                "rerank": 3,
                "context": 4,
                "generation": 5,
                "bind_sources": 6,
                "response_cache": 7,
                "auto_grade": 8,
            }

            def progress(stage: str, current: int, total: int, detail: str) -> None:
                with self._lock:
                    job = self._jobs[job_id]
                    job["stage"] = stage
                    job["stage_detail"] = detail
                    base = stage_order.get(stage, 0)
                    stage_done = 1 if total and current >= total else 0
                    job["completed"] = min(job["total"] - 1, base + stage_done)
                    event = {
                        "timestamp": iso_now(),
                        "stage": stage,
                        "current": current,
                        "total": total,
                        "detail": detail,
                    }
                    if not job["events"] or (
                        job["events"][-1].get("stage"),
                        job["events"][-1].get("current"),
                        job["events"][-1].get("total"),
                        job["events"][-1].get("detail"),
                    ) != (stage, current, total, detail):
                        job["events"].append(event)

            def cancelled() -> bool:
                with self._lock:
                    return bool(self._jobs[job_id]["cancel_requested"])

            job_owner = str(self._jobs[job_id].get("owner") or "") or None

            def generation_delta(text: str) -> None:
                # Live draft only: never stored on the job, never persisted token by token.
                operation_events.note_generation_delta(job_id, text, owner=job_owner)

            with self._lock:
                thread_audit = copy.deepcopy(self._jobs[job_id].get("research_thread"))
            try:
                pipeline_future = _RAG_PIPELINE_EXECUTOR.submit(
                    run_rag_pipeline,
                    body,
                    self._store,
                    progress=progress,
                    cancelled=cancelled,
                    owner=job_owner,
                    on_generation_delta=generation_delta,
                    **({"thread_audit": thread_audit} if thread_audit is not None else {}),
                )
                result = pipeline_future.result()
                operation_events.note_generation_finished(job_id, owner=job_owner)
                # Audit metadata stays outside prompt/evidence and is cached with
                # the result. It survives later workspace deletion and retries.
                if thread_audit is not None:
                    result.setdefault("research_thread", thread_audit)
                    result.setdefault("warnings", []).extend(thread_audit["warnings"])
                # Evidence warnings (§15 item 4, rules decided 2026-10-16):
                # flag-only facts computed when the answer is generated and
                # stored with the run under a versioned contract, so the flag
                # is reproducible and exportable. The answer text basis is
                # the raw answer when it exists (D15), like claim provenance.
                # A computation failure degrades to an operational warning:
                # the answer stands either way, and no flag is shown.
                try:
                    result["evidence_warnings"] = compute_evidence_warnings(
                        answer_text=str(result.get("raw_answer") or "")
                        or str(result.get("answer") or ""),
                        evidence=list(result.get("evidence") or []),
                        request_text="\n".join(
                            value
                            for value in (
                                str(body.prompt or "").strip(),
                                str(body.instructions or "").strip(),
                            )
                            if value
                        ),
                        work_summaries=_scope_work_summaries(
                            self._store,
                            [
                                {"name": str(name)}
                                for name in result.get("collections") or []
                                if str(name or "").strip()
                            ],
                        ),
                    )
                except Exception as warnings_error:
                    result.setdefault("warnings", []).append(
                        "Evidence warnings were not computed "
                        f"[{_failure_code_detail('evidence_warnings_computation_failed', warnings_error)}]. "
                        "The answer is complete; no evidence flag is shown for it."
                    )
                cache_info = None
                cache_error = None
                if not cancelled():
                    progress(
                        "response_cache",
                        0,
                        1,
                        "Saving RAG answer to _response_cache",
                    )
                    try:
                        cache_info = self._store.cache_rag_response(
                            job_id=job_id,
                            owner=job_owner,
                            request=body.model_dump(exclude={"api_key", "auto_grade_api_key"}),
                            result=result,
                            created_at=iso_now(),
                        )
                        result["response_cache"] = cache_info
                        progress(
                            "response_cache",
                            1,
                            1,
                            f"Saved {cache_info['record_id']} to _response_cache",
                        )
                    except Exception as exc:
                        # Bounded coded diagnostic (R34): the cache write payload
                        # carries the prompt, answer, and evidence, so an
                        # exception excerpt could quote them into the job record.
                        cache_error = _failure_code_detail(
                            "response_cache_write_failed", exc
                        )
                        detail = (
                            f"Response cache write failed [{cache_error}]. The "
                            "completed answer was not saved to the response cache."
                        )
                        result.setdefault("warnings", []).append(detail)
                        progress("response_cache", 1, 1, detail)

                    # Durable Research memory is independent of the
                    # rebuildable response-cache projection. The row carries
                    # both representations of one answer: the response's
                    # stable record identity and the run that produced it, so
                    # advisory consumers can deduplicate the same answer no
                    # matter which representation a channel holds (R29).
                    response_id = str((cache_info or {}).get("record_id") or job_id)
                    try:
                        from ..system_store import system_store
                        system_store.put_response_memory({
                            "response_id": response_id,
                            "run_id": job_id,
                            "owner": str(self._jobs[job_id].get("owner") or "") or None,
                            "question": str(result.get("prompt") or body.prompt),
                            "answer": str(result.get("answer") or ""),
                            "evidence": list(result.get("evidence") or []),
                            "provider": result.get("provider"),
                            "model": result.get("model"),
                            "created_at": iso_now(),
                        })
                        system_store.mark_semantic_memory_dirty(
                            "response_memory",
                            record_id=response_id,
                            reason="completed_research_response",
                        )
                    except Exception as memory_error:
                        # The memory row carries the question, answer, and
                        # evidence; the diagnostic stays coded (R34).
                        result.setdefault("warnings", []).append(
                            "Response memory persistence failed "
                            f"[{_failure_code_detail('response_memory_write_failed', memory_error)}]. "
                            "The answer is complete, but durable Research memory "
                            "did not record it."
                        )
                    try:
                        provenance = self._persist_response_provenance(
                            result,
                            run_id=job_id,
                            response_record_id=response_id,
                            owner=str(self._jobs[job_id].get("owner") or "") or None,
                        )
                        result["claim_provenance"] = provenance
                    except Exception as provenance_error:
                        # Claims quote the answer text; the diagnostic stays coded (R34).
                        result.setdefault("warnings", []).append(
                            "Claim provenance persistence failed "
                            f"[{_failure_code_detail('claim_provenance_write_failed', provenance_error)}]. "
                            "The answer's claims and support bindings were not recorded."
                        )

                auto_grade_result = None
                auto_grade_error = None
                if body.auto_grade and not cancelled():
                    auto_grade_started = time.perf_counter()
                    progress(
                        "auto_grade",
                        0,
                        1,
                        "Grading final RAG response",
                    )
                    try:
                        grade_provider = body.auto_grade_provider or body.provider
                        grade_model = body.auto_grade_model or body.model
                        grade_body = RAGGradeRequest(
                            question=str(result.get("prompt") or body.prompt),
                            answer=str(result.get("answer") or ""),
                            evidence=list(result.get("evidence") or []),
                            provider=grade_provider,
                            model=grade_model,
                            base_url=body.auto_grade_base_url or body.base_url,
                            api_key=(
                                body.auto_grade_api_key
                                if body.auto_grade_provider is not None
                                else body.api_key
                            ),
                            generation=body.auto_grade_generation or body.generation,
                            response_record_id=(
                                cache_info.get("record_id")
                                if isinstance(cache_info, dict)
                                else None
                            ),
                            generation_provider=body.provider,
                            generation_model=body.model,
                        )
                        grade_payload = None
                        grade_attempts = max(1, int(settings.rag_auto_grade_max_attempts))
                        for grade_attempt in range(1, grade_attempts + 1):
                            try:
                                grade_payload = run_rag_grade(
                                    grade_body,
                                    self._store,
                                    cancelled=cancelled,
                                )
                                break
                            except InterruptedError:
                                raise
                            except Exception as grade_exc:
                                failure = error_details(grade_exc)
                                # Retry classification reads the raw provider
                                # text in-process only; the coded failure shape
                                # never carries it, and it never rides the job
                                # record (R34).
                                message_lc = raw_error_text(grade_exc).casefold()
                                transient = (
                                    failure.get("http_status") in {408, 425, 429, 500, 502, 503, 504}
                                    or "provider_error" in message_lc
                                    or "upstream" in message_lc
                                    or "temporarily unavailable" in message_lc
                                    or "retry time budget" in message_lc
                                )
                                if not transient or grade_attempt >= grade_attempts:
                                    raise
                                status_label = (
                                    f"HTTP {failure['http_status']}"
                                    if failure.get("http_status")
                                    else "provider error"
                                )
                                progress(
                                    "auto_grade",
                                    0,
                                    1,
                                    f"Grader temporarily unavailable ({status_label}); "
                                    f"retrying {grade_attempt + 1}/{grade_attempts}",
                                )
                                delay = max(0.1, float(settings.rag_auto_grade_retry_delay_seconds))
                                deadline = time.monotonic() + delay
                                while time.monotonic() < deadline:
                                    if cancelled():
                                        raise InterruptedError() from None
                                    time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
                        if grade_payload is None:
                            raise RuntimeError("Auto-grade did not return a result.")
                        auto_grade_result = grade_payload.get("grade")
                        result["auto_grade"] = auto_grade_result
                        result["auto_grade_provider"] = grade_provider
                        result["auto_grade_model"] = grade_model
                        result["auto_grade_response_cache"] = grade_payload.get("response_cache")
                        if grade_payload.get("response_cache_error"):
                            # The grading payload quotes the question and answer,
                            # and the grading tool reports its cache failure as a
                            # raw excerpt; that text never rides this surface
                            # (R34). The bounded code stays on the result.
                            result["auto_grade_response_cache_error"] = "auto_grade_cache_write_failed"
                            result.setdefault("warnings", []).append(
                                "Auto-grade completed, but saving the grade to the response cache failed "
                                "[auto_grade_cache_write_failed]. The grade is complete; the cached "
                                "copy was not saved."
                            )
                        result.setdefault("stages", []).append({
                            "name": "auto_grade",
                            "seconds": time.perf_counter() - auto_grade_started,
                            "detail": {
                                "provider": grade_provider,
                                "model": grade_model,
                                "overall": auto_grade_result.get("overall")
                                if isinstance(auto_grade_result, dict)
                                else None,
                            },
                        })
                        progress(
                            "auto_grade",
                            1,
                            1,
                            f"Auto-grade complete · overall {auto_grade_result.get('overall', '—')}/10"
                            if isinstance(auto_grade_result, dict)
                            else "Auto-grade complete",
                        )
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        failure = error_details(exc)
                        status_label = (
                            f"HTTP {failure['http_status']}"
                            if failure.get("http_status")
                            else "provider error"
                        )
                        auto_grade_error = (
                            f"Auto-grade provider unavailable ({status_label}). "
                            "The Research answer is complete; retry grading from the Response Library."
                        )
                        result["auto_grade_error"] = auto_grade_error
                        # A provider error can quote request content, so the
                        # stored diagnostic is bounded and coded (R34): the raw
                        # message and response excerpt stay out of the result.
                        result["auto_gradeerror_details"] = {
                            "code": "auto_grade_provider_failed",
                            "exception_type": type(exc).__name__,
                            "http_status": failure.get("http_status"),
                        }
                        result.setdefault("stages", []).append({
                            "name": "auto_grade",
                            "seconds": time.perf_counter() - auto_grade_started,
                            "detail": {
                                "error": auto_grade_error,
                                "http_status": failure.get("http_status"),
                                "retryable": failure.get("http_status") in {408, 425, 429, 500, 502, 503, 504},
                            },
                        })
                        result.setdefault("warnings", []).append(auto_grade_error)
                        progress(
                            "auto_grade",
                            1,
                            1,
                            auto_grade_error,
                        )

                trace_finished_at = iso_now()
                with self._lock:
                    trace_started_at = self._jobs[job_id].get("started_at")
                    trace_cancelled = bool(self._jobs[job_id].get("cancel_requested"))
                try:
                    pipeline_trace = build_research_trace(
                        run_id=job_id,
                        owner=job_owner,
                        request=body,
                        result=result,
                        started_at=trace_started_at,
                        finished_at=trace_finished_at,
                        status="cancelled" if trace_cancelled else "completed",
                    )
                    pipeline_store.put_run(pipeline_trace)
                    result["pipeline_trace"] = pipeline_trace.model_dump(mode="json")
                except Exception as trace_error:
                    # Telemetry is important but must never destroy a completed
                    # scholarly answer. Surface the failure on the run so an
                    # administrator can repair observability independently.
                    # The diagnostic stays coded (R34): the trace payload can
                    # quote run content, never the exception's own text.
                    result.setdefault("warnings", []).append(
                        "Pipeline trace persistence failed "
                        f"[{_failure_code_detail('pipeline_trace_write_failed', trace_error)}]. "
                        "The run's operational trace was not recorded."
                    )

                with self._lock:
                    job = self._jobs[job_id]
                    if job["cancel_requested"]:
                        job["status"] = "cancelled"
                        job["stage_detail"] = "RAG pipeline cancelled"
                    else:
                        job["status"] = "completed"
                        job["completed"] = job["total"]
                        job["stage"] = "completed"
                        if auto_grade_error:
                            job["stage_detail"] = "RAG pipeline complete; auto-grade failed"
                        elif cache_error:
                            job["stage_detail"] = "RAG pipeline complete; response-cache write failed"
                        elif body.auto_grade:
                            job["stage_detail"] = "RAG pipeline and auto-grade complete"
                        else:
                            job["stage_detail"] = "RAG pipeline complete"
                        job["result"] = result
                        job["response_cache"] = cache_info
                    job["finished_at"] = iso_now()
                    job["events"].append({
                        "timestamp": job["finished_at"],
                        "stage": job["status"],
                        "current": job["completed"],
                        "total": job["total"],
                        "detail": job["stage_detail"],
                    })
            except InterruptedError:
                with self._lock:
                    job = self._jobs[job_id]
                    job["status"] = "cancelled"
                    job["stage_detail"] = "RAG job cancelled"
                    job["finished_at"] = iso_now()
                    job["events"].append({
                        "timestamp": job["finished_at"],
                        "stage": "cancelled",
                        "current": job["completed"],
                        "total": job["total"],
                        "detail": job["stage_detail"],
                    })
            except Exception as exc:
                with self._lock:
                    job = self._jobs[job_id]
                    job["status"] = "failed"
                    job["failed"] = 1
                    details = store_job_error(job, exc)
                    stage = str(job.get("stage") or "unknown")
                    job["stage_detail"] = (
                        f"{details['message']} (failed during {stage}; "
                        f"last update {job.get('stage_detail') or 'none'})"
                    )
                    job["finished_at"] = iso_now()
                    job["events"].append({
                        "timestamp": job["finished_at"],
                        "stage": "failed",
                        "current": job["completed"],
                        "total": job["total"],
                        "detail": job["stage_detail"],
                    })
        finally:
            if ollama_permit is not None:
                self._release_ollama_slot(job_id, ollama_permit)
            if provider_permit is not None:
                provider_permit.release()
            with self._lock:
                self._threads.pop(job_id, None)
                record = self._jobs[job_id]
                finished = self._copy(record, include_result=False)
                # The bounded delivery copy excludes the result, but the turn
                # mirror still needs the run's standalone retrieval query.
                # Carry it explicitly rather than widening the delivery.
                contextualized_query = (
                    (record.get("result") or {}).get("query_metadata") or {}
                ).get("prompt_query")
            research_threads.sync_turn_from_job(finished, contextualized_query=contextualized_query)
            self._persist_job(job_id)

    def list(self) -> JobPayloadList:
        jobs = [self._copy(job, include_result=False) for job in self._list_job_records()]
        return sorted(jobs, key=lambda job: job["created_at"], reverse=True)

    def get(self, job_id: str) -> dict[str, Any]:
        return self._copy(self._get_job_record(job_id), include_result=True)

    def snapshot(self) -> JobPayloadList:
        return [
            copy.deepcopy(self._copy(job, include_result=True))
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
            job.setdefault("result", None)
            job.setdefault("events", [])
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
                job["stage_detail"] = "Cancelled while queued"
                job["events"].append({
                    "timestamp": job["cancel_requested_at"],
                    "stage": "cancelled",
                    "current": job["completed"],
                    "total": job["total"],
                    "detail": job["stage_detail"],
                })
            elif job["status"] == "running" and not job["cancel_requested"]:
                job["cancel_requested"] = True
                job["cancel_requested_at"] = iso_now()
                job["status"] = "cancelling"
                job["events"].append({
                    "timestamp": job["cancel_requested_at"],
                    "stage": "cancellation_requested",
                    "current": job["completed"],
                    "total": job["total"],
                    "detail": (
                        "Cancellation requested; active model streaming is being "
                        "interrupted and vector/rerank work stops at the next safe "
                        "pipeline checkpoint."
                    ),
                })
            result = self._copy(job, include_result=True)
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
    def _copy(job: dict[str, Any], *, include_result: bool) -> dict[str, Any]:
        out = {
            key: value
            for key, value in job.items()
            if key != "result"
        }
        if "research_thread" in out:
            out["research_thread"] = copy.deepcopy(out["research_thread"])
        if include_result:
            out["result"] = job["result"]
        elif "events" in out:
            out["events"] = list(out.get("events") or [])[-12:]
        return out
