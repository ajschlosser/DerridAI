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

"""T29 acceptance: one answer is one advisory item, under one stable identity.

Why: the same prior answer can reach the generator through the thread history
(whose items name the producing RUN) and through response memory (whose rows
are keyed by the saved RESPONSE's record id). Without one stable identity the
same answer occupies two advisory channels, and reranking silently dropped the
identity it reordered. Deduplication must be by identity — never by text, and
never dependent on the evidence packet — and derived scores must stay off
authoritative Record fields.

How: real SQLite thread store and system repository; the memory pipeline
resolves through the real built-in assignment; ranking is a supplied callable,
so every route is deterministic. No model calls, no timing races.
"""
from __future__ import annotations

import sys
from copy import deepcopy
from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app.persistence import SQLiteSystemRepository  # noqa: E402
from app.pipelines.defaults import built_in_assignment, built_in_pipeline  # noqa: E402
from app.pipelines.service import pipeline_hash  # noqa: E402
from app.research import research_memory as rm  # noqa: E402
from app.research.research_context import (  # noqa: E402
    ThreadContextPolicy,
    select_thread_context,
)
from app.research.research_thread_store import ResearchThreadStore  # noqa: E402

OWNER = "alice"


def _pipeline_resolver(feature: str):
    assignment = built_in_assignment(feature)
    assert assignment is not None
    pipeline = built_in_pipeline(assignment.pipeline_id, assignment.pipeline_version)
    assert pipeline is not None
    return {
        "pipeline": pipeline.model_dump(mode="json"),
        "pipeline_hash": pipeline_hash(pipeline),
    }


class FakeResponseIndex:
    def __init__(self, hits):
        self.hits = hits

    def sync(self, system_store):
        pass

    def similar(self, question, **kwargs):
        return self.hits


@pytest.fixture()
def repo(tmp_path: Path) -> SQLiteSystemRepository:
    return SQLiteSystemRepository(tmp_path / "system.sqlite3")


def _completed_turn(store: ResearchThreadStore, thread_id: str, question: str,
                    answer: str, job_id: str, record_id: str) -> dict[str, Any]:
    """One completed turn bound to a job whose answer is saved under record_id."""
    turn, _ = store.append_turn(thread_id, OWNER, question)
    store.bind_job(turn["turn_id"], OWNER, job_id=job_id, research_run_id=job_id)
    store.complete_turn(
        turn["turn_id"], OWNER, research_run_id=job_id, response_record_id=record_id
    )
    return store.get_turn(turn["turn_id"], OWNER)


def _thread_store(tmp_path) -> ResearchThreadStore:
    return ResearchThreadStore(tmp_path / "threads.sqlite3")


def test_one_answer_via_explicit_recent_and_response_memory_is_one_item(tmp_path, repo) -> None:
    """The same answer supplied through explicit history, recent history and
    semantic response memory yields ONE eligible advisory item: the thread
    packet supplies it, and response memory recognises it under either of its
    two identities and steps aside. No evidence or binding is touched."""
    store = _thread_store(tmp_path)
    thread = store.create_thread(OWNER)
    first = _completed_turn(store, thread["thread_id"], "What is the trace?",
                            "The trace is never absent.", "job-1", "rec-1")
    current, _ = store.append_turn(thread["thread_id"], OWNER, "And the supplement?")
    # The live job names its own turn, as the real manager's payloads do.
    jobs = {"job-1": {"id": "job-1", "owner": OWNER, "turn_id": first["turn_id"],
                      "status": "completed",
                      "result": {"answer": "The trace is never absent."}}}

    # Route 1: explicit history. The item carries both identities.
    explicit = select_thread_context(
        store, current["turn_id"], OWNER, jobs.__getitem__,
        explicit_turn_ids=[first["turn_id"]],
    )
    explicit_item = next(i for i in explicit.items if i.role == "assistant")
    assert (explicit_item.response_id, explicit_item.record_id) == ("job-1", "rec-1")

    # Route 2: recent history (automatic selection) — the same stable identity.
    recent = select_thread_context(store, current["turn_id"], OWNER, jobs.__getitem__)
    recent_item = next(i for i in recent.items if i.role == "assistant")
    assert (recent_item.response_id, recent_item.record_id) == ("job-1", "rec-1")

    # Route 3: semantic response memory. The row is keyed by the record id and
    # carries the producing run id; the thread history already supplies the
    # answer under its run id, which is what the run passes as excluded.
    repo.put_response_memory({
        "response_id": "rec-1", "run_id": "job-1", "owner": OWNER,
        "question": "What is the trace?", "answer": "The trace is never absent.",
    })
    repo.record_response_memory_grade("rec-1", {"overall": 8.0, "grader_model": "judge"})
    evidence = [{"evidence_id": "E1", "record": {"record_id": "r1", "record_revision": 1}}]
    evidence_before = deepcopy(evidence)
    for excluded in (["job-1"], ["rec-1"]):
        response_text, claim_text, detail = rm.memory_guidance(
            "And the supplement?",
            use_responses=True,
            use_claims=False,
            owner=OWNER,
            evidence=evidence,
            system_store=repo,
            response_index_factory=lambda: FakeResponseIndex(
                [{"response_id": "rec-1", "similarity": 0.9}]
            ),
            claim_index_factory=lambda: None,
            pipeline_resolver=_pipeline_resolver,
            excluded_response_ids=excluded,
        )
        assert response_text == "" and claim_text == ""
        assert detail["response_ids"] == []
        assert detail["duplicate_advisory_items_skipped"] == 1
    # Advisory history is deduplicated independently of evidence: the packet
    # is untouched, and no claim or support binding was created.
    assert evidence == evidence_before
    assert detail["claim_mode"] == "off"
    # One answer, one eligible advisory item across all three routes.
    assert len(explicit.items) == 2 and len(recent.items) == 2
    assert detail["response_count"] == 0


