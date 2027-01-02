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

"""T34 coverage: shared capacity vs request-local scheduling; bounded coded diagnostics.

Why: R34 found that a Research run's own concurrency request moved the
administrator-owned global capacity ceiling, and that raw exception excerpts
could ride saved traces, job events, warnings, and result fields. A store or
provider error that quotes the query, source text, a prompt, credentials, or a
sealed reviewer value therefore reached durable operational records.

How: real production calls on the real seams. Capacity runs on real
ConcurrencyCoordinator instances wired into the real RAGJobManager admission
code; leakage runs force real failures at the real write boundaries (store
embeddings, trace store, response cache, response memory, provenance, job
persistence) with synthetic credentials, source text, prompts, and sealed
values embedded in the exception messages, then inspect every surface the
remediation owns. The documented boundaries: a stub Chroma store for job
execution and stubbed job persistence, both declared per test.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.concurrency import ConcurrencyCoordinator  # noqa: E402
from app.jobs import job_rag  # noqa: E402
from app.jobs.job_rag import RAGJobManager  # noqa: E402
from app.models import RAGRunRequest  # noqa: E402

# Synthetic material planted in forced error messages. None of it may ever ride
# a trace, event, warning, or result field; only the bounded codes may.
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


def _assert_no_synthetic_content(blob: str) -> None:
    for fragment in SYNTHETIC_FRAGMENTS:
        assert fragment not in blob, (
            f"forced-error content leaked into a persisted surface: {fragment!r}"
        )


def _wait_until(predicate, *, timeout_seconds: float = 5.0) -> bool:
    deadline_polls = int(timeout_seconds / 0.01)
    for _ in range(deadline_polls):
        if predicate():
            return True
        threading.Event().wait(0.01)
    return predicate()


def _rag_body(**overrides: Any) -> RAGRunRequest:
    fields: dict[str, Any] = {
        "prompt": "Synthetic capacity probe?",
        "provider": "ollama",
        "model": "test-model",
        "source_collection": "corpus",
        "locales": ["en"],
        "search_types": ["lexical"],
        "k": 1,
        "fetch_k": 1,
        "reranker": "none",
        "query_decomposition": False,
    }
    fields.update(overrides)
    return RAGRunRequest(**fields)


def _traceable_result() -> dict[str, Any]:
    """A completed-run result the real research trace builder accepts."""

    from app.pipelines.defaults import built_in_pipeline
    from app.pipelines.service import pipeline_hash

    pipeline = built_in_pipeline("research.balanced", 1)
    return {
        "pipeline": {
            "pipeline_id": pipeline.pipeline_id,
            "pipeline_version": pipeline.version,
            "pipeline_hash": pipeline_hash(pipeline),
            "resolved_pipeline": pipeline.model_dump(mode="json"),
        },
        "provider": "openai",
        "model": "test-model",
        "prompt": "Synthetic capacity probe?",
        "answer": "Synthetic completed answer grounded in the retrieved evidence.",
        "evidence": [],
        "collections": ["corpus"],
        "warnings": [],
        "elapsed_seconds": 1.0,
        "retrieval": {
            "raw_count": 1, "deduplicated_count": 1, "reranked_count": 1,
            "search_types": ["lexical"], "k": 1, "fetch_k": 1,
            "reranker": "none", "query_decomposition": False,
            "skip_retrieval": False,
        },
        "stages": [
            {"name": "query_metadata", "seconds": 0.1, "detail": {}},
            {"name": "retrieval", "seconds": 0.2, "detail": {}},
            {"name": "generation", "seconds": 0.3, "detail": {"provider": "openai", "model": "test-model"}},
        ],
    }


def _manager(monkeypatch, *, ollama_max_concurrent: int = 2) -> tuple[RAGJobManager, ConcurrencyCoordinator]:
    """A real manager on a fresh process-wide coordinator (never the shared one)."""

    coordinator = ConcurrencyCoordinator()
    monkeypatch.setattr(job_rag, "capacity_coordinator", coordinator)
    manager = RAGJobManager(SimpleNamespace(), ollama_max_concurrent=ollama_max_concurrent)
    return manager, coordinator


# --- T34 capacity: shared ceiling vs request-local scheduling -----------------

def test_requests_of_7_and_1_never_move_the_administrator_ceiling(monkeypatch) -> None:
    """T34/D25: two profiles requesting 7 and 1 under a global ceiling of 2.

    The shared ceiling is unchanged; each run's request is recorded as
    request-local scheduling, and only the administrative limit action moves
    the ceiling.
    """

    manager, coordinator = _manager(monkeypatch, ollama_max_concurrent=2)
    monkeypatch.setattr(manager, "_run", lambda job_id, body: None)
    monkeypatch.setattr(manager, "_persist_job", lambda job_id: None)

    job_a = manager.create(_rag_body(provider_profile_id="profile-a", ollama_concurrency_limit=7))
    job_b = manager.create(_rag_body(provider_profile_id="profile-b", ollama_concurrency_limit=1))

    # The shared ceiling is unchanged by either request — in either direction.
    assert coordinator.configured_limit("ollama_runtime", "global") == 2
    assert manager._ollama_max_concurrent == 2

    # Each run carries its own request-local value for audit, next to the
    # administrator ceiling it must work within.
    assert job_a["scheduling"]["ollama_request_limit"] == 7
    assert job_a["scheduling"]["ollama_global_limit"] == 2
    assert job_b["scheduling"]["ollama_request_limit"] == 1
    assert job_b["scheduling"]["ollama_global_limit"] == 2

    # The administrative channel still moves the ceiling — and a larger request
    # still cannot.
    manager.set_ollama_limit(4)
    assert coordinator.configured_limit("ollama_runtime", "global") == 4
    job_c = manager.create(_rag_body(provider_profile_id="profile-c", ollama_concurrency_limit=9))
    assert coordinator.configured_limit("ollama_runtime", "global") == 4
    assert job_c["scheduling"]["ollama_request_limit"] == 9
    assert job_c["scheduling"]["ollama_global_limit"] == 4

    # A run that asks for nothing gets no request-local cap: the administrator
    # ceiling governs.
    job_d = manager.create(_rag_body(provider_profile_id="profile-d"))
    assert job_d["scheduling"]["ollama_request_limit"] is None


def test_acquisition_site_caps_every_request_at_the_administrator_ceiling(monkeypatch) -> None:
    """F-01/R34: the per-request cap at the acquisition call site itself.

    The ceiling test above pins what job creation records, but creation never
    reaches _acquire_ollama_slot (its _run is stubbed), so an acquisition-site
    mutant — one that lets a job's request move the handed limit above the
    administrator ceiling — would pass the whole suite. The coordinator's
    configured limit is the first line of admission control; the cap computed
    at this call site is the second, and it is also the fallback limit when no
    configured limit exists. This test spies on the limit handed to the
    coordinator: a request of 7 under a ceiling of 2 must still hand 2, a
    request of 1 hands 1, an absent request hands the ceiling, and a boolean
    request is ignored rather than read as a number.
    """

    manager, coordinator = _manager(monkeypatch, ollama_max_concurrent=2)
    monkeypatch.setattr(manager, "_run", lambda job_id, body: None)
    monkeypatch.setattr(manager, "_persist_job", lambda job_id: None)

    handed: list[int] = []
    real_acquire = coordinator.acquire

    def spying_acquire(resource: str, key: str, requested_limit: int, **kwargs: Any) -> Any:
        handed.append(requested_limit)
        return real_acquire(resource, key, requested_limit, **kwargs)

    monkeypatch.setattr(coordinator, "acquire", spying_acquire)

    def acquire_and_release(job_id: str) -> None:
        permit = manager._acquire_ollama_slot(job_id)
        assert permit is not None, f"{job_id} never acquired a slot"
        permit.release()

    job_ids = []
    for request in (7, 1, None):
        overrides = {"ollama_concurrency_limit": request} if request is not None else {}
        job = manager.create(
            _rag_body(provider_profile_id=f"profile-{len(job_ids)}", **overrides)
        )
        job_ids.append(job["id"])
    for job_id in job_ids:
        acquire_and_release(job_id)

    # A request can reduce a job's own ceiling but never raise it above the
    # administrator's: 7 -> 2, 1 -> 1, absent -> 2.
    assert handed == [2, 1, 2]

    # A boolean request is not a number: the guard must ignore it instead of
    # letting True masquerade as a ceiling. (create() cannot produce one —
    # its request model coerces — so the job is staged directly.)
    with manager._lock:
        manager._jobs["job-bool"] = {
            "id": "job-bool",
            "type": "rag",
            "status": "queued",
            "cancel_requested": False,
            "stage": "queued",
            "stage_detail": "",
            "scheduling": {"ollama_request_limit": True},
            "events": [],
        }
    acquire_and_release("job-bool")
    assert handed == [2, 1, 2, 2]


def test_shared_ceiling_bounds_workers_and_cancellation_releases_a_slot(monkeypatch) -> None:
    """T34: worker concurrency is bounded by the shared ceiling; a cancelled
    run's permit is released and a subsequent job progresses."""

    manager, coordinator = _manager(monkeypatch, ollama_max_concurrent=2)
    monkeypatch.setattr(manager, "_persist_job", lambda job_id: None)

    def queued_job(job_id: str) -> dict[str, Any]:
        job = {
            "id": job_id,
            "type": "rag",
            "status": "queued",
            "cancel_requested": False,
            "stage": "queued",
            "stage_detail": "",
            "scheduling": {},
            "events": [],
            "completed": 0,
            "total": 8,
            "result": None,
            "created_at": "2027-01-01T00:00:00+00:00",
            "started_at": None,
            "finished_at": None,
        }
        with manager._lock:
            manager._jobs[job_id] = job
        return job

    for job_id in ("job-a", "job-b", "job-c", "job-d", "job-e"):
        queued_job(job_id)

    # Two runs fill the shared ceiling of 2; a third waits behind it.
    permit_a = manager._acquire_ollama_slot("job-a")
    permit_b = manager._acquire_ollama_slot("job-b")
    assert permit_a is not None and permit_b is not None
    with manager._lock:
        manager._jobs["job-a"]["status"] = "running"
        manager._jobs["job-b"]["status"] = "running"
    assert coordinator.snapshot("ollama_runtime", "global", limit=2).active == 2

    third: list[Any] = []
    waiter = threading.Thread(target=lambda: third.append(manager._acquire_ollama_slot("job-c")))
    waiter.start()
    try:
        assert _wait_until(
            lambda: coordinator.snapshot("ollama_runtime", "global", limit=2).waiting == 1
        ), "the third job never reached the shared queue"

        # The first run is cancelled while it holds its slot: the release path
        # frees the permit and the waiting job progresses.
        manager.cancel("job-a")
        manager._release_ollama_slot("job-a", permit_a)  # the cancelled run's finally path
        assert _wait_until(lambda: third and third[0] is not None), "the subsequent job never progressed"
        assert coordinator.snapshot("ollama_runtime", "global", limit=2).active == 2
        assert coordinator.snapshot("ollama_runtime", "global", limit=2).waiting == 0
    finally:
        waiter.join(timeout=5)
        if third and third[0] is not None:
            third[0].release()  # type: ignore[union-attr]
        permit_b.release()

    # A cancelled waiter never acquires a permit and leaks none. Fill the
    # ceiling again with runs that are not cancelled, so the waiter genuinely
    # queues behind them.
    held_first = manager._acquire_ollama_slot("job-c")
    held_second = manager._acquire_ollama_slot("job-d")
    assert held_first is not None and held_second is not None
    fourth: list[Any] = []
    second_waiter = threading.Thread(
        target=lambda: fourth.append(manager._acquire_ollama_slot("job-e"))
    )
    with manager._lock:
        manager._jobs["job-e"]["status"] = "running"
    second_waiter.start()
    try:
        assert _wait_until(
            lambda: coordinator.snapshot("ollama_runtime", "global", limit=2).waiting == 1
        )
        manager.cancel("job-e")  # cancel_requested set -> the waiter stops waiting
        assert _wait_until(lambda: len(fourth) == 1), "the cancelled waiter never settled"
    finally:
        second_waiter.join(timeout=5)
        held_first.release()
        held_second.release()

    assert fourth == [None], "a cancelled waiter must return no permit"
    settled = coordinator.snapshot("ollama_runtime", "global", limit=2)
    assert settled.active == 0 and settled.waiting == 0


