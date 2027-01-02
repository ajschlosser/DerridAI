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

"""Evidence warnings (§15 item 4): the rules, the stored payload, the read paths.

Why: the warnings are flag-only facts about an answer's evidence, computed
once at generation time and stored with the run under a versioned contract.
The rule thresholds need boundary coverage, the read paths must carry the
payload verbatim, and an answer saved before the contract exists must stay
unflagged and must never claim it was checked.

How: pure computation tests pin the narrow-evidence thresholds and the named
work/author matching (reviewed assertions and unreviewed projections alike);
a cache-write test pins the persisted field; the saved-turn path pins the
verbatim carry.
"""

from __future__ import annotations

from typing import Any

from app.chroma_store import ChromaStore
from app.research.research_evidence_warnings import (
    EVIDENCE_WARNINGS_CONTRACT,
    compute_evidence_warnings,
)
from app.research.research_turn_results import saved_turn_result

SUMMARIES = [
    {"scope_label": "Of Grammatology", "source_authors": ["Jacques Derrida"]},
    {"scope_label": "Margins of Philosophy", "source_authors": ["Jacques Derrida"]},
]


def _evidence(*triples: tuple[str, str, str]) -> list[dict[str, Any]]:
    return [
        {"evidence_id": tag, "record": {"record_id": record_id, "work": work}}
        for tag, record_id, work in triples
    ]


def _warnings(
    answer_text: str,
    evidence: list[dict[str, Any]],
    request_text: str = "",
) -> dict[str, Any]:
    return compute_evidence_warnings(
        answer_text=answer_text,
        evidence=evidence,
        request_text=request_text,
        work_summaries=SUMMARIES,
    )


# --- Narrow evidence ---------------------------------------------------------


def test_narrow_evidence_flags_concentration_over_half() -> None:
    payload = _warnings(
        "One [[E0]] two [[E0]] three [[E0]] four [[E1]] five [[E2]].",
        _evidence(
            ("E0", "r1", "Of Grammatology"),
            ("E1", "r2", "Margins of Philosophy"),
            ("E2", "r3", "Another Work"),
        ),
    )
    narrow = payload["narrow_evidence"]
    assert narrow["flagged"] is True
    assert narrow["reason"] == "concentration"
    assert narrow["citation_count"] == 5
    assert narrow["distinct_records"] == 3
    assert narrow["dominant_record_id"] == "r1"
    assert narrow["dominant_citations"] == 3


def test_narrow_evidence_does_not_flag_at_exact_half() -> None:
    payload = _warnings(
        "One [[E0]] two [[E1]] three [[E0]] four [[E1]].",
        _evidence(("E0", "r1", "W"), ("E1", "r2", "W2")),
    )
    narrow = payload["narrow_evidence"]
    assert narrow["flagged"] is False
    assert narrow["citation_count"] == 4
    assert narrow["distinct_records"] == 2


def test_single_distinct_record_flags_below_the_three_citation_gate() -> None:
    payload = _warnings("One [[E0]] two [[E0]].", _evidence(("E0", "r1", "W")))
    narrow = payload["narrow_evidence"]
    assert narrow["flagged"] is True
    assert narrow["reason"] == "single_source"
    assert narrow["citation_count"] == 2
    assert narrow["distinct_records"] == 1


def test_no_citations_never_flags() -> None:
    payload = _warnings("No markers here.", _evidence(("E0", "r1", "W")))
    assert payload["narrow_evidence"]["flagged"] is False
    assert payload["narrow_evidence"]["citation_count"] == 0


def test_marker_ids_count_once_per_marker() -> None:
    # [[E0, E0]] counts E0 once; [[E0, E1]] counts both.
    payload = _warnings(
        "Same [[E0, E0]] and pair [[E0, E1]].",
        _evidence(("E0", "r1", "W"), ("E1", "r2", "W2")),
    )
    narrow = payload["narrow_evidence"]
    assert narrow["citation_count"] == 3
    # r1 holds 2 of 3: past half, so the flag is concentration.
    assert narrow["reason"] == "concentration"


def test_unresolvable_markers_do_not_contribute() -> None:
    payload = _warnings(
        "Ghost [[E9]] plus three [[E0]] [[E0]] [[E0]].",
        _evidence(("E0", "r1", "W")),
    )
    narrow = payload["narrow_evidence"]
    assert narrow["citation_count"] == 3
    assert narrow["flagged"] is True
    assert narrow["reason"] == "single_source"


def test_only_unresolvable_markers_flag_nothing() -> None:
    payload = _warnings("Ghost [[E9]] alone.", [])
    assert payload["narrow_evidence"]["flagged"] is False
    assert payload["narrow_evidence"]["citation_count"] == 0


# --- Named works and authors ---------------------------------------------------


def test_named_work_is_matched_when_a_cited_record_belongs_to_it() -> None:
    payload = _warnings(
        "One [[E0]].",
        _evidence(("E0", "r1", "Of Grammatology")),
        request_text="What does Of Grammatology say about the trace?",
    )
    assert payload["named_works"]["flagged"] is False
    assert payload["named_works"]["unmatched"] == []


