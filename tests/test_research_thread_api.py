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

"""Research thread API/job linkage: every run is a turn, outcomes mirror onto turns.

Why: a thread is continuity, while each turn keeps its own auditable run. A lost,
duplicated, or cross-owner link would break that.
How: real SQLite thread store, a fake job manager standing in for ``RAGJobManager``.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from app.models import RAGRunRequest  # noqa: E402
from app.research import research_threads  # noqa: E402
from app.research.research_thread_store import (  # noqa: E402
    ResearchThreadStore,
    ThreadBusy,
    ThreadNotFound,
)
from app.route_policy import non_admin_route_allowed  # noqa: E402


class FakeJobs:
    """Binds like RAGJobManager.create: before the worker could possibly finish."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.created: list[dict] = []

    def create(self, body, *, owner=None, turn_id=None):
        if self.fail:
            raise RuntimeError("provider down")
        job_id = f"job-{len(self.created) + 1}"
        if turn_id:
            research_threads.bind_job(turn_id, owner or "", job_id)
        job = {"id": job_id, "owner": owner, "turn_id": turn_id, "status": "queued", "prompt": body.prompt}
        self.created.append(job)
        return job

    def get(self, job_id):
        return next(j for j in self.created if j["id"] == job_id)


@pytest.fixture()
def store(tmp_path, monkeypatch) -> ResearchThreadStore:
    s = ResearchThreadStore(tmp_path / "system.sqlite3")
    monkeypatch.setattr(research_threads, "thread_store", lambda: s)
    return s


def _body(prompt="What is différance?", **extra) -> RAGRunRequest:
    return RAGRunRequest(prompt=prompt, **extra)


def test_first_question_creates_thread_turn_and_links_job(store) -> None:
    jobs = FakeJobs()
    job = research_threads.start_run(jobs, _body(), owner="alice")
    turn = store.get_turn(job["turn_id"], "alice")
    assert job["thread_id"] == turn["thread_id"]
    assert turn["status"] == "running" and turn["job_id"] == job["id"] and turn["research_run_id"] == job["id"]
    assert store.get_thread(turn["thread_id"], "alice")["title"] == "What is différance?"


def test_completion_and_failure_mirror_onto_turn(store) -> None:
    jobs = FakeJobs()
    job = research_threads.start_run(jobs, _body(), owner="alice")
    research_threads.sync_turn_from_job(
        {**job, "status": "completed", "response_cache": {"record_id": "resp-1"}}
    )
    done = store.get_turn(job["turn_id"], "alice")
    assert done["status"] == "completed" and done["response_record_id"] == "resp-1"

    second = research_threads.start_run(jobs, _body("And Levinas?"), owner="alice", thread_id=job["thread_id"])
    assert second["thread_id"] == job["thread_id"]
    research_threads.sync_turn_from_job(
        {**second, "status": "failed", "error_message": "model unavailable"}
    )
    failed = store.get_turn(second["turn_id"], "alice")
    assert failed["status"] == "failed" and failed["error"] == "model unavailable"
    assert failed["ordinal"] == 2


def test_completion_without_cache_record_falls_back_to_run_id(store) -> None:
    job = research_threads.start_run(FakeJobs(), _body(), owner="alice")
    research_threads.sync_turn_from_job({**job, "status": "completed"})
    assert store.get_turn(job["turn_id"], "alice")["response_record_id"] == job["id"]


def test_idempotency_key_returns_same_job_without_a_second_run(store) -> None:
    jobs = FakeJobs()
    first = research_threads.start_run(jobs, _body(idempotency_key="k"), owner="alice")
    again = research_threads.start_run(
        jobs, _body(idempotency_key="k"), owner="alice", thread_id=first["thread_id"]
    )
    assert again["id"] == first["id"] and again["turn_id"] == first["turn_id"]
    assert len(jobs.created) == 1


def test_only_one_active_turn_per_thread(store) -> None:
    jobs = FakeJobs()
    first = research_threads.start_run(jobs, _body(), owner="alice")
    with pytest.raises(ThreadBusy):
        research_threads.start_run(jobs, _body("Next"), owner="alice", thread_id=first["thread_id"])