def test_provider_profile_gates_stay_independent_of_the_ollama_ceiling(monkeypatch) -> None:
    """T34: model/profile ceilings are independent — a profile gate neither
    moves nor is moved by the Ollama ceiling, and vice versa."""

    manager, coordinator = _manager(monkeypatch, ollama_max_concurrent=2)
    body = _rag_body(provider="openai", provider_profile_id="profile-x", max_concurrent_requests=5)
    key = manager._provider_key(body)
    with manager._lock:
        manager._jobs["job-a"] = {
            "id": "job-a", "type": "rag", "status": "queued",
            "cancel_requested": False, "stage": "queued", "stage_detail": "",
            "scheduling": {}, "events": [],
        }

    permit = manager._acquire_provider_slot("job-a", body)
    assert permit is not None
    assert permit.limit == 5
    # The provider gate and the administrator Ollama ceiling never interfere.
    assert coordinator.configured_limit("ollama_runtime", "global") == 2
    snapshot = coordinator.snapshot("provider_generation", key, limit=5)
    assert snapshot.active == 1 and snapshot.limit == 5
    permit.release()


# --- T34 leakage: store errors, traces, and coded diagnostics ------------------

def test_store_error_content_never_rides_a_saved_trace(monkeypatch) -> None:
    """T34: a store error carrying synthetic credentials, source text, a prompt,
    and a sealed value leaves a bounded coded diagnostic — never the text."""

    from app.pipelines.defaults import built_in_pipeline
    from app.pipelines.store_search import (
        MODE_PIPELINES,
        StoreSearchRequest,
        compile_store_search_pipeline,
        execute_store_search,
    )
    from store_search_fakes import FakeEmbeddings, fake_store

    error = ValueError(
        f"embedding failed: api_key={SYNTHETIC_CREDENTIAL}; context: "
        f"{SYNTHETIC_SOURCE_TEXT} {SYNTHETIC_PROMPT} {SYNTHETIC_SEALED}"
    )
    pipeline = built_in_pipeline(*MODE_PIPELINES["hybrid"])
    execution = execute_store_search(
        compile_store_search_pipeline(pipeline),
        store=fake_store(embeddings=FakeEmbeddings(error=error)),
        request=StoreSearchRequest(
            store="db", query="stranger", n_results=3, where=None, fetch_k=10, lambda_mult=0.5
        ),
        resolved_hash="r34-test-hash",
        owner="alice",
        collection_identity=None,
        parallel=False,
    )

    assert execution.results, "the surviving leg still answers"
    stages = {stage.stage_id: stage for stage in execution.trace.stages}
    dense = stages["dense"]
    assert dense.status == "unavailable"
    # The actionable code survives; the exception's own text does not.
    assert dense.fallback_reason == "stage_unavailable:ValueError"
    _assert_no_synthetic_content(execution.trace.model_dump_json())