def test_distinct_answers_with_equal_text_both_survive(repo) -> None:
    """Deduplication is by identity, never by text: two genuinely distinct
    answers with equal wording both steer, while a repeated identity inside
    one selection is taken once."""
    for response_id, run_id in (("rec-1", "job-1"), ("rec-2", "job-2")):
        repo.put_response_memory({
            "response_id": response_id, "run_id": run_id, "owner": OWNER,
            "question": "What is the trace?", "answer": "Identical wording, distinct answers.",
        })
        repo.record_response_memory_grade(response_id, {"overall": 8.0})
    response_text, _, detail = rm.memory_guidance(
        "What is the trace?",
        use_responses=True,
        use_claims=False,
        owner=OWNER,
        evidence=[],
        system_store=repo,
        response_index_factory=lambda: FakeResponseIndex([
            {"response_id": "rec-1", "similarity": 0.9},
            {"response_id": "rec-2", "similarity": 0.8},
        ]),
        claim_index_factory=lambda: None,
        pipeline_resolver=_pipeline_resolver,
    )
    assert detail["response_ids"] == ["rec-1", "rec-2"]
    assert response_text.count("Identical wording, distinct answers.") == 2

    # A duplicate hit for one identity within a single selection is one item.
    _, _, repeated = rm.memory_guidance(
        "What is the trace?",
        use_responses=True,
        use_claims=False,
        owner=OWNER,
        evidence=[],
        system_store=repo,
        response_index_factory=lambda: FakeResponseIndex([
            {"response_id": "rec-1", "similarity": 0.9},
            {"response_id": "rec-1", "similarity": 0.9},
        ]),
        claim_index_factory=lambda: None,
        pipeline_resolver=_pipeline_resolver,
    )
    assert repeated["response_ids"] == ["rec-1"]
    assert repeated["duplicate_advisory_items_skipped"] == 1


def test_legacy_rows_without_a_run_identity_are_still_dedupable_by_record(repo) -> None:
    """Rows written before the run identity existed carry none — honestly
    absent — and are excluded by their record identity, never invented ones."""
    repo.put_response_memory({
        "response_id": "rec-old", "owner": OWNER,
        "question": "Old question", "answer": "Old answer.",
    })
    repo.record_response_memory_grade("rec-old", {"overall": 8.0})
    index = lambda: FakeResponseIndex([{"response_id": "rec-old", "similarity": 0.9}])  # noqa: E731
    _, _, kept = rm.memory_guidance(
        "Old question", use_responses=True, use_claims=False, owner=OWNER,
        evidence=[], system_store=repo, response_index_factory=index,
        claim_index_factory=lambda: None, pipeline_resolver=_pipeline_resolver,
    )
    assert kept["response_ids"] == ["rec-old"]
    _, _, dropped = rm.memory_guidance(
        "Old question", use_responses=True, use_claims=False, owner=OWNER,
        evidence=[], system_store=repo, response_index_factory=index,
        claim_index_factory=lambda: None, pipeline_resolver=_pipeline_resolver,
        excluded_response_ids=["rec-old"],
    )
    assert dropped["response_ids"] == [] and dropped["duplicate_advisory_items_skipped"] == 1
    # The stored row gains no fabricated run identity.
    assert repo.get_response_memory("rec-old", owner=OWNER).get("run_id") is None