def test_other_users_cannot_append_to_or_read_a_thread(store) -> None:
    job = research_threads.start_run(FakeJobs(), _body(), owner="alice")
    with pytest.raises(ThreadNotFound):
        research_threads.start_run(FakeJobs(), _body("x"), owner="bob", thread_id=job["thread_id"])
    with pytest.raises(ThreadNotFound):
        store.get_thread(job["thread_id"], "bob")


def test_start_failure_marks_turn_failed_and_retry_reuses_it(store) -> None:
    with pytest.raises(RuntimeError):
        research_threads.start_run(FakeJobs(fail=True), _body(), owner="alice")
    thread = store.list_threads("alice")[0]
    detail = store.get_thread(thread["thread_id"], "alice")
    turn = detail["turns"][0]
    assert turn["status"] == "failed" and "provider down" in turn["error"]

    with pytest.raises(ValueError):
        research_threads.start_run(
            FakeJobs(), _body("different"), owner="alice", retry_turn_id=turn["turn_id"]
        )
    retried = research_threads.start_run(
        FakeJobs(), _body(), owner="alice", retry_turn_id=turn["turn_id"]
    )
    assert retried["turn_id"] == turn["turn_id"]
    after = store.get_thread(thread["thread_id"], "alice")
    assert len(after["turns"]) == 1 and after["turns"][0]["attempt"] == 2


def test_sync_ignores_deleted_threads_and_unlinked_jobs(store) -> None:
    job = research_threads.start_run(FakeJobs(), _body(), owner="alice")
    store.delete_thread(job["thread_id"], "alice")
    research_threads.sync_turn_from_job({**job, "status": "completed"})  # must not raise
    research_threads.sync_turn_from_job({"id": "j", "owner": "alice", "status": "completed"})


def test_thread_routes_are_gated_on_the_run_capability() -> None:
    allowed = {"researcher", "admin"}
    for role in ("researcher",):
        assert non_admin_route_allowed(role, "/api/research/threads", "GET") is (role in allowed)
        assert non_admin_route_allowed(role, "/api/research/threads/rt_1/turns", "POST")
        assert non_admin_route_allowed(role, "/api/research/threads/rt_1/turns/t/retry", "POST")
        assert non_admin_route_allowed(role, "/api/research/threads/rt_1", "DELETE")
        assert not non_admin_route_allowed(role, "/api/research/threads/rt_1/turns", "GET")
        assert not non_admin_route_allowed(role, "/api/research/threads/rt_1/other", "GET")


def test_job_manager_binds_turn_and_syncs_on_finish(store, monkeypatch) -> None:
    from app.jobs.job_rag import RAGJobManager

    manager = RAGJobManager(SimpleNamespace(), ollama_max_concurrent=1)
    monkeypatch.setattr(manager, "_run", lambda job_id, body: None)
    monkeypatch.setattr(manager, "_persist_job", lambda job_id: None)
    thread = store.create_thread("alice")
    turn, _ = store.append_turn(thread["thread_id"], "alice", "Q")
    job = manager.create(_body("Q", provider="ollama", model="m"), owner="alice", turn_id=turn["turn_id"])
    assert job["turn_id"] == turn["turn_id"]
    assert store.get_turn(turn["turn_id"], "alice")["job_id"] == job["id"]


@pytest.mark.parametrize("role", ["researcher", "custom_role"])
def test_rename_enforces_researcher_text_before_any_mutation(store, monkeypatch, role) -> None:
    from app.routers import research_threads as routes
    from fastapi import HTTPException

    thread = store.create_thread("alice", title="Original")
    monkeypatch.setattr(routes, "request_user", lambda _: SimpleNamespace(username="alice", role=role))
    seen = []

    def reject(value):
        seen.append(value)
        raise ValueError("text policy rejected title")

    monkeypatch.setattr(routes, "enforce_researcher_text", reject)
    with pytest.raises(HTTPException) as error:
        routes.patch_thread(thread["thread_id"], routes.ThreadPatch(title="Rejected", archived=True), None)
    assert error.value.status_code == 422
    assert seen == [{"title": "Rejected"}]
    unchanged = store.get_thread(thread["thread_id"], "alice")
    assert unchanged["title"] == "Original" and unchanged["archived_at"] is None


