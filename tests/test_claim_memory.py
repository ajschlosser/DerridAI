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

"""Validated-claim memory: human validation feeds a derived, advisory vector projection."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app import claim_memory  # noqa: E402
from app.routers import derridai as routes  # noqa: E402
from app.system_store import system_store  # noqa: E402


class FakeIndex:
    def __init__(self):
        self.rows = {}

    def upsert(self, entry):
        self.rows[entry["claim_id"]] = entry

    def remove(self, claim_id):
        self.rows.pop(claim_id, None)


def _user(name="ann", role="user"):
    return SimpleNamespace(username=name, role=role)


def _request(user):
    return SimpleNamespace(state=SimpleNamespace(user=user), headers={}, cookies={})


@pytest.fixture()
def claim(monkeypatch):
    fake = FakeIndex()
    monkeypatch.setattr(routes, "_claim_memory", lambda: fake)
    monkeypatch.setattr(routes, "request_user", lambda request: request.state.user)
    payload = {"claim_id": "c-1", "claim_text": "Presence is deferred.", "owner": "ann", "validation_status": "unvalidated", "created_at": "2026-01-01T00:00:00+00:00"}
    system_store.put_generated_claim(payload)
    system_store.put_claim_support_binding({
        "support_binding_id": "s-c-1",
        "claim_id": "c-1",
        "owner": "ann",
        "record_id": "r1",
        "record_revision": 1,
        "relation": "supports",
        "citation": {"inline": "(Derrida, 1)"},
        "validation_status": "unvalidated",
    })
    return fake, payload


def test_validating_a_claim_projects_it_with_the_reviewers_identity(claim):
    fake, _ = claim
    record = {
        "record_id": "r1", "record_revision": 1, "source_document_id": "d1",
        "field_assertions": {"speaker": [{
            "assertion_id": "a1", "field_id": "speaker", "field_name": "speaker", "record_id": "r1",
            "value": "Derrida", "derivation_method": "model", "evaluation_status": "value_supported",
            "authority_status": "human_confirmed", "value_status": "present", "record_revision": 1,
        }]},
        "current_field_assertions": {"speaker": "a1"},
    }
    result = routes.set_claim_validation("c-1", {"status": "validated", "record": record}, _request(_user()))
    assert result["projection"]["status"] == "indexed"
    assert result["claim"]["validated_by"] == "ann"
    assert system_store.get_generated_claim("c-1", owner="ann")["validation_status"] == "validated"
    assert "c-1" in fake.rows


def test_rejecting_or_reopening_removes_the_projection(claim):
    fake, _ = claim
    routes.set_claim_validation("c-1", {"status": "validated"}, _request(_user()))
    routes.set_claim_validation("c-1", {"status": "rejected"}, _request(_user()))
    assert "c-1" not in fake.rows
    assert system_store.get_generated_claim("c-1", owner="ann")["validation_status"] == "rejected"


def test_projection_failure_is_reported_but_the_audit_decision_stands(claim, monkeypatch):
    def boom():
        raise RuntimeError("chroma down")

    monkeypatch.setattr(routes, "_claim_memory", boom)
    result = routes.set_claim_validation("c-1", {"status": "validated"}, _request(_user()))
    assert result["projection"]["status"] == "failed" and "chroma down" in result["projection"]["error"]
    assert system_store.get_generated_claim("c-1", owner="ann")["validation_status"] == "validated"


def test_other_users_cannot_validate_someone_elses_claim(claim):
    with pytest.raises(Exception) as info:
        routes.set_claim_validation("c-1", {"status": "validated"}, _request(_user("bob")))
    assert getattr(info.value, "status_code", None) == 404


def test_claim_lookup_returns_authoritative_status_and_respects_owner(claim):
    result = routes.get_claim("c-1", _request(_user()))
    assert result["claim"]["validation_status"] == "unvalidated"

    with pytest.raises(Exception) as info:
        routes.get_claim("c-1", _request(_user("bob")))
    assert getattr(info.value, "status_code", None) == 404


def test_claim_without_usable_support_cannot_be_validated(claim):
    fake, _ = claim
    payload = {
        "claim_id": "c-empty",
        "claim_text": "A claim without bound evidence.",
        "owner": "ann",
        "validation_status": "unvalidated",
        "created_at": "2026-01-01T00:00:00+00:00",
    }
    system_store.put_generated_claim(payload)

    with pytest.raises(Exception) as info:
        routes.set_claim_validation("c-empty", {"status": "validated"}, _request(_user()))

    assert getattr(info.value, "status_code", None) == 422
    assert "support binding" in str(getattr(info.value, "detail", ""))
    assert system_store.get_generated_claim("c-empty", owner="ann")["validation_status"] == "unvalidated"
    assert "c-empty" not in fake.rows


def test_only_validated_claims_are_eligible_and_stale_bindings_are_skipped():
    base = {"claim_id": "c", "claim_text": "X.", "owner": "ann"}
    assert claim_memory.derive_entry({**base, "validation_status": "unvalidated"}, []) is None
    assert claim_memory.derive_entry({**base, "validation_status": "validated"}, []) is None
    assert claim_memory.derive_entry(
        {**base, "validation_status": "validated"},
        [{"claim_id": "c", "record_id": "r1", "relation": "supports", "validation_status": "stale"}],
    ) is None
    entry = claim_memory.derive_entry(
        {**base, "validation_status": "validated"},
        [{"claim_id": "c", "record_id": "r1", "relation": "supports", "validation_status": "stale"},
         {"claim_id": "c", "record_id": "r2", "relation": "supports", "validation_status": "validated"}],
    )
    assert [s["record_id"] for s in entry["support"]] == ["r2"]


def test_similar_hits_are_rejoined_to_authority_and_stale_rows_dropped():
    class Store:
        def get_generated_claim(self, claim_id, owner=None):
            return {"claim_id": claim_id, "claim_text": "Y", "owner": owner,
                    "validation_status": "validated" if claim_id == "live" else "rejected"}

        def list_claim_support_bindings(self, claim_id, owner=None):
            return [{"claim_id": claim_id, "record_id": "r9", "relation": "supports", "validation_status": "validated"}]

    class Index:
        def similar(self, text, **kw):
            return [{"claim_id": "live", "similarity": 0.9, "metadata": {"support_json": '[{"record_id": "r9", "semantic": {"speaker": {"value": "Derrida"}}}]'}},
                    {"claim_id": "dead", "similarity": 0.8, "metadata": {}}]

    out = claim_memory.similar_validated_claims(Index(), Store(), {"claim_id": "c0", "claim_text": "Z"}, owner="ann")
    assert [i["claim_id"] for i in out["items"]] == ["live"]
    assert out["items"][0]["advisory"] is True
    assert out["items"][0]["support"][0]["semantic"]["speaker"]["value"] == "Derrida"


def test_record_review_lists_only_validated_claims_and_flags_stale_support():
    class Store:
        def list_claim_support_bindings_for_record(self, record_id, owner=None, limit=200):
            return [
                {"claim_id": "ok", "record_id": record_id, "record_revision": 3, "relation": "supports",
                 "source_document_id": "doc-1", "citation": {"inline": "(Derrida, 12)"}},
                {"claim_id": "old", "record_id": record_id, "record_revision": 1, "relation": "supports",
                 "source_document_id": "doc-1"},
                {"claim_id": "draft", "record_id": record_id, "record_revision": 3, "relation": "supports",
                 "source_document_id": "doc-1"},
            ]

        def get_generated_claim(self, claim_id, owner=None):
            status = "unvalidated" if claim_id == "draft" else "validated"
            return {"claim_id": claim_id, "claim_text": claim_id, "validation_status": status}

    # The bindings name their source document: under the single-source
    # admission policy (R21) a binding without a source pin cannot validate,
    # so the revision-currency contract is tested with an identified source
    # on both sides.
    items = claim_memory.validated_claims_citing(
        Store(), {"record_id": "r1", "record_revision": 3, "source_document_id": "doc-1"}
    )
    assert {item["claim_id"]: item["binding_status"] for item in items} == {"ok": "current", "old": "stale"}
    assert items[0]["citation"] == {"inline": "(Derrida, 12)"}


# --- Claim provenance persistence (cELF remediation R23) ---------------------
#
# The structured relation persists before presentation: generation identity,
# granularity, text basis, offsets, extraction contract and intended relation
# ride the claim row, and claims with their bindings persist as one
# transaction. A failed write leaves no partial claim and no orphan binding.


def _prov_record(record_id: str, revision: int | None, *, document: str = "doc-a", text: str = "Documentary text.") -> dict:
    record: dict = {
        "record_id": record_id,
        "text": text,
        "source_document_id": document,
        "source_block_ids": ["b1"],
        "source_spans": [{"source_document_id": document, "source_unit_id": "b1", "block_id": "b1"}],
    }
    if revision is not None:
        record["record_revision"] = revision
    return record


def _persist(result: dict, run_id: str) -> dict:
    from app.jobs.job_rag import RAGJobManager

    return RAGJobManager._persist_response_provenance(
        result, run_id=run_id, response_record_id="resp-1", owner="ann",
    )


def test_claim_row_carries_generation_identity_and_extraction_contract():
    result = {
        "raw_answer": "Hospitality exceeds regulation. [[E0]]",
        "evidence": [{"evidence_id": "E0", "record": _prov_record("r1", 7)}],
        "provider": "ollama",
        "model": "test-model",
        "stages": [{"name": "generation", "detail": {"attempts": 2}}],
    }
    outcome = _persist(result, "run-fields")
    assert len(outcome["claims"]) == 1
    claim = outcome["claims"][0]
    assert claim["run_id"] == "run-fields"
    assert claim["response_record_id"] == "resp-1"
    assert claim["owner"] == "ann"
    # D23: immutable model identity when available.
    assert claim["generation_provider"] == "ollama"
    assert claim["generation_model"] == "test-model"
    assert claim["generation_attempt"] == 2
    # Granularity, text basis (D15: raw offsets preferred), grammar and contract versions.
    assert claim["granularity"] == "sentence"
    assert claim["text_basis"] == "raw_answer"
    assert claim["marker_grammar_version"]
    assert claim["extraction_contract"]
    # Offsets name positions in the raw answer.
    raw = result["raw_answer"]
    assert raw[claim["answer_start"] : claim["answer_end"]] == "Hospitality exceeds regulation. "
    # The intended relation is recorded with its basis; a marker's existence
    # is intent, never validation.
    binding = outcome["support_bindings"][0]
    assert binding["relation"] == "supports"
    assert binding["relation_basis"].startswith("marker-grammar:")
    assert claim["validation_status"] == "unvalidated"


def test_trailing_marker_binds_to_the_preceding_claim_sentence():
    """The R23 baseline defect: the trailing citation attached to the next sentence."""
    result = {
        "raw_answer": (
            "Hegel announced the end of philosophy. [[E0]] "
            "But hospitality remains conditional."
        ),
        "evidence": [{"evidence_id": "E0", "record": _prov_record("r1", 7)}],
    }
    outcome = _persist(result, "run-trailing")
    assert len(outcome["claims"]) == 1
    assert outcome["claims"][0]["claim_text"] == "Hegel announced the end of philosophy."
    raw = result["raw_answer"]
    claim = outcome["claims"][0]
    assert raw[claim["answer_start"] : claim["answer_end"]] == "Hegel announced the end of philosophy. "


def test_binding_disabled_still_persists_the_structured_relation():
    """Provenance reads the raw generation; rendering binding is presentation."""
    raw = "Hospitality exceeds regulation. [[E0]]"
    result = {
        # Binding disabled: the stored answer keeps its markers, raw is retained.
        "answer": raw,
        "raw_answer": raw,
        "evidence": [{"evidence_id": "E0", "record": _prov_record("r1", 7)}],
    }
    outcome = _persist(result, "run-binding-off")
    assert len(outcome["claims"]) == 1
    assert outcome["claims"][0]["claim_text"] == "Hospitality exceeds regulation."
    assert outcome["support_bindings"][0]["record_id"] == "r1"


def test_missing_raw_answer_declares_the_rendered_fallback():
    """D15: a historical result without raw text persists, declaring its basis."""
    result = {
        # No raw_answer: the rendered fallback is used and declared.
        "answer": "Hospitality exceeds regulation. [[E0]]",
        "evidence": [{"evidence_id": "E0", "record": _prov_record("r1", 7)}],
    }
    outcome = _persist(result, "run-fallback")
    assert len(outcome["claims"]) == 1
    claim = outcome["claims"][0]
    assert claim["text_basis"] == "rendered_fallback"
    assert result["answer"][claim["answer_start"] : claim["answer_end"]] == (
        "Hospitality exceeds regulation. "
    )


def test_unknown_and_unattachable_markers_stay_visible_as_dispositions():
    result = {
        "raw_answer": "A claim cites nothing [[E99]]. [[E0]]",
        "evidence": [{"evidence_id": "E0", "record": _prov_record("r1", 7)}],
    }
    outcome = _persist(result, "run-dispositions")
    reasons = {item["evidence_id"]: item["reason"] for item in outcome["pin_dispositions"]}
    assert reasons["E99"] == "not_in_evidence"
    # The leading [[E0]] has no preceding claim text; the sentence marker for
    # E0 still binds (first-requested order keeps one disposition per pin).
    assert len(outcome["claims"]) == 1
    assert outcome["support_bindings"][0]["record_id"] == "r1"


def test_unresolved_marker_with_no_claim_is_dispositioned():
    result = {
        "raw_answer": "[[E0]]",
        "evidence": [{"evidence_id": "E0", "record": _prov_record("r1", 7)}],
    }
    outcome = _persist(result, "run-unresolved")
    assert outcome["claims"] == []
    assert outcome["support_bindings"] == []
    # The pin is reported explicitly — no binding was created because no
    # claim text exists for the marker to attach to.
    assert outcome["pin_dispositions"] == [
        {"evidence_id": "E0", "status": "unresolved", "reason": "no_claim_attachment",
         "record_id": "r1", "record_revision": 7, "source_document_id": "doc-a"},
    ]


def test_unicode_claim_text_and_offsets():
    raw = "L’hospitalité dépasse l’économie de l’échange. [[E0]]"
    result = {
        "raw_answer": raw,
        "evidence": [{"evidence_id": "E0", "record": _prov_record("r1", 7)}],
        "query_metadata": {"response_language": "fr"},
    }
    outcome = _persist(result, "run-unicode")
    assert len(outcome["claims"]) == 1
    claim = outcome["claims"][0]
    assert claim["claim_text"] == "L’hospitalité dépasse l’économie de l’échange."
    assert raw[claim["answer_start"] : claim["answer_end"]] == (
        "L’hospitalité dépasse l’économie de l’échange. "
    )


def test_failed_second_write_leaves_no_claim_rows_and_no_bindings(monkeypatch):
    """A failed transaction reconstructs every claim with no rows behind it."""
    import sqlite3

    from app.jobs.job_rag import RAGJobManager
    from app.persistence import system_repository
    from app.system_store import system_store

    result = {
        "raw_answer": "First claim stands. [[E0]] Second claim stands. [[E1]]",
        "evidence": [
            {"evidence_id": "E0", "record": _prov_record("r1", 1, document="doc-a")},
            {"evidence_id": "E1", "record": _prov_record("r2", 2, document="doc-b")},
        ],
    }
    real_connect = system_repository._connect
    calls = {"n": 0}

    class FailingConnection:
        def __init__(self, conn):
            self._conn = conn

        def __getattr__(self, name):
            return getattr(self._conn, name)

        def __enter__(self):
            self._conn.__enter__()
            return self

        def __exit__(self, *exc):
            return self._conn.__exit__(*exc)

        def execute(self, sql, params=()):
            calls["n"] += 1
            if calls["n"] == 4:
                # BEGIN IMMEDIATE, claim 1, claim 2 committed to the transaction,
                # then the first binding write fails.
                raise sqlite3.OperationalError("simulated disk failure")
            return self._conn.execute(sql, params)

    monkeypatch.setattr(system_repository, "_connect", lambda: FailingConnection(real_connect()))
    with pytest.raises(sqlite3.OperationalError):
        RAGJobManager._persist_response_provenance(
            result, run_id="run-failed-txn", response_record_id="resp-1", owner="ann",
        )

    claims = system_store.list_generated_claims(run_id="run-failed-txn", limit=100)
    bindings = []
    for row in claims:
        bindings.extend(system_store.list_claim_support_bindings(str(row["claim_id"])))
    assert claims == []
    assert bindings == []

    # The same result persists cleanly once the failure is gone.
    outcome = RAGJobManager._persist_response_provenance(
        result, run_id="run-failed-txn", response_record_id="resp-1", owner="ann",
    )
    assert len(outcome["claims"]) == 2
    assert len(outcome["support_bindings"]) == 2


def test_unknown_marker_contract_check_runs_in_both_citation_modes():
    """D14: unknown markers are checked on every attempt in both modes.

    Binding enabled: an unknown marker is a blocking contract issue (the
    pipeline regenerates once, then rejects). Binding disabled: it is not a
    contract issue — the answer is kept — but the marker IDs are returned so
    the pipeline warns on every attempt and keeps them unbound.
    """
    from app.rag import generation_attempt_contract

    evidence = [{"evidence_id": "E0", "record": {}}]
    answer = "A claim cites an unknown source [[E99]]."

    issues_on, unknown_on = generation_attempt_contract(
        answer, evidence, prose_required=True, bind_citations=True,
        prompt="q", instructions="",
    )
    assert unknown_on == ["E99"]
    assert "unknown_evidence_markers:E99" in issues_on

    issues_off, unknown_off = generation_attempt_contract(
        answer, evidence, prose_required=True, bind_citations=False,
        prompt="q", instructions="",
    )
    assert unknown_off == ["E99"]
    assert issues_off == []


# --- Validation re-resolution (cELF remediation R22) -------------------------
#
# Before a claim is validated, indexed, displayed as current or reused, every
# support binding is re-resolved against the authorized source state that is
# available. The four questions stay distinct: whether the locator resolves,
# whether the quoted words match, what a reviewer decided, and whether the
# claim is currently eligible for reuse. A resolver outcome never overwrites
# the human decision; a contradicted binding never gains current eligibility.

_T22_TEXT = 'The source says "Hospitality is never simple".'
_T22_RECORD_TEXT = "Hospitality is never simple, however conditional it appears."


class _T22Index:
    def __init__(self):
        self.rows = {}

    def upsert(self, entry):
        self.rows[entry["claim_id"]] = entry

    def remove(self, claim_id):
        self.rows.pop(claim_id, None)


def _t22_claim(claim_id: str, text: str = _T22_TEXT) -> dict:
    claim = {
        "claim_id": claim_id,
        "claim_text": text,
        "owner": "ann",
        "validation_status": "unvalidated",
        "created_at": "2026-01-01T00:00:00+00:00",
    }
    system_store.put_generated_claim(claim)
    return claim


def _t22_binding(claim_id: str, **fields) -> None:
    system_store.put_claim_support_binding({
        "support_binding_id": f"s-{claim_id}-{fields.get('record_id', 'x')}",
        "claim_id": claim_id,
        "owner": "ann",
        "relation": "supports",
        "citation": {"inline": "(Derrida, 1)"},
        **fields,
    })


def _t22_current_record() -> dict:
    return {
        "record_id": "r1",
        "record_revision": 9,
        "source_document_id": "doc-a",
        "text": _T22_RECORD_TEXT,
    }


def _t22_apply(claim_id: str, status: str = "validated", **kw):
    kw.setdefault("index_factory", _T22Index)
    return claim_memory.apply_claim_validation(
        system_store,
        system_store.get_generated_claim(claim_id),
        status=status,
        actor="ann",
        owner="ann",
        **kw,
    )


def test_t22_zero_bindings_cannot_be_validated():
    _t22_claim("t22-zero")
    with pytest.raises(ValueError) as info:
        _t22_apply("t22-zero")
    assert "support binding" in str(info.value)
    assert system_store.get_generated_claim("t22-zero", owner="ann")["validation_status"] == "unvalidated"


def test_t22_stale_pin_is_refused_and_writes_nothing():
    """The baseline defect: validation retained support pinned to a superseded revision."""
    _t22_claim("t22-stale")
    _t22_binding("t22-stale", record_id="r1", record_revision=1, source_document_id="doc-a")
    index = _T22Index()
    with pytest.raises(ValueError) as info:
        _t22_apply("t22-stale", record=_t22_current_record(), index_factory=lambda: index)
    assert "contradicted" in str(info.value)
    assert index.rows == {}
    assert system_store.get_generated_claim("t22-stale", owner="ann")["validation_status"] == "unvalidated"


def test_t22_withdrawn_target_is_refused():
    """An authoritative reader answering 'gone' contradicts the binding (D18 revocation)."""
    _t22_claim("t22-gone")
    _t22_binding("t22-gone", record_id="r1", record_revision=9, source_document_id="doc-a")
    index = _T22Index()
    with pytest.raises(ValueError):
        _t22_apply("t22-gone", record=None, record_resolver=lambda _rid: None,
                   index_factory=lambda: index)
    assert index.rows == {}
    assert system_store.get_generated_claim("t22-gone", owner="ann")["validation_status"] == "unvalidated"


def test_t22_foreign_source_is_refused():
    _t22_claim("t22-foreign")
    _t22_binding("t22-foreign", record_id="r1", record_revision=9, source_document_id="doc-a")
    foreign = {**_t22_current_record(), "source_document_id": "doc-Z"}
    index = _T22Index()
    with pytest.raises(ValueError):
        _t22_apply("t22-foreign", record=foreign, index_factory=lambda: index)
    assert index.rows == {}


def test_t22_rejected_claim_keeps_no_index_and_bindings_are_not_readmitted():
    _t22_claim("t22-rejected")
    _t22_binding("t22-rejected", record_id="r1", record_revision=9, source_document_id="doc-a")
    index = _T22Index()
    out = _t22_apply("t22-rejected", status="rejected", record=_t22_current_record(),
                     index_factory=lambda: index)
    assert out["projection"]["status"] == "removed"
    assert index.rows == {}
    row = system_store.get_generated_claim("t22-rejected", owner="ann")
    assert row["validation_status"] == "rejected"


def test_t22_failed_quotation_blocks_silent_support():
    """The locator resolves; the quoted words do not match. That is a refusal."""
    _t22_claim("t22-quote", text='The source says "Hospitality is simple".')
    _t22_binding("t22-quote", record_id="r1", record_revision=9, source_document_id="doc-a")
    index = _T22Index()
    with pytest.raises(ValueError) as info:
        _t22_apply("t22-quote", record=_t22_current_record(), index_factory=lambda: index)
    assert "contradicted" in str(info.value)
    assert index.rows == {}


def test_t22_supported_control_is_indexed_with_current_labels():
    _t22_claim("t22-control")
    _t22_binding("t22-control", record_id="r1", record_revision=9, source_document_id="doc-a")
    index = _T22Index()
    out = _t22_apply("t22-control", record=_t22_current_record(), index_factory=lambda: index)
    assert out["projection"]["status"] == "indexed"
    entry = index.rows["t22-control"]
    support = entry["support"][0]
    assert support["currency"] == "current"
    assert support["quotation_status"] == "matched"
    assert system_store.get_generated_claim("t22-control", owner="ann")["validation_status"] == "validated"


def test_t22_source_changed_between_review_and_commit_is_stale():
    """Review against revision 1; the source moves to revision 9 before commit."""
    _t22_claim("t22-changed")
    _t22_binding("t22-changed", record_id="r1", record_revision=1, source_document_id="doc-a")
    reviewed = {**_t22_current_record(), "record_revision": 1}
    # The review-time record validates the pin...
    first = _t22_apply("t22-changed", record=reviewed)
    assert first["projection"]["status"] == "indexed"
    # ...but the committed state has moved on: re-resolution refuses to carry
    # the superseded pin as current support.
    outcomes = claim_memory._support_outcomes(
        system_store.get_generated_claim("t22-changed"),
        system_store.list_claim_support_bindings("t22-changed"),
        {"r1": _t22_current_record()},
        None,
    )
    assert outcomes[0]["currency"] == "stale"
    assert outcomes[0]["included"] is True  # visible as stale, never silently current


def test_t22_unverifiable_bindings_keep_the_decision_labelled_not_current():
    """No authoritative state exists: the human decision stands, support is labelled."""
    _t22_claim("t22-nostate")
    _t22_binding("t22-nostate", record_id="r1", record_revision=9, source_document_id="doc-a")
    index = _T22Index()
    out = _t22_apply("t22-nostate", index_factory=lambda: index)
    assert out["projection"]["status"] == "indexed"
    support = index.rows["t22-nostate"]["support"][0]
    assert support["currency"] == "unverified"
    assert support["quotation_status"] == "unchecked"
    assert system_store.get_generated_claim("t22-nostate", owner="ann")["validation_status"] == "validated"


def test_t22_restart_and_revocation_rederive_without_overwriting_the_decision():
    """Cache/restart (D18): re-joining to authority re-derives eligibility labels."""
    _t22_claim("t22-restart")
    _t22_binding("t22-restart", record_id="r1", record_revision=9, source_document_id="doc-a")
    _t22_apply("t22-restart", record=_t22_current_record())
    claim = system_store.get_generated_claim("t22-restart", owner="ann")
    bindings = system_store.list_claim_support_bindings("t22-restart")

    # Restart: no authoritative reader in sight. The claim stays visible with
    # its human decision, support labelled unverified — never silently current.
    after_restart = claim_memory.derive_entry(claim, bindings)
    assert after_restart is not None
    assert after_restart["support"][0]["currency"] == "unverified"

    # Revocation: an authoritative reader answers 'gone'. The support is
    # contradicted, not merely unchecked.
    after_revocation = claim_memory.derive_entry(claim, bindings, None, lambda _rid: None)
    assert after_revocation is not None
    assert after_revocation["support"][0]["currency"] == "stale"
    # The decision row itself is untouched by either re-resolution.
    row = system_store.get_generated_claim("t22-restart", owner="ann")
    assert row["validation_status"] == "validated"


def test_t22_historical_judgments_survive_reopen_and_revalidation():
    """The original human judgment remains auditable across every later decision."""
    _t22_claim("t22-history")
    _t22_binding("t22-history", record_id="r1", record_revision=9, source_document_id="doc-a")
    _t22_apply("t22-history", record=_t22_current_record())
    _t22_apply("t22-history", status="rejected", record=_t22_current_record())
    _t22_apply("t22-history", status="unvalidated")
    _t22_apply("t22-history", record=_t22_current_record())
    row = system_store.get_generated_claim("t22-history", owner="ann")
    statuses = [item["status"] for item in row["validation_history"]]
    assert statuses == ["validated", "rejected", "unvalidated", "validated"]
    actors = [item["actor"] for item in row["validation_history"]]
    assert actors == ["ann", "ann", None, "ann"]


def test_t22_refused_attempt_writes_nothing_and_keeps_the_row_untouched():
    """A refused validation commits nothing: no decision, no history entry."""
    _t22_claim("t22-prior")
    _t22_binding("t22-prior", record_id="r1", record_revision=1, source_document_id="doc-a")
    with pytest.raises(ValueError):
        _t22_apply("t22-prior", record=_t22_current_record())
    row = system_store.get_generated_claim("t22-prior", owner="ann")
    assert row["validation_status"] == "unvalidated"
    assert row.get("validated_at") is None
    assert not row.get("validation_history")


def test_t22_record_review_separates_locator_from_quotation():
    """Record Review shows both questions: does the locator resolve, do words match."""
    class Store:
        def list_claim_support_bindings_for_record(self, record_id, owner=None, limit=200):
            return [
                {"claim_id": "c-quote-bad", "record_id": record_id, "record_revision": 3,
                 "relation": "supports", "source_document_id": "doc-1",
                 "citation": {"inline": "(Derrida, 12)"}},
            ]

        def get_generated_claim(self, claim_id, owner=None):
            return {"claim_id": claim_id, "claim_text": 'The source says "Reversed wording here".',
                    "validation_status": "validated"}

    record = {"record_id": "r1", "record_revision": 3, "source_document_id": "doc-1",
              "text": "Hospitality is never simple, however conditional it appears."}
    items = claim_memory.validated_claims_citing(Store(), record)
    assert items[0]["binding_status"] == "current"
    assert items[0]["quotation_status"] == "failed"


# --- Quotation verification (cELF remediation R25) ---------------------------
#
# An explicit unchecked/matched/failed/indeterminate result with source
# version, ranges and the declared normalization policy. "The locator
# resolves" and "the words match" are separate questions; a failed comparison
# is never promoted, and the absent-check path is disclosed.

def test_t25_matching_and_reversed_wording_at_the_same_address():
    from app.provenance_memory import SupportBinding, verify_claim_quotations

    record = {"record_id": "r1", "record_revision": 3, "source_document_id": "doc-a",
              "text": _T22_RECORD_TEXT}
    binding = SupportBinding.model_validate({
        "support_binding_id": "s-t25", "claim_id": "c-t25", "record_id": "r1",
        "record_revision": 3, "source_document_id": "doc-a", "relation": "supports",
    })

    matched = verify_claim_quotations(_T22_TEXT, binding, record)
    assert matched.status == "matched"
    assert matched.source_revision == 3
    assert matched.normalization_policy == "quotation-normalization-v1"
    assert matched.segments[0].result == "matched"

    # Reversed wording at the same valid address: the locator would resolve,
    # the words do not match.
    reversed_check = verify_claim_quotations(
        'The source says "Simple is never hospitality".', binding, record
    )
    assert reversed_check.status == "failed"
    assert reversed_check.segments[0].result == "failed"
    assert reversed_check.segments[0].reason == "quoted_wording_not_found_at_bound_source"


def test_t25_dropped_negation_and_punctuation_changes_fail():
    from app.provenance_memory import SupportBinding, verify_claim_quotations

    record = {"record_id": "r1", "record_revision": 1, "source_document_id": "doc-a",
              "text": "Hospitality is never simple, however conditional it appears."}
    binding = SupportBinding.model_validate({
        "support_binding_id": "s-t25b", "claim_id": "c-t25b", "record_id": "r1",
        "record_revision": 1, "source_document_id": "doc-a", "relation": "supports",
    })
    dropped = verify_claim_quotations(
        'The source says "Hospitality is simple".', binding, record
    )
    assert dropped.status == "failed"
    altered_punctuation = verify_claim_quotations(
        'The source says "Hospitality is never simple!"', binding, record
    )
    assert altered_punctuation.status == "failed"


def test_t25_whitespace_normalization_is_authorized_and_nothing_else():
    from app.provenance_memory import SupportBinding, verify_claim_quotations

    record = {"record_id": "r1", "record_revision": 1, "source_document_id": "doc-a",
              "text": "Hospitality is never simple."}
    binding = SupportBinding.model_validate({
        "support_binding_id": "s-t25c", "claim_id": "c-t25c", "record_id": "r1",
        "record_revision": 1, "source_document_id": "doc-a", "relation": "supports",
    })
    folded = verify_claim_quotations(
        'The source says "Hospitality  is    never simple".', binding, record
    )
    assert folded.status == "matched"
    # Case folding is NOT authorized: a case change is a mismatch.
    case_change = verify_claim_quotations(
        'The source says "hospitality is never simple".', binding, record
    )
    assert case_change.status == "failed"


def test_t25_translation_declared_is_indeterminate_not_failed():
    from app.provenance_memory import SupportBinding, verify_claim_quotations

    record = {
        "record_id": "r1", "record_revision": 1, "source_document_id": "doc-a",
        "text": _T22_RECORD_TEXT,
        "translation_method": "machine_translation",
    }
    binding = SupportBinding.model_validate({
        "support_binding_id": "s-t25d", "claim_id": "c-t25d", "record_id": "r1",
        "record_revision": 1, "source_document_id": "doc-a", "relation": "supports",
    })
    result = verify_claim_quotations(_T22_TEXT, binding, record)
    assert result.status == "indeterminate"
    assert result.reason == "translation_declared"


def test_t25_two_unit_quote_checks_each_region_and_the_joined_text():
    from app.provenance_memory import SupportBinding, verify_claim_quotations

    text = "First unit says the gift is impossible. Second unit adds that it remains."
    record = {"record_id": "r2", "record_revision": 1, "source_document_id": "doc-b", "text": text}
    binding = SupportBinding.model_validate({
        "support_binding_id": "s-t25e", "claim_id": "c-t25e", "record_id": "r2",
        "record_revision": 1, "source_document_id": "doc-b", "relation": "supports",
        "source_spans": [
            {"source_document_id": "doc-b", "source_unit_ids": ["u1"],
             "character_start": 0, "character_end": 39},
            {"source_document_id": "doc-b", "source_unit_ids": ["u2"],
             "character_start": 40, "character_end": len(text)},
        ],
    })
    within = verify_claim_quotations('Unit one: "the gift is impossible"', binding, record)
    assert within.status == "matched"
    assert within.segments[0].source_start == 0
    crossing = verify_claim_quotations('Joined: "impossible. Second unit"', binding, record)
    assert crossing.status == "matched"


def test_t25_absent_check_paths_are_disclosed():
    from app.provenance_memory import SupportBinding, verify_claim_quotations

    binding = SupportBinding.model_validate({
        "support_binding_id": "s-t25f", "claim_id": "c-t25f", "record_id": "r1",
        "record_revision": 1, "source_document_id": "doc-a", "relation": "supports",
    })
    # No record state at all: unchecked, disclosed — never a match.
    no_record = verify_claim_quotations(_T22_TEXT, binding, None)
    assert no_record.status == "unchecked"
    assert no_record.reason == "no_source_text"
    # A record with no text to compare against: same absent-check path.
    no_text = verify_claim_quotations(_T22_TEXT, binding, {
        "record_id": "r1", "record_revision": 1, "source_document_id": "doc-a",
    })
    assert no_text.status == "unchecked"
    assert no_text.reason == "no_source_text"
    # A claim that quotes nothing: unchecked, disclosed.
    no_quote = verify_claim_quotations("No quotation appears here at all.", binding, {
        "record_id": "r1", "record_revision": 1, "source_document_id": "doc-a",
        "text": _T22_RECORD_TEXT,
    })
    assert no_quote.status == "unchecked"
    assert no_quote.reason == "no_quotations"


def test_t25_unlocatable_span_text_is_indeterminate_never_guessed():
    from app.provenance_memory import SupportBinding, verify_claim_quotations

    record = {"record_id": "r1", "record_revision": 1, "source_document_id": "doc-a",
              "text": _T22_RECORD_TEXT}
    # A span whose offsets fall outside the text cannot be located; the
    # contract never invents a region.
    binding = SupportBinding.model_validate({
        "support_binding_id": "s-t25g", "claim_id": "c-t25g", "record_id": "r1",
        "record_revision": 1, "source_document_id": "doc-a", "relation": "supports",
        "source_spans": [{"source_document_id": "doc-a", "source_unit_ids": ["b1"],
                          "character_start": 0, "character_end": 9999}],
    })
    result = verify_claim_quotations(_T22_TEXT, binding, record)
    assert result.status == "indeterminate"
    assert result.reason == "span_text_not_locatable"


def test_t25_changed_revision_triggers_fresh_check():
    """A changed revision re-resolves (existing pin logic) and the check names it."""
    from app.provenance_memory import SupportBinding, verify_claim_quotations

    binding = SupportBinding.model_validate({
        "support_binding_id": "s-t25h", "claim_id": "c-t25h", "record_id": "r1",
        "record_revision": 3, "source_document_id": "doc-a", "relation": "supports",
    })
    revised = {"record_id": "r1", "record_revision": 4, "source_document_id": "doc-a",
               "text": _T22_RECORD_TEXT}
    result = verify_claim_quotations(_T22_TEXT, binding, revised)
    assert result.status == "matched"
    assert result.source_revision == 4  # the check names the revision it ran against