def _ranked_history(tmp_path):
    """Three completed prior turns plus the current turn, with distinct
    run/record identities for every answer."""
    store = _thread_store(tmp_path)
    thread = store.create_thread(OWNER)
    turns = [
        _completed_turn(store, thread["thread_id"], "First question?", "First answer.",
                        "job-1", "rec-1"),
        _completed_turn(store, thread["thread_id"], "Second question?", "Second answer.",
                        "job-2", "rec-2"),
        _completed_turn(store, thread["thread_id"], "Third question?", "Third answer.",
                        "job-3", "rec-3"),
    ]
    current, _ = store.append_turn(thread["thread_id"], OWNER, "What about him?")
    answers = {1: "First answer.", 2: "Second answer.", 3: "Third answer."}
    jobs = {
        f"job-{index}": {
            "id": f"job-{index}", "owner": OWNER, "turn_id": turns[index - 1]["turn_id"],
            "status": "completed",
            "result": {"answer": answers[index]},
        }
        for index in answers
    }
    return store, turns, current, jobs


def test_pinned_previous_is_never_reranked_and_identity_survives_rerank(tmp_path) -> None:
    """The preceding turn is pinned before any ranking and is never a ranking
    input; ranked candidates keep their turn, run and record identities
    through reranking, and the relevance rank becomes part of the history."""
    store, turns, current, jobs = _ranked_history(tmp_path)
    before = deepcopy(jobs)
    seen: list[tuple[str, list[str]]] = []

    def rank(query, texts):
        seen.append((query, texts))
        # texts are the two older turns in reverse-chronological order:
        # [second question, first question]. Give the FIRST turn the best score.
        return [0.1, 0.9], "local/test-model"

    packet = select_thread_context(
        store, current["turn_id"], OWNER, jobs.__getitem__,
        policy=ThreadContextPolicy(max_turns=2), rank_older=rank,
    )
    assert seen and seen[0][0] == "What about him?"
    # The pinned preceding turn (third question) is never a ranking input.
    assert not any("Third question?" in text for text in seen[0][1])
    # Selected: the pinned turn plus the most relevant older turn (first).
    assert packet.snapshot()["selected_turn_ids"] == [turns[0]["turn_id"], turns[2]["turn_id"]]
    assert packet.snapshot()["strategy"] == "previous_and_semantic"
    assert packet.snapshot()["ranking_model"] == "local/test-model"
    ranked = [item for item in packet.items if item.source == "semantic"]
    assert {item.ordinal for item in ranked} == {1}
    assert [item.rank for item in ranked] == [1, 1]
    pinned = [item for item in packet.items if item.turn_id == turns[2]["turn_id"]]
    assert all(item.source == "immediate_previous" and item.rank is None for item in pinned)
    # Identities survive reranking: the ranked turn keeps run AND record id.
    assistant = next(item for item in ranked if item.role == "assistant")
    assert (assistant.response_id, assistant.record_id) == ("job-1", "rec-1")
    pinned_assistant = next(item for item in pinned if item.role == "assistant")
    assert (pinned_assistant.response_id, pinned_assistant.record_id) == ("job-3", "rec-3")
    # Ranking reordered candidates; it did not mutate the job payloads.
    assert jobs == before


def test_rerank_failover_declares_recent_fallback_and_keeps_identity(tmp_path) -> None:
    """When ranking is unavailable the declared recent fallback takes over:
    the route and the warning are visible, ranks stay unset, and identities
    are intact."""
    store, turns, current, jobs = _ranked_history(tmp_path)
    packet = select_thread_context(
        store, current["turn_id"], OWNER, jobs.__getitem__,
        policy=ThreadContextPolicy(max_turns=2),
        rank_older=lambda *_: (None, "local/test"),
    )
    assert packet.snapshot()["strategy"] == "previous_and_recent_fallback"
    assert "semantic_selection_unavailable_using_recent_turns" in packet.warnings
    # The attempted ranker stays visible even though no score came back: the
    # history records what was tried, not only what succeeded.
    assert packet.snapshot()["ranking_model"] == "local/test"
    assert [item.ordinal for item in packet.items] == [2, 2, 3, 3]
    assert all(item.rank is None for item in packet.items)
    assert all(item.source in ("immediate_previous", "recent_fallback") for item in packet.items)
    assistants = {item.ordinal: item for item in packet.items if item.role == "assistant"}
    assert (assistants[3].response_id, assistants[3].record_id) == ("job-3", "rec-3")
    assert (assistants[2].response_id, assistants[2].record_id) == ("job-2", "rec-2")


