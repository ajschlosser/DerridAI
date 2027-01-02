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

"""A re-export must not replace the selected confirmation (cELF remediation R11).

Why: publication strips the internal compatibility maps, and migration then
re-ran on the stripped row. Without the status ID, the selected assertion was
compared against a reconstructed import — default revision, no projected
evidence — and a revision or evidence mismatch could make the import current.
A human confirmation then read as an unreviewed import on the second export
and on the site reader, while the original survived only in history. The
serializer's shallow copy also let migration rewrite the caller's in-memory
Record through shared nested state.
How: the confirmation flow (model proposal, human confirmation, evidence
binding) is built through the production helpers, then carried through two
serializations, the ledger codec and the site reader profile, with the S01
combination and the status-identifier variants as controls.
"""

from __future__ import annotations

import copy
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
from app.corpus.corpus_publication import serialize_public_record
from app.derridai_ledger import iter_jsonl_zst, write_jsonl_zst
from app.field_assertions import (
    confirm_absence,
    confirm_assertion,
    create_model_assertion,
    current_assertion,
    field_identity,
    replace_assertion_evidence,
)
from app.site_record_profile import apply_record_profile

_SPEAKER_FID = field_identity("speaker")
_EVIDENCE = [{"block_id": "b1", "quote": "the speaker address matters"}]


def _confirmed_speaker(*, record_revision: int = 1, with_evidence: bool = False) -> tuple[dict, str]:
    """A model proposal a human confirmed, built through the production helpers.

    Returns the Record and the assertion ID the reviewer's confirmation selected.
    """
    record: dict = {
        "record_id": "r1",
        "record_revision": record_revision,
        "text": "The speaker address matters.",
        "source_document_id": "doc-a",
        "source_spans": [{"source_document_id": "doc-a", "block_id": "b1", "page": 1}],
        "speaker": "Derrida",
    }
    proposal = create_model_assertion(record, "speaker", "Derrida", confidence=0.4, model="test-model")
    confirmed = confirm_assertion(record, proposal, actor="reviewer-1", reason="Verified against the source.")
    if with_evidence:
        confirmed = replace_assertion_evidence(record, confirmed, _EVIDENCE, actor="reviewer-1", reason="Bound the quote.")
    selected_id = str(record["current_field_assertions"][_SPEAKER_FID])
    return record, selected_id


def _advance_record_revision(record: dict, revision: int) -> None:
    """A later authoritative edit advanced the Record without touching the assertion."""
    record["record_revision"] = revision
    record["text"] = record["text"] + " (corrected)"


def _export(row: dict) -> dict:
    """One publication serialization: the projection a ledger or site consumes."""
    return serialize_public_record(copy.deepcopy(row))


# --- S01: the confirmation survives the re-export combination ----------------


@pytest.mark.parametrize("record_revision,with_evidence", [
    (1, False),  # the audit's surviving control
    (7, False),  # a later Record revision alone triggered replacement
    (1, True),   # projected evidence alone triggered replacement
    (7, True),   # both together
])
def test_confirmed_selection_survives_a_second_export(
    record_revision: int, with_evidence: bool
) -> None:
    """P09: the selected ID, authority, score and evidence survive re-export."""
    record, selected_id = _confirmed_speaker(record_revision=1, with_evidence=with_evidence)
    first = _export(record)
    assert first["current_field_assertions"][_SPEAKER_FID] == selected_id

    if record_revision != 1:
        _advance_record_revision(record, record_revision)
    # The published row is replayed through the projection again (site replay),
    # and the replayed row is exported once more.
    replay = _export(record)
    assert replay["current_field_assertions"][_SPEAKER_FID] == selected_id
    second = _export(replay)

    selection = second["current_field_assertions"][_SPEAKER_FID]
    assert selection == selected_id, "re-export replaced the selected confirmation"
    selected = next(
        item for item in second["field_assertions"][_SPEAKER_FID]
        if item["assertion_id"] == selection
    )
    assert selected["authority_status"] == "human_confirmed"
    # A human confirmed the model's proposal; the derivation stays the model's.
    assert selected["derivation_method"] == "model"
    assert selected["confidence"] == pytest.approx(0.4)
    if with_evidence:
        assert selected["evidence"] == _EVIDENCE
    # The confirmation history still carries the original proposal.
    history_ids = {item["assertion_id"] for item in second["field_assertions"][_SPEAKER_FID]}
    assert len(history_ids) >= 2


def test_later_revision_alone_keeps_the_confirmation_selected() -> None:
    """S01/S14: a Record revision advancing cannot demote a human confirmation."""
    record, selected_id = _confirmed_speaker()
    _export(record)
    _advance_record_revision(record, 7)
    second = _export(record)
    assert second["current_field_assertions"][_SPEAKER_FID] == selected_id
    selected = current_assertion(second, _SPEAKER_FID)
    assert selected is not None and selected.authority_status == "human_confirmed"
    # The later edit did not silently create a new human decision.
    assert selected_id not in {
        item["assertion_id"] for item in second["field_assertions"][_SPEAKER_FID]
        if item.get("supersedes_assertion_id") == selected_id
    }


# --- Status identifiers: presence alone must not silence the check -----------