def test_trace_write_failure_is_a_distinct_coded_outcome(monkeypatch) -> None:
    """T34/R31-S7: a trace-write failure is countable, coded, and distinct from
    an inference failure and from a run that never traced — and the storage
    error's own text never lands in the session record."""

    from app.pipelines import structured_llm_stage as sls
    from app.pipelines.corpus_metadata_enrichment import ENRICHMENT
    from app.pipelines.defaults import built_in_pipeline
    from app.pipelines.store import pipeline_store

    def session() -> sls.StructuredStageSession:
        pipeline = built_in_pipeline("corpus.metadata_enrichment.current", 2)
        plan = sls.compile_structured_stage_pipeline(pipeline, ENRICHMENT)
        opened = sls.StructuredStageSession(spec=ENRICHMENT, plan=plan, resolved_hash="r34-test")
        opened._observe(
            plan.entry, contract="r34", seconds=0.01,
            status="completed", provider=("ollama", "test-model"),
        )
        return opened

    # Healthy persistence stays distinct: no diagnostic, no failure state.
    healthy = session()
    assert healthy.finish() is None
    assert healthy.trace_write_failures == []

    # A run that never traced is also distinct from a lost trace.
    pipeline = built_in_pipeline("corpus.metadata_enrichment.current", 2)
    never = sls.StructuredStageSession(
        spec=ENRICHMENT,
        plan=sls.compile_structured_stage_pipeline(pipeline, ENRICHMENT),
        resolved_hash="r34-test",
    )
    assert never.finish() is None

    def failing(trace):
        raise OSError(
            f"trace store unavailable: api_key={SYNTHETIC_CREDENTIAL} {SYNTHETIC_SOURCE_TEXT}"
        )

    monkeypatch.setattr(pipeline_store, "put_run", failing)
    lost = session()
    returned = lost.finish()

    assert returned is not None
    diagnostic = returned["trace_write_diagnostic"]
    assert diagnostic["code"] == "pipeline_trace_write_failed"
    assert diagnostic["status"] == "failed"
    assert diagnostic["trace_id"] == lost.run_id
    failure = lost.trace_write_failures[0]
    assert failure["code"] == "pipeline_trace_write_failed"
    assert failure["exception_type"] == "OSError"
    # Distinct from inference failure: trace persistence has its own vocabulary.
    assert failure["code"] not in set(sls._REASONS.values())
    blob = json.dumps({"returned": returned, "state": lost.trace_write_failures}, default=str)
    _assert_no_synthetic_content(blob)


