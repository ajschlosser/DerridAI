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

"""Publication validation equivalence and public-field disclosure (cELF remediation R13/R14).

Why: probes P03-P07, P32 and P40 showed the publication gate accepting a
document-only span, dropping a malformed span so no verdict named it, taking a
string for a Boolean, trusting a strict schema's declared vocabulary to nobody,
and reporting a clean verdict after a selected assertion had been dropped. The
same exclusion list let pending touch-up proposals, enrichment flags, review
events and second opinions with reviewer names into an autonomous ledger.
How: the pure validators, the conformance evaluator, the ledger writer and the
serializer are exercised directly with valid and invalid controls; every check
runs through the same gate the writer uses, in reviewed and bypass modes.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

try:
    import chromadb  # type: ignore  # noqa
except ModuleNotFoundError:
    sys.modules['chromadb'] = types.SimpleNamespace()
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'api'))

import pytest
from app.celf_conformance import evaluate_celf_conformance
from app.corpus.corpus_publication import (
    mark_unreviewed_publication,
    serialize_public_record,
    validate_publication_record,
)
from app.derridai_ledger import LedgerValidationError, write_jsonl_zst
from app.field_assertions import field_identity


def _record(**overrides: object) -> dict:
    """A complete, valid public Record under the cELF core contract."""
    record: dict = {
        "record_id": "r1",
        "record_revision": 1,
        "text": "Deconstruction begins where structure ends.",
        "source_document_id": "doc-a",
        "source_spans": [{"source_document_id": "doc-a", "block_id": "b1", "page": 1}],
    }
    record.update(overrides)
    return record


def _public(record: dict) -> dict:
    return serialize_public_record(record)


_STANCE_FID = field_identity("stance")


def _good_assertion(assertion_id: str = "a-good") -> dict:
    return {
        "assertion_id": assertion_id,
        "record_id": "r1",
        "field_id": _STANCE_FID,
        "field_name": "stance",
        "derivation_method": "imported",
        "evaluation_status": "not_evaluated",
        "value": "affirm",
        "value_status": "present",
    }


# --- R13: every invalid shape meets the same verdict, in every mode ----------


def test_core_conformance_rejects_blank_text():
    """P06: the Core verdict must not claim conformance on text the writer rejects."""
    build = {"validation": {}}
    blank = _record(text="   ")
    report = evaluate_celf_conformance(build, [blank])
    assert report["conformant"] is False
    assert any(item.get("code") == "missing_text" for item in report["core"]["blockers"])
    # The publication gate rejects the same record; both profiles now agree.
    assert validate_publication_record(_public(blank)) != []
    # Control: the identical record with real text is conformant.
    assert evaluate_celf_conformance(build, [_record()])["conformant"] is True


def test_stale_success_flags_cannot_bypass_record_validation():
    """A build claiming past success changes nothing about an invalid Record."""
    invalid = _record(text="")
    optimistic = evaluate_celf_conformance({"validation": {"passed": True, "warnings": []}}, [invalid])
    assert optimistic["conformant"] is False
    assert any(item.get("code") == "missing_text" for item in optimistic["core"]["blockers"])


def test_document_only_span_is_blocked():
    """P03: a span naming only its document carries no locator and cannot publish."""
    doc_only = _record(source_spans=[{"source_document_id": "doc-a"}])
    errors = validate_publication_record(_public(doc_only))
    assert any("locator" in error for error in errors)
    assert evaluate_celf_conformance({"validation": {}}, [doc_only])["conformant"] is False
    # Controls: a unit locator and a physical page are both usable.
    assert validate_publication_record(_public(_record(
        source_spans=[{"source_document_id": "doc-a", "block_id": "b1"}],
    ))) == []
    assert validate_publication_record(_public(_record(
        source_spans=[{"source_document_id": "doc-a", "page": 3}],
    ))) == []


def test_malformed_extra_span_is_not_silently_dropped(tmp_path):
    """P04: lossy filtering must not hide invalid input; the whole archive fails."""
    record = _record(source_spans=[
        {"source_document_id": "doc-a", "block_id": "b1", "page": 1},
        "not-a-span",
    ])
    public = _public(record)
    # The malformed member survives serialization so the gate can see it.
    assert len(public["source_spans"]) == 2
    assert validate_publication_record(public) != []
    target = tmp_path / "pub.jsonl.zst"
    with pytest.raises(LedgerValidationError):
        write_jsonl_zst(
            target, [record],
            serialize_record=serialize_public_record,
            validate_record=validate_publication_record,
        )
    assert not target.exists()


@pytest.mark.parametrize("field,value", [
    ("is_direct_quote", "nonsense"),
    ("is_direct_quote", "true"),
    ("speaker", 42),
    ("topics", "deconstruction"),
])
def test_metadata_type_violations_are_rejected(field: str, value: object):
    """P05 and the numeric-speaker probe: declared types are enforced, never coerced."""
    record = _record(**{field: value})
    errors = validate_publication_record(_public(record))
    assert any(field in error for error in errors)
    # Control: the same fields with declared types pass.
    good = _record(**{"is_direct_quote": True, "speaker": "S1", "topics": ["ethics"]})
    assert validate_publication_record(_public(good)) == []


def test_strict_schema_choice_vocabulary_is_enforced():
    """P32: a pinned strict schema's vocabulary is a publication gate, not a hint."""
    schema = {"fields": [
        {"name": "text_type", "type": "choice", "strict": True,
         "values": [{"value": "verse"}, {"value": "prose"}]},
        {"name": "topic_hint", "type": "choice", "strict": False,
         "values": [{"value": "ethics"}]},
    ]}
    invalid = _record(text_type="drama")
    errors = validate_publication_record(_public(invalid), schema=schema)
    assert any("text_type" in error for error in errors)
    valid = _record(text_type="prose")
    assert validate_publication_record(_public(valid), schema=schema) == []
    # A non-strict choice field still allows a value a person typed.
    assert validate_publication_record(_public(_record(topic_hint="anything")), schema=schema) == []
    # The conformance evaluator applies the build's pinned schema too.
    report = evaluate_celf_conformance({"validation": {}, "schema": schema}, [invalid])
    assert report["conformant"] is False