def test_thread_management_preserves_owner_boundary_and_sparse_patch(store, monkeypatch) -> None:
    from app.routers import research_threads as routes
    from fastapi import HTTPException

    thread = store.create_thread("alice", title="Original")
    monkeypatch.setattr(routes, "request_user", lambda _: SimpleNamespace(username="bob", role="admin"))
    with pytest.raises(HTTPException) as error:
        routes.patch_thread(thread["thread_id"], routes.ThreadPatch(title="Other owner"), None)
    assert error.value.status_code == 404
    monkeypatch.setattr(routes, "request_user", lambda _: SimpleNamespace(username="alice", role="researcher"))
    monkeypatch.setattr(routes, "enforce_researcher_text", lambda _: pytest.fail("No authored text in archive patch"))
    archived = routes.patch_thread(thread["thread_id"], routes.ThreadPatch(archived=True), None)
    assert archived["title"] == "Original" and archived["archived_at"] is not None
    monkeypatch.setattr(routes, "request_user", lambda _: SimpleNamespace(username="alice", role="admin"))
    renamed = routes.patch_thread(thread["thread_id"], routes.ThreadPatch(title="New title"), None)
    assert renamed["title"] == "New title" and renamed["archived_at"] is not None
    assert "turns" not in renamed



def test_context_snapshot_is_server_loaded_without_changing_current_prompt(store) -> None:
    jobs = FakeJobs()
    first = research_threads.start_run(jobs, _body("Derrida?"), owner="alice")
    jobs.created[0].update(status="completed", result={"answer": "Prior answer [[E99]]"})
    research_threads.sync_turn_from_job(jobs.created[0])
    second = research_threads.start_run(jobs, _body("What about him?"), owner="alice",
                                       thread_id=first["thread_id"])
    turn = store.get_turn(second["turn_id"], "alice")
    snapshot = turn["context_selection"]
    assert snapshot["selected_turn_ids"] == [first["turn_id"]]
    assert snapshot["items"][1]["text"] == "Prior answer [[E99]]"
    assert snapshot["advisory"] and not snapshot["evidentiary"]
    assert second["prompt"] == turn["user_question"] == "What about him?"
    assert "context" not in second and "result" not in second


def test_context_budget_failure_marks_new_turn_failed_without_starting_job(store) -> None:
    from app.research.research_context import ContextBudgetExceeded

    jobs = FakeJobs()
    first = research_threads.start_run(jobs, _body(), owner="alice")
    jobs.created[0].update(status="completed", result={"answer": "a" * 12001})
    research_threads.sync_turn_from_job(jobs.created[0])
    with pytest.raises(ContextBudgetExceeded):
        research_threads.start_run(jobs, _body("And Levinas?"), owner="alice",
                                   thread_id=first["thread_id"])
    turns = store.get_thread(first["thread_id"], "alice")["turns"]
    assert turns[-1]["status"] == "failed" and turns[-1]["job_id"] is None
    assert "context answer budget" in turns[-1]["error"]
    assert len(jobs.created) == 1