def test_job_write_failures_leave_coded_diagnostics_not_exception_text(monkeypatch) -> None:
    """T34: every persistence failure around a completed Research answer —
    response cache, response memory, claim provenance, pipeline trace — is
    recorded with its bounded code, and the forced errors' content (which rides
    payloads carrying prompts, source text, evidence, and a credential) never
    reaches the job record, its events, or the saved result."""

    from app.pipelines.store import pipeline_store

    def poisoned(action: str):
        def raise_with_payload(*args, **kwargs):
            raise RuntimeError(
                f"{action} failed: api_key={SYNTHETIC_CREDENTIAL}; payload: "
                f"{SYNTHETIC_SOURCE_TEXT} {SYNTHETIC_PROMPT} {SYNTHETIC_SEALED}"
            )
        return raise_with_payload

    manager, _coordinator = _manager(monkeypatch, ollama_max_concurrent=2)
    monkeypatch.setattr(manager, "_persist_job", lambda job_id: None)
    monkeypatch.setattr(job_rag, "run_rag_pipeline", lambda body, store, **kwargs: _traceable_result())
    monkeypatch.setattr(
        manager, "_persist_response_provenance", poisoned("claim provenance write")
    )
    monkeypatch.setattr(pipeline_store, "put_run", poisoned("trace store write"))

    class PoisonedStore:
        def cache_rag_response(self, **kwargs):
            poisoned("response cache write")()

    class PoisonedSystemStore:
        def put_response_memory(self, row):
            poisoned("response memory write")()

    import app.system_store as system_store_module

    monkeypatch.setattr(system_store_module, "system_store", PoisonedSystemStore())

    body = _rag_body(provider="openai", provider_profile_id="profile-leak")
    job_id = "r34-leak-job"
    with manager._lock:
        manager._jobs[job_id] = {
            "id": job_id, "type": "rag", "mode": "rag",
            "provider": body.provider, "model": body.model,
            "provider_profile_id": body.provider_profile_id,
            "source_collection": body.source_collection, "prompt": body.prompt,
            "owner": "alice", "turn_id": None,
            "status": "queued", "created_at": "2027-01-01T00:00:00+00:00",
            "started_at": None, "finished_at": None,
            "total": 8, "completed": 0, "failed": 0,
            "cancel_requested": False, "cancel_requested_at": None,
            "stage": "queued", "stage_detail": "",
            "request": {}, "scheduling": {}, "events": [], "result": None,
        }

    manager._run(job_id, body)

    job = manager.get(job_id)
    result = job["result"]
    assert job["status"] == "completed", "a persistence failure never destroys the answer"

    warnings = "\n".join(str(item) for item in result.get("warnings") or [])
    for code in (
        "response_cache_write_failed",
        "response_memory_write_failed",
        "claim_provenance_write_failed",
        "pipeline_trace_write_failed",
    ):
        assert code in warnings, f"the coded diagnostic for {code} must stay visible"

    # Every surface the job carries: events, stage detail, the result, and the
    # serialized record an owner-scoped read would serve.
    _assert_no_synthetic_content(json.dumps(job, default=str))
    _assert_no_synthetic_content(json.dumps(result, default=str))
    assert "response-cache write failed" in job["stage_detail"]