def test_dangling_selected_assertion_blocks_the_verdict(tmp_path):
    """P40: a selection dropped as malformed cannot leave a clean verdict."""
    record = _record(
        field_assertions={_STANCE_FID: [_good_assertion(), {"assertion_id": "a-bad"}]},
        current_field_assertions={_STANCE_FID: "a-bad"},
    )
    public = _public(record)
    # Normalization dropped the selected entry; the gate must say so instead of
    # silently re-selecting another assertion.
    errors = validate_publication_record(public)
    assert any("malformed" in error for error in errors)
    assert evaluate_celf_conformance({"validation": {}}, [record])["conformant"] is False
    target = tmp_path / "pub.jsonl.zst"
    with pytest.raises(LedgerValidationError):
        write_jsonl_zst(
            target, [record],
            serialize_record=serialize_public_record,
            validate_record=validate_publication_record,
        )
    assert not target.exists()
    # Control: a selection that resolves is clean, and its authority survives.
    good = _record(
        field_assertions={_STANCE_FID: [_good_assertion()]},
        current_field_assertions={_STANCE_FID: "a-good"},
    )
    good_public = _public(good)
    assert validate_publication_record(good_public) == []
    assert good_public["field_assertions"][_STANCE_FID][0]["value"] == "affirm"


# --- R13: finalization fails visibly and publishes nothing -------------------