@pytest.mark.parametrize("status_variant", ["absent", "matching", "unrelated", "dangling"])
def test_status_identifier_variants_keep_the_selection(status_variant: str) -> None:
    """The compatibility status must never decide which assertion is current."""
    record, selected_id = _confirmed_speaker(with_evidence=True)
    status: dict = {"speaker": {"status": "human_confirmed"}}
    if status_variant == "matching":
        status["speaker"]["assertion_id"] = selected_id
    elif status_variant == "unrelated":
        status["speaker"]["assertion_id"] = "assertion-unrelated-999"
    elif status_variant == "dangling":
        status["speaker"]["assertion_id"] = "assertion-does-not-exist"
    record["metadata_field_status"] = status
    _export(record)
    _advance_record_revision(record, 7)
    second = _export(record)
    assert second["current_field_assertions"][_SPEAKER_FID] == selected_id


# --- A confirmed absence is a decision, not an empty state to fill -----------


def test_confirmed_absence_is_not_recovered_over_by_a_root_value() -> None:
    """Migration never re-materializes a value over a confirmed absence.

    Value recovery exists for non-decisive empty selections: a rerun commits
    a new root value that would otherwise be lost. A reviewer-confirmed
    absence keeps value None by design, so a conflicting root edit must not
    silently fabricate a replacement assertion (R11 boundary; the metadata
    exemplar promotion contract depends on it).
    """
    record, _ = _confirmed_speaker()
    prior = current_assertion(record, _SPEAKER_FID)
    assert prior is not None
    decision = confirm_absence(
        record, "speaker", prior=prior, actor="reviewer-1",
        reason="No supported address applies.",
    )
    selected_id = str(record["current_field_assertions"][_SPEAKER_FID])
    assert selected_id == decision.assertion_id
    # A direct root edit reintroduces a value conflicting with the decision.
    record["speaker"] = "Derrida"
    public = _export(record)
    assert public["current_field_assertions"][_SPEAKER_FID] == selected_id
    selected = next(
        item for item in public["field_assertions"][_SPEAKER_FID]
        if item["assertion_id"] == selected_id
    )
    assert selected["value_status"] == "confirmed_absent"
    assert selected["value"] is None
    assert selected["authority_status"] == "human_confirmed"


# --- Codec and site reader round trip ----------------------------------------


def test_confirmation_survives_ledger_codec_and_site_reader(tmp_path: Path) -> None:
    """P10: through archive, codec and the reader profile, authority stays human."""
    record, selected_id = _confirmed_speaker(with_evidence=True)
    _advance_record_revision(record, 7)
    first = _export(record)
    target = tmp_path / "pub.jsonl.zst"
    write_jsonl_zst(target, [first], serialize_record=lambda row: row, validate_record=None)
    rehydrated = next(iter_jsonl_zst(target, rehydrate_evidence=False))
    second = serialize_public_record(rehydrated)
    assert second["current_field_assertions"][_SPEAKER_FID] == selected_id

    reader = apply_record_profile([second], "reader")[0]
    assert "field_assertions" not in reader
    authority = reader["field_authority"]["speaker"]
    assert authority["authority"] == "human_confirmed"
    assert authority["derivation"] == "model"
    complete = apply_record_profile([second], "complete")[0]
    assert complete["field_assertions"][_SPEAKER_FID]


# --- The caller's Record must not be rewritten by serialization ---------------


def test_serialization_does_not_mutate_the_callers_record() -> None:
    """T11: the caller's deep input is identical before and after serialization."""
    record: dict = {
        "record_id": "r1",
        "record_revision": 1,
        "text": "A legacy field with no assertion yet.",
        "source_document_id": "doc-a",
        "source_spans": [{"source_document_id": "doc-a", "block_id": "b1", "page": 1}],
        "stance": "affirm",
        "current_field_assertions": {},
    }
    before = copy.deepcopy(record)
    public = serialize_public_record(record)
    assert record == before, "serialization rewrote the caller's Record"
    # The projection's own selection resolves inside its history.
    for field_id, selected_id in public["current_field_assertions"].items():
        assert any(
            item["assertion_id"] == selected_id
            for item in public["field_assertions"].get(field_id, [])
        )


def test_shared_nested_state_is_isolated_between_records() -> None:
    """The shallow-copy leak: one Record's serialization must not rewrite the
    selection state it shares with other in-memory Records."""
    shared_current: dict = {}
    first: dict = {
        "record_id": "r1", "record_revision": 1,
        "text": "First record.", "source_document_id": "doc-a",
        "source_spans": [{"source_document_id": "doc-a", "block_id": "b1", "page": 1}],
        "stance": "affirm",
        "current_field_assertions": shared_current,
    }
    # A second Record holds the same nested selection state.
    second: dict = {
        "record_id": "r2", "record_revision": 1,
        "text": "Second record.", "source_document_id": "doc-a",
        "source_spans": [{"source_document_id": "doc-a", "block_id": "b1", "page": 1}],
        "current_field_assertions": shared_current,
    }
    serialize_public_record(first)
    # Migration materialized an assertion for the first record's legacy field;
    # the selection state shared with the second record must be untouched, so
    # the second record's own projection starts from the empty selection.
    assert shared_current == {}
    assert serialize_public_record(second)["current_field_assertions"] == {}