def test_named_work_without_a_cited_match_is_flagged_by_name() -> None:
    payload = _warnings(
        "One [[E0]].",
        _evidence(("E0", "r1", "Margins of Philosophy")),
        request_text="What does Of Grammatology say about the trace?",
    )
    assert payload["named_works"]["flagged"] is True
    assert payload["named_works"]["unmatched"] == ["Of Grammatology"]


def test_named_author_matches_unreviewed_projection_fields() -> None:
    # "Derrida" is named; the cited record carries him as position holder
    # through the unreviewed top-level projection.
    payload = _warnings(
        "One [[E0]].",
        [
            {
                "evidence_id": "E0",
                "record": {
                    "record_id": "r1",
                    "work": "W",
                    "position_holder": "Jacques Derrida",
                },
            }
        ],
        request_text="About Derrida",
    )
    assert payload["named_authors"]["flagged"] is False
    assert payload["named_authors"]["unmatched"] == []


def test_named_author_matches_reviewed_assertion() -> None:
    record = {
        "record_id": "r1",
        "work": "W",
        "field_assertions": {
            "speaker": [
                {
                    "assertion_id": "a1",
                    "field_id": "derridai.speaker",
                    "field_name": "speaker",
                    "record_id": "r1",
                    "value": "Jacques Derrida",
                    "derivation_method": "model",
                    "evaluation_status": "value_supported",
                    "authority_status": "human_confirmed",
                    "value_status": "present",
                    "record_revision": 1,
                }
            ]
        },
        "current_field_assertions": {"speaker": "a1"},
    }
    payload = _warnings(
        "One [[E0]].",
        [{"evidence_id": "E0", "record": record}],
        request_text="About Derrida",
    )
    assert payload["named_authors"]["flagged"] is False


def test_named_author_without_a_cited_match_is_flagged_by_name() -> None:
    payload = _warnings(
        "One [[E0]].",
        _evidence(("E0", "r1", "W")),
        request_text="About Derrida",
    )
    assert payload["named_authors"]["flagged"] is True
    assert payload["named_authors"]["unmatched"] == ["Jacques Derrida"]


def test_payload_carries_the_versioned_contract() -> None:
    payload = _warnings("One [[E0]].", _evidence(("E0", "r1", "W")))
    assert payload["contract"] == EVIDENCE_WARNINGS_CONTRACT


# --- Storage and read paths ----------------------------------------------------


def test_cache_record_carries_the_stored_payload() -> None:
    store = object.__new__(ChromaStore)
    store.ensure_response_cache = lambda: {}
    captured: list[dict[str, Any]] = []

    def fake_upsert_many(collection_name: str, records: list[dict[str, Any]], **kwargs: Any):
        assert collection_name == "_response_cache"
        captured.extend(records)
        return {"count": len(records)}

    store.upsert_many = fake_upsert_many
    payload = _warnings("One [[E0]].", _evidence(("E0", "r1", "W")))
    store.cache_rag_response(
        job_id="job-1",
        owner="alice",
        request={"prompt": "Question"},
        result={
            "prompt": "Question",
            "answer": "One [[E0]].",
            "raw_answer": "One [[E0]].",
            "evidence": _evidence(("E0", "r1", "W")),
            "collections": [],
            "evidence_warnings": payload,
        },
        created_at="2027-01-02T00:00:00Z",
    )
    assert len(captured) == 1
    assert captured[0]["evidence_warnings"] == payload


def test_saved_turn_result_carries_the_payload_and_absence_stays_absent() -> None:
    turn = {
        "thread_id": "thr-1",
        "turn_id": "rtt-1",
        "ordinal": 1,
        "attempt": 1,
        "research_run_id": "job-1",
        "response_record_id": "rag-response::job-1",
        "user_question": "Question",
    }
    audit = {"thread_id": "thr-1", "turn_id": "rtt-1", "attempt": 1}
    payload = _warnings("One [[E0]].", _evidence(("E0", "r1", "W")))

    class FakeCache:
        def __init__(self, record: dict[str, Any] | None) -> None:
            self.record = record

        def get_record(self, collection: str, record_id: str) -> dict[str, Any] | None:
            assert collection == "_response_cache"
            assert record_id == "rag-response::job-1"
            return self.record

        @staticmethod
        def _is_missing_collection_error(exc: Exception) -> bool:
            return False

    base = {
        "record_id": "rag-response::job-1",
        "owner": "alice",
        "response_id": "job-1",
        "question": "Question",
        "text": "One [[E0]].",
        "research_thread": audit,
    }
    with_payload = saved_turn_result(turn, "alice", FakeCache(dict(base, evidence_warnings=payload)))
    assert with_payload["result"]["evidence_warnings"] == payload
    without = saved_turn_result(turn, "alice", FakeCache(dict(base)))
    assert without["result"]["evidence_warnings"] is None