def test_failed_finalization_publishes_nothing(tmp_path):
    """A record whose required provenance was lost fails the write; the prior
    publication stays byte-identical and no new artifact appears."""
    target = tmp_path / "pub.jsonl.zst"
    write_jsonl_zst(
        target, [_record()],
        serialize_record=serialize_public_record,
        validate_record=validate_publication_record,
    )
    before = target.read_bytes()
    orphan = _record(record_id="r2")
    orphan.pop("source_document_id")
    with pytest.raises(LedgerValidationError):
        write_jsonl_zst(
            target, [_record(), orphan],
            serialize_record=serialize_public_record,
            validate_record=validate_publication_record,
        )
    assert target.read_bytes() == before
    # The invalid record never receives a clean verdict either.
    report = evaluate_celf_conformance({"validation": {}}, [orphan])
    assert report["conformant"] is False


# --- R14: workflow payloads never reach the public projection ----------------


def test_workflow_payloads_never_reach_publication():
    """P07 and the reviewer-identity probes: drafts, review events, second
    opinions, telemetry and actor fields stay out, at any nesting depth."""
    record = _record(
        publication_review_status="reviewer_accepted",
        text_touchup_proposal={"draft_text": "CANARY-draft", "provider": "model-x"},
        metadata_enrichment_finished=True,
        review_events=[{"at": "2027-01-01T00:00:00Z", "event": "text_corrected", "actor": "CANARY-reviewer"}],
        second_opinion={"stance": {"first_reviewer": "CANARY-reviewer", "done": False}},
        review_reason="CANARY-reason",
        needs_review=True,
        reviewed_by="human",
        accepted_by="CANARY-reviewer",
        autonomous_decision={"settled_fields": ["CANARY-field"]},
        provenance_warnings=[{"warning_id": "w1", "text": "Noted.", "review_reason": "CANARY-nested"}],
        review_notes={"summary": "fine", "accepted_by": "CANARY-deep", "__derridai_source_fingerprint": "CANARY-telemetry"},
        __derridai_source_fingerprint="CANARY-telemetry-top",
        field_assertions={_STANCE_FID: [_good_assertion()]},
        current_field_assertions={_STANCE_FID: "a-good"},
    )
    public = _public(record)
    dumped = json.dumps(public, ensure_ascii=False)
    assert "CANARY" not in dumped
    for key in (
        "text_touchup_proposal", "metadata_enrichment_finished", "review_events",
        "second_opinion", "review_reason", "needs_review", "reviewed_by",
        "accepted_by", "autonomous_decision",
    ):
        assert key not in public
    # The recursive scrub reaches into nested warning rows and note objects.
    assert "review_reason" not in public["provenance_warnings"][0]
    assert "accepted_by" not in public["review_notes"]
    # The internal telemetry namespace never rides along, at any depth
    # (mirrors the browser comparison rule in web/src/domain/recordValues.ts).
    assert "__derridai_source_fingerprint" not in public
    assert "__derridai_source_fingerprint" not in public["review_notes"]
    # Declared provenance survives exactly.
    assert public["record_revision"] == 1
    assert public["publication_review_status"] == "reviewer_accepted"
    assert public["text"] == record["text"]
    assert public["source_spans"][0]["block_id"] == "b1"
    assert public["field_assertions"][_STANCE_FID][0]["value"] == "affirm"
    assert public["current_field_assertions"][_STANCE_FID] == "a-good"


def test_review_bypass_applies_the_same_disclosure():
    """R14 acceptance: repeat the disclosure scan with review bypass enabled."""
    record = _record(
        text_touchup_proposal={"draft_text": "CANARY-draft"},
        second_opinion={"stance": {"first_reviewer": "CANARY-reviewer"}},
        metadata_enrichment_finished=True,
        review_events=[{"event": "text_reviewed", "actor": "CANARY-reviewer"}],
    )
    snapshots, unreviewed, _accepted = mark_unreviewed_publication([record])
    assert unreviewed == 1
    public = _public(snapshots[0])
    dumped = json.dumps(public, ensure_ascii=False)
    assert "CANARY" not in dumped
    assert snapshots[0]["publication_review_status"] == "unreviewed_suggestion"
    # Positive control: the source and text are still recoverable.
    assert public["source_document_id"] == "doc-a"
    assert public["source_spans"][0]["source_document_id"] == "doc-a"
    assert public["text"] == record["text"]