def test_provider_error_is_coded_and_keeps_the_answer(monkeypatch) -> None:
    """T34: a grading-provider failure that quotes the request content is
    recorded as a bounded code; the completed answer survives, and the raw
    provider message never reaches the job record or its events."""

    manager, _coordinator = _manager(monkeypatch, ollama_max_concurrent=2)
    monkeypatch.setattr(manager, "_persist_job", lambda job_id: None)
    monkeypatch.setattr(job_rag, "run_rag_pipeline", lambda body, store, **kwargs: _traceable_result())

    class HealthyStore:
        def cache_rag_response(self, **kwargs):
            return {"record_id": "rec-r34-provider"}

    manager._store = HealthyStore()

    def failing_grade(*args, **kwargs):
        raise RuntimeError(
            f"auto-grade failed: api_key={SYNTHETIC_CREDENTIAL}; payload: "
            f"{SYNTHETIC_SOURCE_TEXT} {SYNTHETIC_PROMPT} {SYNTHETIC_SEALED}"
        )

    monkeypatch.setattr(job_rag, "run_rag_grade", failing_grade)

    body = _rag_body(provider="openai", provider_profile_id="profile-provider", auto_grade=True)
    job_id = "r34-provider-job"
    with manager._lock:
        manager._jobs[job_id] = {
            "id": job_id, "type": "rag", "mode": "rag",
            "provider": body.provider, "model": body.model,
            "provider_profile_id": body.provider_profile_id,
            "source_collection": body.source_collection, "prompt": body.prompt,
            "owner": "alice", "turn_id": None,
            "status": "queued", "created_at": "2027-01-01T00:00:00+00:00",
            "started_at": None, "finished_at": None,
            "total": 9, "completed": 0, "failed": 0,
            "cancel_requested": False, "cancel_requested_at": None,
            "stage": "queued", "stage_detail": "",
            "request": {}, "scheduling": {}, "events": [], "result": None,
        }

    manager._run(job_id, body)

    job = manager.get(job_id)
    result = job["result"]
    assert job["status"] == "completed", "a grading failure never destroys the answer"
    assert result["auto_gradeerror_details"]["code"] == "auto_grade_provider_failed"
    assert result["auto_gradeerror_details"]["exception_type"] == "RuntimeError"
    assert "auto_grade_error" in result
    assert "Auto-grade provider unavailable" in result["auto_grade_error"]

    _assert_no_synthetic_content(json.dumps(job, default=str))
    _assert_no_synthetic_content(json.dumps(result, default=str))