@pytest.mark.parametrize("retry", [False, True])
def test_run_audit_survives_workspace_deletion_and_is_not_evidence(store, monkeypatch, retry):
    from app.jobs import job_rag

    first, _ = store.append_turn(store.create_thread("alice")["thread_id"], "alice", "Earlier?")
    store.bind_job(first["turn_id"], "alice", job_id="old-job")
    store.complete_turn(first["turn_id"], "alice", research_run_id="old-job", response_record_id="old-response")
    turn, _ = store.append_turn(first["thread_id"], "alice", "What about him?")
    if retry:
        store.end_turn(turn["turn_id"], "alice", status="failed")
        turn = store.retry_turn(turn["turn_id"], "alice")
    snapshot = {
        "version": "research-thread-context-v1", "strategy": "previous_and_recent_fallback",
        "advisory": True, "evidentiary": False,
        "selected_turn_ids": [first["turn_id"]],
        "items": [{"role": "assistant", "text": "Prior answer [[E99]]"}], "warnings": [],
    }
    store.save_context_selection(turn["turn_id"], "alice", snapshot)
    captured = {}

    class Cache:
        def cache_rag_response(self, **kwargs):
            captured["cached"] = kwargs["result"]["research_thread"]
            return {"record_id": "new-response"}

    class DeferredThread:
        def __init__(self, **kwargs):
            pass
        def start(self):
            pass

    def pipeline(body, *args, **kwargs):
        captured["prompt"] = body.prompt
        assert "thread_context" not in kwargs
        return {"answer": "Current answer", "evidence": [], "prompt": body.prompt}

    class ImmediateFuture:
        def __init__(self, value):
            self.value = value

        def result(self):
            return self.value

    class ImmediateExecutor:
        def submit(self, function, *args, **kwargs):
            captured["pipeline_executor"] = True
            return ImmediateFuture(function(*args, **kwargs))

    monkeypatch.setattr(job_rag.threading, "Thread", DeferredThread)
    monkeypatch.setattr(job_rag, "_RAG_PIPELINE_EXECUTOR", ImmediateExecutor())
    monkeypatch.setattr(job_rag, "run_rag_pipeline", pipeline)
    manager = job_rag.RAGJobManager(Cache())
    monkeypatch.setattr(manager, "_persist_job", lambda _: None)
    monkeypatch.setattr(manager, "_persist_response_provenance", lambda *args, **kwargs: {})
    body = _body("What about him?", thread_id=first["thread_id"], provider="openai", model="m")
    job = manager.create(body, owner="alice", turn_id=turn["turn_id"])
    job["research_thread"]["context_selection"]["items"][0]["text"] = "Tampered"
    store.delete_thread(first["thread_id"], "alice")
    manager._run(job["id"], body)
    finished = manager.get(job["id"])
    assert finished["status"] == "completed"
    audit = finished["result"]["research_thread"]
    assert audit == captured["cached"]
    assert audit["attempt"] == (2 if retry else 1)
    assert audit["original_question"] == captured["prompt"] == "What about him?"
    assert captured["pipeline_executor"] is True
    assert audit["context_selection"]["items"][0]["text"] == "Prior answer [[E99]]"
    assert not audit["context_consumed"]
    assert finished["result"]["evidence"] == []
    # Persistent job snapshots carry lineage even when thread storage is gone.
    restored = job_rag.RAGJobManager(Cache())
    restored.restore_snapshot(manager.snapshot())
    assert restored.get(job["id"])["research_thread"] == audit


def test_run_audit_rejects_cross_owner_and_stale_attempt(store):
    thread = store.create_thread("alice")
    turn, _ = store.append_turn(thread["thread_id"], "alice", "Question")
    with pytest.raises(ThreadNotFound):
        research_threads.run_thread_audit(turn["turn_id"], "bob")
    store.save_context_selection(turn["turn_id"], "alice", {"items": []})
    store.end_turn(turn["turn_id"], "alice", status="failed")
    store.retry_turn(turn["turn_id"], "alice")
    with pytest.raises(ValueError, match="another attempt"):
        research_threads.run_thread_audit(turn["turn_id"], "alice")


@pytest.mark.parametrize("change", [{"prompt": "Changed"}, {"thread_id": "other-thread"}])
def test_manager_rejects_mismatched_turn_before_binding(store, change):
    from app.jobs.job_rag import RAGJobManager

    turn, _ = store.append_turn(store.create_thread("alice")["thread_id"], "alice", "Question")
    manager = RAGJobManager(SimpleNamespace())
    with pytest.raises(ValueError, match="does not match"):
        manager.create(_body("Question").model_copy(update=change), owner="alice", turn_id=turn["turn_id"])
    assert store.get_turn(turn["turn_id"], "alice")["job_id"] is None



@pytest.mark.parametrize("change", [{"owner": "bob"}, {"response_id": "other-run"},
    {"record_id": "other-record"}, {"research_thread": {"thread_id": "other", "turn_id": "turn", "attempt": 1}}])