def test_derived_scores_never_become_intrinsic_fields(tmp_path, repo) -> None:
    """Selection produces advisory ranks and similarities only: packet items
    carry no score field, snapshots carry none, job payloads are untouched,
    stored rows gain no score, and the claim projection stays score-free."""
    from app import claim_memory

    store, _turns, current, jobs = _ranked_history(tmp_path)
    before = deepcopy(jobs)
    packet = select_thread_context(
        store, current["turn_id"], OWNER, jobs.__getitem__,
        policy=ThreadContextPolicy(max_turns=3),
        rank_older=lambda *_: ([0.5, 0.25], "local/test"),
    )
    assert jobs == before
    expected_fields = {"turn_id", "ordinal", "role", "text", "source",
                       "response_id", "record_id", "rank"}
    for item in packet.items:
        assert {field.name for field in fields(item)} == expected_fields
        assert item.rank is None or (isinstance(item.rank, int) and not isinstance(item.rank, bool))
    for entry in packet.snapshot()["items"]:
        assert not ({"similarity", "score", "mmr_score", "diversity_score"} & set(entry))

    # Response memory: similarity rides the advisory item, never the stored row.
    repo.put_response_memory({
        "response_id": "rec-1", "run_id": "job-1", "owner": OWNER,
        "question": "First question?", "answer": "First answer.",
    })
    repo.record_response_memory_grade("rec-1", {"overall": 8.0})
    selection = rm.select_prior_responses(
        "First question?", owner=OWNER, system_store=repo,
        index_factory=lambda: FakeResponseIndex([{"response_id": "rec-1", "similarity": 0.9}]),
    )
    assert selection["items"][0]["similarity"] == 0.9
    assert "similarity" not in repo.get_response_memory("rec-1", owner=OWNER)

    # Claim memory projection: fixed metadata fields, no derived scores.
    entry = {
        "claim_id": "c1", "claim_text": "A validated claim.", "owner": OWNER,
        "run_id": "job-1", "validated_by": "rev", "validated_at": "2026-01-01T00:00:00+00:00",
        "support": [{"record_id": "r1", "record_revision": 1, "relation": "supports"}],
    }
    projection = claim_memory._projection(entry)
    assert set(projection) == {"claim_id", "owner", "run_id", "validated_by",
                               "validated_at", "support_json", "claim_text"}


class _ReviewStore:
    """Validated claims citing one Record, at the revisions under test."""

    def __init__(self, bindings):
        self.bindings = bindings

    def list_claim_support_bindings_for_record(self, record_id, owner=None, limit=200):
        return [dict(binding) for binding in self.bindings]

    def get_generated_claim(self, claim_id, owner=None):
        return {
            "claim_id": claim_id,
            "claim_text": "Hospitality is never simple.",
            "validation_status": "validated",
            "validated_by": "reviewer",
            "validated_at": "2026-01-01T00:00:00+00:00",
        }


def _citing(store, record, binding):
    from app import claim_memory

    review = _ReviewStore([binding])
    items = claim_memory.validated_claims_citing(review, record)
    assert len(items) == 1
    return items[0]


def test_record_review_surfaces_revision_warnings() -> None:
    """Wherever related claims are shown, a revision contradiction is stated
    explicitly: a moved Record names both revisions, an undeclared current
    revision is a visible failure, a matching pin carries no warning, and a
    binding without a pin keeps the separate unresolved question."""
    record = {"record_id": "r1", "record_revision": 9, "source_document_id": "doc-a",
              "text": "Hospitality is never simple."}
    binding = {"claim_id": "c1", "record_id": "r1", "record_revision": 1,
               "relation": "supports", "source_document_id": "doc-a"}

    moved = _citing(_ReviewStore([]), record, binding)
    assert moved["binding_status"] == "stale"
    assert "pinned revision 1" in moved["revision_warning"]
    assert "current revision 9" in moved["revision_warning"]
    # The structured facts let the UI render the warning in its own locale
    # instead of quoting the English prose.
    assert moved["revision_warning_kind"] == "moved"
    assert moved["current_record_revision"] == 9

    undeclared = _citing(_ReviewStore([]), {"record_id": "r1", "source_document_id": "doc-a",
                                            "text": "Hospitality is never simple."}, binding)
    assert undeclared["binding_status"] == "stale"
    assert "declares no current revision" in undeclared["revision_warning"]
    assert undeclared["revision_warning_kind"] == "undeclared"
    assert undeclared["current_record_revision"] is None

    current = _citing(_ReviewStore([]), record, {**binding, "record_revision": 9})
    assert current["binding_status"] == "current"
    assert current["revision_warning"] is None
    assert current["revision_warning_kind"] is None

    unpinned = _citing(_ReviewStore([]), record, {key: value for key, value in binding.items()
                                                  if key != "record_revision"})
    assert unpinned["binding_status"] == "unresolved"
    # No pin was recorded: currency is the resolver's separate question, and
    # the revision note must not blur it.
    assert unpinned["revision_warning"] is None
    assert unpinned["revision_warning_kind"] is None