# --- T34 nested sanitization in the shared trace adapter ----------------------

def test_nested_trace_values_are_scrubbed_and_bounded() -> None:
    """R34: a secret traveling inside an ordinary value is scrubbed, and every
    string value stays bounded; key-name redaction alone is not enough.

    The scrubber redacts assignment-shaped secrets (token-like values). Prose
    material — source text, prompts, sealed values — stays out of traces by a
    different control: diagnostics are coded at their source, so exception
    text never reaches these values at all (asserted in the leakage tests).
    """

    from app.pipelines.trace_safety import (
        MAX_TRACE_STRING,
        sanitize_trace_value,
        trace_stage,
    )

    nested = {
        "note": (
            f"provider rejected api_key={SYNTHETIC_CREDENTIAL} "
            f"(fallback token=Bearer-{SYNTHETIC_CREDENTIAL})"
        ),
        "inner": {"access_token": SYNTHETIC_CREDENTIAL, "count": 3},
    }
    sanitized = sanitize_trace_value(nested)
    assert SYNTHETIC_CREDENTIAL not in json.dumps(sanitized)
    assert sanitized["inner"]["access_token"] == "[redacted]"  # key-name redaction still works
    assert sanitized["inner"]["count"] == 3

    bounded = sanitize_trace_value("x" * (MAX_TRACE_STRING + 200))
    assert len(bounded) == MAX_TRACE_STRING

    trace = trace_stage(
        "retrieve", "retrieve.lexical_bm25",
        parameters={"query_note": f"api_key={SYNTHETIC_CREDENTIAL}"},
        warnings=[f"leg failed with password={SYNTHETIC_CREDENTIAL}"],
        fallback_reason=f"downstream rejected secret={SYNTHETIC_CREDENTIAL}",
    )
    dumped = trace.model_dump_json()
    assert SYNTHETIC_CREDENTIAL not in dumped
    assert "[redacted]" in trace.parameters["query_note"]
    assert "[redacted]" in trace.warnings[0]
    assert "[redacted]" in trace.fallback_reason