def test_saved_answer_recovery_rejects_unrelated_cache_artifacts(store, change):
    from app.research.research_turn_results import saved_turn_result
    turn, _ = store.append_turn(store.create_thread("alice")["thread_id"], "alice", "Question")
    store.bind_job(turn["turn_id"], "alice", job_id="job")
    turn = store.complete_turn(turn["turn_id"], "alice", research_run_id="job", response_record_id="response")
    record = {"record_id": "response", "owner": "alice", "response_id": "job", "question": "Question",
        "text": "Answer", "research_thread": {"thread_id": turn["thread_id"], "turn_id": turn["turn_id"], "attempt": 1}, **change}
    with pytest.raises(ThreadNotFound):
        saved_turn_result(turn, "alice", SimpleNamespace(get_record=lambda *_: record))


def test_result_route_recovers_owned_artifact_and_redacts_researcher_evidence(store, monkeypatch):
    from app.routers import research_threads as routes
    from fastapi import HTTPException
    turn, _ = store.append_turn(store.create_thread("alice")["thread_id"], "alice", "Question")
    store.bind_job(turn["turn_id"], "alice", job_id="job")
    turn = store.complete_turn(turn["turn_id"], "alice", research_run_id="job", response_record_id="response")
    record = {"record_id": "response", "owner": "alice", "response_id": "job", "question": "Question",
        "text": "Answer [[E0]]", "research_thread": {"thread_id": turn["thread_id"], "turn_id": turn["turn_id"], "attempt": 1},
        "evidence": [{"evidence_id": "E0", "record": {"record_id": "r1", "text": "Source " * 1000}}]}
    reads = []
    def cache_read(*_):
        reads.append(True)
        return record
    def missing(_):
        raise KeyError("job")
    monkeypatch.setattr(routes, "rag_jobs", SimpleNamespace(get=missing))
    monkeypatch.setattr(routes, "response_store", SimpleNamespace(get_record=cache_read))
    monkeypatch.setattr(routes, "request_user", lambda _: SimpleNamespace(username="alice", role="researcher"))
    result = routes.get_turn_result(turn["thread_id"], turn["turn_id"], None)
    assert result["result_source"] == "saved_response" and result["id"] == "job"
    assert result["result"]["evidence"][0]["text_truncated"]
    assert len(result["result"]["evidence"][0]["record"]["text"]) < 7000
    monkeypatch.setattr(routes, "request_user", lambda _: SimpleNamespace(username="bob", role="admin"))
    with pytest.raises(HTTPException) as exc:
        routes.get_turn_result(turn["thread_id"], turn["turn_id"], None)
    assert exc.value.status_code == 404 and len(reads) == 1
    assert non_admin_route_allowed("researcher", "/api/research/threads/t/turns/u/result", "GET")
    assert not non_admin_route_allowed("researcher", "/api/research/threads/t/turns/u/result", "POST")


def test_actual_response_cache_serialization_retains_owner_and_thread_audit(monkeypatch):
    from app.chroma_store import ChromaStore
    cache = ChromaStore.__new__(ChromaStore)
    saved = []
    monkeypatch.setattr(cache, "ensure_response_cache", lambda: {})
    monkeypatch.setattr(cache, "upsert_many", lambda collection, records, **kwargs: saved.extend(records) or {"count": 1})
    audit = {"thread_id": "t", "turn_id": "u", "attempt": 1, "context_consumed": False}
    cache.cache_rag_response(job_id="job", owner="alice", request={"prompt": "Question"},
        result={"answer": "Answer", "research_thread": audit}, created_at="2026-10-05T00:00:00Z")
    assert saved[0]["research_thread"] == audit and saved[0]["owner"] == "alice"


def test_first_turn_keeps_original_request_and_no_context_artifact_reads(store):
    from app.research.research_context import select_thread_context
    jobs = FakeJobs()
    body = _body("What is NOT asserted?", instructions="Preserve negation", response_language="fr")
    before = body.model_dump()
    job = research_threads.start_run(jobs, body, owner="alice")
    turn = store.get_turn(job["turn_id"], "alice")
    assert body.model_dump() == before
    assert turn["user_question"] == before["prompt"] and turn["user_instructions"] == before["instructions"]
    assert turn["ordinal"] == 1 and turn["parent_turn_id"] is None
    def forbidden(*_):
        raise AssertionError("First question must not read/rank history")
    packet = select_thread_context(store, turn["turn_id"], "alice", forbidden)
    assert packet.snapshot()["items"] == [] and packet.snapshot()["character_count"] == 0


def test_thread_list_reports_has_more_without_returning_the_probe_row(store, monkeypatch) -> None:
    from app.routers import research_threads as routes

    for index in range(3):
        store.create_thread("alice", title=f"Thread {index}")
    store.create_thread("bob", title="Other owner")
    monkeypatch.setattr(routes, "request_user", lambda _: SimpleNamespace(username="alice", role="researcher"))
    page = routes.list_threads(None, limit=2, offset=0, search=None, include_archived=False)
    assert len(page["threads"]) == 2 and page["has_more"] is True
    last = routes.list_threads(None, limit=2, offset=2, search=None, include_archived=False)
    assert len(last["threads"]) == 1 and last["has_more"] is False
    exact = routes.list_threads(None, limit=3, offset=0, search=None, include_archived=False)
    assert len(exact["threads"]) == 3 and exact["has_more"] is False


def test_explicit_context_scope_selects_only_chosen_turns_and_survives_retry(store) -> None:
    jobs = FakeJobs()
    first = research_threads.start_run(jobs, _body("Derrida on gift?"), owner="alice")
    jobs.created[0].update(status="completed", result={"answer": "Gift answer"})
    research_threads.sync_turn_from_job(jobs.created[0])
    thread_id = first["thread_id"]
    research_threads.start_run(jobs, _body("And hospitality?"), owner="alice", thread_id=thread_id)
    jobs.created[1].update(status="completed", result={"answer": "Hospitality answer"})
    research_threads.sync_turn_from_job(jobs.created[1])

    third = research_threads.start_run(
        jobs, _body("Compare with the gift", context_turn_ids=[first["turn_id"]]),
        owner="alice", thread_id=thread_id,
    )
    snapshot = store.get_turn(third["turn_id"], "alice")["context_selection"]
    assert snapshot["strategy"] == "explicit"
    assert snapshot["requested_turn_ids"] == [first["turn_id"]]
    assert [item["text"] for item in snapshot["items"]] == ["Derrida on gift?", "Gift answer"]
    assert snapshot["advisory"] and not snapshot["evidentiary"]

    # A retry without a scope keeps the turn's explicit choice.
    jobs.created[2].update(status="failed", error_message="provider down")
    research_threads.sync_turn_from_job(jobs.created[2])
    research_threads.start_run(jobs, _body("Compare with the gift"), owner="alice", retry_turn_id=third["turn_id"])
    retried = store.get_turn(third["turn_id"], "alice")["context_selection"]
    assert retried["strategy"] == "explicit" and retried["selected_turn_ids"] == [first["turn_id"]]
    jobs.created[-1].update(status="completed", result={"answer": "Comparison"})
    research_threads.sync_turn_from_job(jobs.created[-1])

    # An empty scope means no prior-turn context at all.
    fourth = research_threads.start_run(
        jobs, _body("Standalone", context_turn_ids=[]), owner="alice", thread_id=thread_id
    )
    empty = store.get_turn(fourth["turn_id"], "alice")["context_selection"]
    assert empty["items"] == [] and empty["requested_turn_ids"] == []
    jobs.created[-1].update(status="completed", result={"answer": "Done"})
    research_threads.sync_turn_from_job(jobs.created[-1])

    # Turns from another thread, or not yet earlier, are refused and the turn fails visibly.
    other = research_threads.start_run(FakeJobs(), _body("Elsewhere"), owner="alice")
    with pytest.raises(ValueError, match="earlier turns of this thread"):
        research_threads.start_run(
            jobs, _body("Bad scope", context_turn_ids=[other["turn_id"]]), owner="alice", thread_id=thread_id
        )
    failed = store.get_thread(thread_id, "alice")["turns"][-1]
    assert failed["user_question"] == "Bad scope" and failed["status"] == "failed"