# --- R31/S4 in the owned surface: durable visibility for a disappeared target ---

def test_disappeared_review_target_leaves_durable_visibility(
    tmp_path: Path, monkeypatch, isolated_metadata_projection
) -> None:
    """T31/S4 acceptance in the owned surface: a disappeared review target is
    reported (bounded, coded), the build carries a durable warning, the
    surviving decisions still apply, and a healthy run stays distinct (None)."""

    from app.corpus import corpus_builder as cb
    from app.corpus import corpus_review_actions as cra

    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    cb._json_write(repo.asset_meta_path("a"), {
        "asset_id": "a", "sha256": "x", "filename": "x.pdf", "page_count": 1,
        "block_count": 1, "ocr_pages": 0, "warnings": [], "metadata": {}, "pages": [],
    })
    with repo.asset_blocks_path("a").open("w", encoding="utf-8") as handle:
        handle.write(json.dumps({
            "block_id": "b1", "page": 1, "bbox": [0, 0, 1, 1], "type": "paragraph",
            "text": "text", "extraction_method": "native", "confidence": 1.0}) + "\n")
    build = repo.create_build({
        "asset_id": "a", "source_sha256": "x", "source_filename": "x.pdf",
        "source_page_count": 1, "source_block_count": 1,
        "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION,
        "profile_version": int(cb.CORPUS_PROFILES[cb.PROFILE_VERSION]["version"]),
        "provider": "ollama", "model": "test", "request": {}, "manifest": {},
        "validation": {"valid": True, "source_valid": True, "metadata_valid": True,
                       "coverage": 1.0},
    })
    repo.save_records(build["build_id"], [{
        "record_id": "r1", "record_revision": 1, "text": "text", "text_length": 4,
        "source_block_ids": ["b1"], "source_spans": [{"block_id": "b1", "page": 1}],
        "metadata_incomplete_fields": [], "metadata_review_fields": [],
        "metadata_field_status": {}, "metadata_complete": True, "primary_text": True,
        "region_type": "main_text", "discourse_role": "analysis",
        "review_disposition": "pending", "accepted": False, "rejected": False,
        "needs_review": False, "source_quality_issues": [],
    }])
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)

    persisted: list[str] = []
    real_persist = cra.persist_record_decision

    def spy(**kwargs):
        persisted.append(str(kwargs["record"].get("record_id")))
        return real_persist(**kwargs)

    monkeypatch.setattr(cra, "persist_record_decision", spy)

    # Healthy path: every target present — decisions apply, no diagnostic.
    assert manager._persist_review_audit_bindings(build["build_id"], {"r1": ["primary_text"]}) is None
    assert persisted == ["r1"]

    # A disappeared target is reported, never skipped silently.
    returned = manager._persist_review_audit_bindings(
        build["build_id"], {"r1": ["primary_text"], "r-gone": ["primary_text"]}
    )
    assert persisted == ["r1", "r1"], "the surviving record's decision still applies"
    assert returned is not None
    diagnostic = returned["audit_binding_diagnostic"]
    assert diagnostic["reason_code"] == "review_target_missing"
    assert diagnostic["missing_record_ids"] == ["r-gone"]
    assert diagnostic["missing_record_count"] == 1

    # Durable visibility: the build itself carries the coded warning.
    warnings = repo.get_build(build["build_id"]).get("warnings") or []
    assert any("review_audit_binding_skipped" in str(item) for item in warnings), (
        "the disappeared review target left no durable warning on the build"
    )

    # The reported ID list is bounded; the count stays exact.
    many = manager._persist_review_audit_bindings(
        build["build_id"], {f"r-gone-{index}": ["primary_text"] for index in range(25)}
    )
    assert many["audit_binding_diagnostic"]["missing_record_count"] == 25
    assert len(many["audit_binding_diagnostic"]["missing_record_ids"]) == 20