def test_export_keeps_run_and_record_identity_without_passage_text(store, monkeypatch):
    from app.routers import research_threads as routes
    from fastapi import HTTPException
    thread_id = store.create_thread("alice", title="Différance")["thread_id"]
    turn, _ = store.append_turn(thread_id, "alice", "Question")
    store.bind_job(turn["turn_id"], "alice", job_id="job")
    turn = store.complete_turn(turn["turn_id"], "alice", research_run_id="job", response_record_id="response")
    failed, _ = store.append_turn(thread_id, "alice", "Second")
    store.end_turn(failed["turn_id"], "alice", status="failed", error="boom")
    cite = {"inline_citation": "(Derrida, Margins 3)", "full_citation": "Derrida, Jacques. Margins."}
    warnings_payload = {
        "contract": "derridai-evidence-warnings-v1",
        "narrow_evidence": {
            "flagged": True,
            "reason": "single_source",
            "citation_count": 1,
            "distinct_records": 1,
            "dominant_record_id": "r1",
            "dominant_citations": 1,
        },
        "named_works": {"flagged": False, "unmatched": []},
        "named_authors": {"flagged": False, "unmatched": []},
    }
    record = {"record_id": "response", "owner": "alice", "response_id": "job", "question": "Question",
        "text": "Answer (Derrida, Margins 3)", "raw_answer": "Answer [[E1]]",
        "evidence_warnings": warnings_payload,
        "research_thread": {"thread_id": thread_id, "turn_id": turn["turn_id"], "attempt": 1},
        "evidence": [
            {"evidence_id": "E1", "collection": "c", **cite,
             "record": {"record_id": "r1", "record_revision": 2, "source_document_id": "doc-1", "printed_page_start": 3, "text": "SECRET PASSAGE"}},
            {"evidence_id": "E2", "collection": "c", **cite, "record": {"record_id": "r2", "text": "uncited"}},
        ]}
    monkeypatch.setattr(routes, "rag_jobs", SimpleNamespace(get=lambda _: (_ for _ in ()).throw(KeyError("job"))))
    monkeypatch.setattr(routes, "response_store", SimpleNamespace(get_record=lambda *_: record))
    monkeypatch.setattr(routes, "request_user", lambda _: SimpleNamespace(username="alice", role="researcher"))
    export = routes.export_thread(thread_id, None)
    assert "SECRET PASSAGE" not in str(export)
    first, second = export["turns"]
    assert first["research_run_id"] == "job" and first["answer"] == "Answer (Derrida, Margins 3)"
    assert first["references"] == [{"evidence_id": "E1", "collection": "c", "record_id": "r1", "record_revision": 2, "source_document_id": "doc-1",
        **cite, "mla_citation": None, "mla_in_text": None, "locator": {"printed_page_start": 3}}]
    assert second["status"] == "failed" and not second["answer_available"] and second["references"] == []
    # The flag-only payload rides the run's stored result verbatim; a turn
    # without one (older answer, failed turn) carries None and claims nothing.
    assert first["evidence_warnings"] == warnings_payload
    assert second["evidence_warnings"] is None
    assert export["works_cited"] == ["Derrida, Jacques. Margins."]
    assert export["format"] == "derridai-research-thread-export-v3"
    monkeypatch.setattr(routes, "request_user", lambda _: SimpleNamespace(username="bob", role="researcher"))
    with pytest.raises(HTTPException) as exc:
        routes.export_thread(thread_id, None)
    assert exc.value.status_code == 404
    assert non_admin_route_allowed("researcher", "/api/research/threads/t/export", "GET")
    assert not non_admin_route_allowed("researcher", "/api/research/threads/t/export", "POST")


def test_patch_pins_only_the_owners_thread(store, monkeypatch):
    from app.routers import research_threads as routes
    from fastapi import HTTPException
    thread_id = store.create_thread("alice")["thread_id"]
    monkeypatch.setattr(routes, "request_user", lambda _: SimpleNamespace(username="alice", role="researcher"))
    assert routes.patch_thread(thread_id, routes.ThreadPatch(pinned=True), None)["pinned_at"]
    assert store.get_thread(thread_id, "alice")["archived_at"] is None
    monkeypatch.setattr(routes, "request_user", lambda _: SimpleNamespace(username="bob", role="researcher"))
    with pytest.raises(HTTPException) as exc:
        routes.patch_thread(thread_id, routes.ThreadPatch(pinned=False), None)
    assert exc.value.status_code == 404 and store.get_thread(thread_id, "alice")["pinned_at"]


def test_mirror_prefers_the_delivered_result_and_falls_back_to_the_explicit_query(store) -> None:
    """The reconcile shape derives the retrieval query from the job result; the
    worker's bounded delivery carries it explicitly.

    Why: the worker's terminal delivery excludes the job result, so the mirror
    could not see query_metadata.prompt_query and production turns kept the
    column NULL — only a reconcile-driven sync (which delivers the full job)
    ever filled it. The delivery now carries the query explicitly.
    """
    jobs = FakeJobs()
    job = research_threads.start_run(jobs, _body(), owner="alice")
    research_threads.sync_turn_from_job({
        **job, "status": "completed",
        "result": {"query_metadata": {"prompt_query": "standalone from the result"}},
    })
    assert store.get_turn(job["turn_id"], "alice")["contextualized_query"] == "standalone from the result"

    second = research_threads.start_run(jobs, _body("And Levinas?"), owner="alice", thread_id=job["thread_id"])
    research_threads.sync_turn_from_job(
        {**second, "status": "completed"},
        contextualized_query="standalone from the delivery",
    )
    assert store.get_turn(second["turn_id"], "alice")["contextualized_query"] == "standalone from the delivery"


def test_worker_terminal_delivery_mirrors_the_retrieval_query(store, monkeypatch) -> None:
    """A real worker's bounded terminal delivery still mirrors the retrieval query.

    How: a real RAGJobManager runs its real worker on a stubbed pipeline, the
    turn is bound through the real store, and the mirrored column must equal
    the pipeline's standalone retrieval question — the production path the
    column-NULL gap lived in.
    """
    from app.concurrency import ConcurrencyCoordinator
    from app.jobs import job_rag
    from app.jobs.job_rag import RAGJobManager

    monkeypatch.setattr(job_rag, "capacity_coordinator", ConcurrencyCoordinator())
    manager = RAGJobManager(SimpleNamespace(), ollama_max_concurrent=1)
    monkeypatch.setattr(manager, "_persist_job", lambda job_id: None)

    query = "What does Derrida mean by the trace?"
    monkeypatch.setattr(job_rag, "run_rag_pipeline", lambda body, store_arg, **kwargs: {
        "answer": "Synthetic answer grounded in the retrieved evidence.",
        "query_metadata": {"prompt_query": query, "prompt_query_fr": None},
        "warnings": [],
        "stages": [],
    })
    monkeypatch.setattr(
        job_rag, "build_research_trace",
        lambda **kwargs: SimpleNamespace(model_dump=lambda **_kwargs: {"trace": "stub"}),
    )

    class HealthyStore:
        def cache_rag_response(self, **kwargs):
            return {"record_id": "rec-mirror"}

    manager._store = HealthyStore()

    thread = store.create_thread("alice")
    turn, _ = store.append_turn(thread["thread_id"], "alice", "Q")
    job_id = "mirror-job"
    body = _body(
        "Q", provider="openai", model="test-model", source_collection="corpus",
        locales=["en"], search_types=["lexical"], k=1, fetch_k=1,
        reranker="none", query_decomposition=False, provider_profile_id="profile-mirror",
    )
    research_threads.bind_job(turn["turn_id"], "alice", job_id)
    with manager._lock:
        manager._jobs[job_id] = {
            "id": job_id, "type": "rag", "mode": "rag",
            "provider": body.provider, "model": body.model,
            "provider_profile_id": body.provider_profile_id,
            "source_collection": body.source_collection, "prompt": body.prompt,
            "owner": "alice", "turn_id": turn["turn_id"],
            "status": "queued", "created_at": "2027-01-01T00:00:00+00:00",
            "started_at": None, "finished_at": None,
            "total": 8, "completed": 0, "failed": 0,
            "cancel_requested": False, "cancel_requested_at": None,
            "stage": "queued", "stage_detail": "",
            "request": {}, "scheduling": {}, "events": [], "result": None,
        }

    manager._run(job_id, body)

    done = store.get_turn(turn["turn_id"], "alice")
    assert done["status"] == "completed"
    assert done["contextualized_query"] == query
