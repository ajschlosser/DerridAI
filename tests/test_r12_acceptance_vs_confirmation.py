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

"""R12: accepting a Record must never imply confirmation of its fields.

Why: the audit reproduced acceptance promoting a 0.31-confidence model stance
into a human confirmation on single and bulk paths (finding R12; audit Q11,
C12, C29, O-2). Owner rulings bind the fix: A3 separates Record acceptance
from assertion confirmation and requires batch confirmation to work from the
displayed exact values; D08 makes the recorded actor a TYPE distinction (human
versus machine) that never leaks reviewer identity into public projections;
the blind-review restriction forbids restoring historical events from bypassing
blind boundaries or creating fresh confirmations.

How: `install_repo` builds a temporary repository whose records carry exactly
the shape the audit reproduced — an unreviewed model stance at 0.31 confidence
— and the tests drive the manager's review commands directly: single
acceptance, bulk acceptance, blocked rows, stale revisions, reopened disputes,
cached adjudication, undo/redo restore, blind second opinions, and the
explicit confirmation paths that remain the only way a field becomes
human-confirmed.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

try:
    import chromadb  # type: ignore  # noqa: F401
except ModuleNotFoundError:
    sys.modules["chromadb"] = types.SimpleNamespace()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

from app.config import APP_VERSION
from app.corpus import corpus_builder as cb
from app.corpus import corpus_review_actions as review_actions
from app.corpus.corpus_publication import serialize_public_record
from app.field_assertions import (
    create_model_assertion,
    current_assertion_by_name,
    get_assertions,
    project_record_assertions,
)
from app.metadata.metadata_adjudication_cache import clear as clear_adjudication_cache
from app.metadata.metadata_adjudication_cache import remember as remember_adjudication
from app.metadata.metadata_adjudication_cache import (
    suggestions as adjudication_suggestions,
)
from app.metadata.metadata_schema import default_schema
from app.reviewer_context import current_reviewer

pytestmark = pytest.mark.usefixtures("isolated_metadata_projection")

SCHEMA = default_schema()


def install_repo(tmp_path: Path, records: list[dict], *, media_kind: str = "pdf", speakers: dict[str, str] | None = None):
    """Create a temp repository and build containing the supplied records."""
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    block_ids = sorted({bid for record in records for bid in record.get("source_block_ids") or []})
    cb._json_write(repo.asset_meta_path("a"), {
        "asset_id": "a", "sha256": "x", "filename": "x.pdf", "page_count": 1,
        "block_count": len(block_ids), "ocr_pages": 0, "warnings": [], "metadata": {}, "pages": [],
        **({"media_kind": media_kind} if media_kind else {}),
    })
    with repo.asset_blocks_path("a").open("w", encoding="utf-8") as handle:
        for i, bid in enumerate(block_ids, 1):
            block = {"block_id": bid, "page": 1, "bbox": [0, 0, 1, 1], "type": "paragraph", "text": f"text {i}", "extraction_method": "native", "confidence": 1.0}
            if speakers and bid in speakers:
                block["speaker"] = speakers[bid]
            handle.write(json.dumps(block) + "\n")
    build = repo.create_build({
        "asset_id": "a", "source_sha256": "x", "source_filename": "x.pdf", "source_page_count": 1,
        "source_block_count": len(block_ids), "schema_version": cb.SCHEMA_VERSION,
        "profile_id": cb.PROFILE_VERSION, "profile_version": int(cb.CORPUS_PROFILES[cb.PROFILE_VERSION]["version"]),
        "app_version": APP_VERSION, "provider": "ollama", "model": "test",
        "request": {}, "manifest": {},
        "validation": {"valid": True, "source_valid": True, "metadata_valid": True, "coverage": 1.0},
    })
    repo.save_records(build["build_id"], records)
    return repo, build


def stance_record(rid: str, bid: str, *, stance: str = "qualify", confidence: float = 0.31, **overrides) -> dict:
    """A reviewable Record carrying one unreviewed model stance at the audit's 0.31."""
    record = {
        "record_id": rid, "record_revision": 1, "text": f"text {rid}", "text_length": len(f"text {rid}"),
        "source_asset_id": "a", "source_block_ids": [bid],
        "source_spans": [{"block_id": bid, "page": 1}], "pdf_pages": [1],
        "metadata_incomplete_fields": [], "metadata_review_fields": [], "metadata_field_status": {},
        "metadata_complete": True, "primary_text": True,
        "region_type": "main_text", "discourse_role": "analysis",
        "review_disposition": "pending", "accepted": False, "rejected": False,
        "needs_review": False, "review_reason": "", "source_quality_issues": [],
    }
    record.update(overrides)
    create_model_assertion(
        record, "stance", stance, schema=SCHEMA, confidence=confidence,
        model="test-model", reason="Model proposal under review.",
    )
    project_record_assertions(record)
    status = record["metadata_field_status"].setdefault("stance", {})
    status["model"] = "test-model"
    return record


def manager_for(repo, build) -> cb.PdfCorpusBuildManager:
    return cb.PdfCorpusBuildManager(repo, max_workers=1)


def stance_assertion(record: dict, field: str = "stance"):
    return current_assertion_by_name(record, field)


def ledger_kinds(manager, field: str | None = None) -> list[str]:
    return [
        str(event.get("kind"))
        for event in manager._ledger.events()
        if field is None or str(event.get("field")) == field
    ]


# --- T12 core: acceptance never confirms -------------------------------------


def test_accepting_two_records_leaves_the_unreviewed_stance_unconfirmed(tmp_path: Path, monkeypatch):
    """Two Records with a 0.31 stance are accepted; no field confirmation happens.

    The single-record paths (the legacy accept endpoint through set_disposition
    and the UI's Accept & next through review_decision) decide the Record only:
    the stance keeps its model derivation, unreviewed authority and 0.31
    confidence, no metadata-memory decision is persisted, and no field-level
    ledger event is written. The acceptance itself is still auditable: the
    disposition, the human touch and a fresh revision are recorded.
    """
    repo, build = install_repo(tmp_path, [stance_record("r1", "b1"), stance_record("r2", "b2")])
    build_id = build["build_id"]
    manager = manager_for(repo, build)
    persisted: list[tuple[str, str, object]] = []
    monkeypatch.setattr(
        review_actions,
        "persist_record_decision",
        lambda **kwargs: persisted.append((str(kwargs["record"].get("record_id")), str(kwargs["field_name"]), kwargs["value"])),
    )

    first = manager.review_decision(build_id, "r1", "accepted", expected_revision=1)
    assert first["applied"] is True
    second = manager.set_disposition(build_id, "r2", "accepted", expected_revision=1)

    assert first["record"]["accepted"] is True
    assert second["accepted"] is True
    assert persisted == []
    assert "accepted" not in ledger_kinds(manager, "stance")
    for rid in ("r1", "r2"):
        stored = repo.get_record(build_id, rid)
        assert stored["review_disposition"] == "accepted"
        assert "metadata_reviewed_at" not in stored
        assertion = stance_assertion(stored)
        assert assertion is not None
        assert assertion.derivation_method == "model"
        assert assertion.authority_status == "unreviewed"
        assert assertion.value_status == "present"
        assert assertion.confidence == 0.31
        assert assertion.actor is None
        assert "__review__" in (stored.get("human_touched_fields") or [])
        assert stored["record_revision"] == 2


def test_bulk_acceptance_confirms_nothing_either(tmp_path: Path, monkeypatch):
    """Bulk acceptance changes dispositions only (audit C29), never fields.

    A blocked row is counted and skipped; an eligible row is accepted without
    its unreviewed stance being confirmed.
    """
    repo, build = install_repo(tmp_path, [
        stance_record("r1", "b1"),
        stance_record("r2", "b2", source_quality_issues=[{"code": "source_quality_blocking", "pages": [1]}]),
    ])
    build_id = build["build_id"]
    manager = manager_for(repo, build)
    persisted: list[tuple[str, str, object]] = []
    monkeypatch.setattr(
        review_actions,
        "persist_record_decision",
        lambda **kwargs: persisted.append((str(kwargs["record"].get("record_id")), str(kwargs["field_name"]), kwargs["value"])),
    )

    result = manager.bulk_disposition(build_id, "accepted", record_ids=["r1", "r2"])

    assert result["changed"] == 1
    assert result["blocked_metadata"] == 1
    assert result["blocked_record_ids"] == ["r2"]
    assert persisted == []
    assert "accepted" not in ledger_kinds(manager, "stance")
    accepted = repo.get_record(build_id, "r1")
    assert accepted["review_disposition"] == "accepted"
    assertion = stance_assertion(accepted)
    assert assertion is not None and assertion.authority_status == "unreviewed"
    blocked = repo.get_record(build_id, "r2")
    assert blocked["review_disposition"] == "pending"
    blocked_assertion = stance_assertion(blocked)
    assert blocked_assertion is not None and blocked_assertion.authority_status == "unreviewed"


def test_explicit_subset_confirmation_changes_only_the_selected_fields(tmp_path: Path):
    """Confirming an explicit subset changes exactly those selections (T12).

    The reviewer confirms only the stance on one Record, with the exact value
    the review surface displayed. The unselected field on the same Record and
    the same unreviewed field on an untouched Record stay unreviewed, and the
    confirmation records the actor type and preserves the prior derivation:
    the confirmed assertion keeps the model's derivation and 0.31 confidence
    and supersedes the earlier model assertion, which remains in history.
    """
    repo, build = install_repo(tmp_path, [
        stance_record("r1", "b1"),
        stance_record("r2", "b2"),
    ])
    build_id = build["build_id"]
    manager = manager_for(repo, build)
    # A second unreviewed model field on r1, so "subset" is meaningful.
    row = repo.get_record(build_id, "r1")
    create_model_assertion(row, "speaker", "Derrida", schema=SCHEMA, confidence=0.4, model="test-model")
    project_record_assertions(row)
    row["metadata_field_status"].setdefault("speaker", {})["model"] = "test-model"
    repo.update_record(build_id, row)
    prior_stance_id = stance_assertion(row).assertion_id

    result = manager.apply_metadata_decisions(build_id, "r1", {"stance": "qualify"}, expected_revision=1)

    assert result["applied"] is True
    assert result["changed_fields"] == ["stance"]
    # The consent payload carries the exact confirmed value and revision.
    assert result["record"]["stance"] == "qualify"
    assert result["record"]["record_revision"] == 2

    confirmed_record = repo.get_record(build_id, "r1")
    stance = stance_assertion(confirmed_record)
    assert stance is not None
    assert stance.authority_status == "human_confirmed"
    assert stance.derivation_method == "model"  # prior derivation preserved
    assert stance.confidence == 0.31
    assert stance.actor == "human"  # D08: type, not identity
    assert stance.supersedes_assertion_id == prior_stance_id
    history = get_assertions(confirmed_record, stance.field_id)
    assert [item.assertion_id for item in history] == [prior_stance_id, stance.assertion_id]
    # The unselected field on the same Record is untouched.
    speaker = stance_assertion(confirmed_record, "speaker")
    assert speaker is not None and speaker.authority_status == "unreviewed"
    assert confirmed_record["metadata_field_status"]["speaker"]["status"] == "model_inferred"
    # The untouched Record is untouched entirely.
    untouched = repo.get_record(build_id, "r2")
    assert untouched["review_disposition"] == "pending"
    untouched_stance = stance_assertion(untouched)
    assert untouched_stance is not None and untouched_stance.authority_status == "unreviewed"


# --- T12 boundaries: blockers, staleness, disputes, cache --------------------


def test_blocked_rows_are_never_confirmed(tmp_path: Path):
    """Every blocked acceptance path leaves the stance unreviewed.

    A source problem or unresolved metadata blocks acceptance on all three
    paths; a blocked decision is not a confirmation, so the fields are
    untouched everywhere.
    """
    repo, build = install_repo(tmp_path, [
        stance_record("r1", "b1", source_quality_issues=[{"code": "source_quality_blocking", "pages": [1]}]),
        stance_record("r2", "b2", primary_text=None, metadata_incomplete_fields=["primary_text"], metadata_complete=False),
    ])
    build_id = build["build_id"]
    manager = manager_for(repo, build)

    blocked_single = manager.review_decision(build_id, "r1", "accepted", expected_revision=1)
    assert blocked_single["applied"] is False and blocked_single["blocked"] is True
    assert blocked_single["blocker"] == "source_problem"
    with pytest.raises(ValueError):
        manager.set_disposition(build_id, "r2", "accepted")

    bulk = manager.bulk_disposition(build_id, "accepted")
    assert bulk["changed"] == 0
    assert bulk["blocked_metadata"] == 2

    for rid in ("r1", "r2"):
        stored = repo.get_record(build_id, rid)
        assert stored["review_disposition"] == "pending"
        assertion = stance_assertion(stored)
        assert assertion is not None and assertion.authority_status == "unreviewed"


def test_stale_revision_is_refused_without_any_confirmation(tmp_path: Path):
    """A stale expected_revision refuses the decision and confirms nothing.

    The record changed after it was opened: the acceptance is refused (the UI
    maps this to 422), the disposition, revision and assertions are untouched.
    """
    repo, build = install_repo(tmp_path, [stance_record("r1", "b1")])
    build_id = build["build_id"]
    manager = manager_for(repo, build)
    # Another writer moves the record first.
    manager.patch_record_text(build_id, "r1", "Reviewed correction.", expected_revision=1)

    with pytest.raises(ValueError) as stale:
        manager.set_disposition(build_id, "r1", "accepted", expected_revision=1)
    assert "changed after it was opened" in str(stale.value)
    with pytest.raises(ValueError):
        manager.review_decision(build_id, "r1", "accepted", expected_revision=1)

    stored = repo.get_record(build_id, "r1")
    assert stored["review_disposition"] == "pending"
    assert stored["record_revision"] == 2
    assertion = stance_assertion(stored)
    assert assertion is not None and assertion.authority_status == "unreviewed"


def test_reopened_dispute_survives_acceptance_unresolved(tmp_path: Path, monkeypatch):
    """An unresolved dispute is preserved by acceptance and never confirmed.

    The dispute reopens the stance question. Acceptance must not resolve it,
    must not confirm the disputed field, and must not write adjudication
    memory as if a fresh human decision had been made.
    """
    repo, build = install_repo(tmp_path, [stance_record("r1", "b1")])
    build_id = build["build_id"]
    row = repo.get_record(build_id, "r1")
    row["metadata_disputes"] = [{"field": "stance", "proposed": "criticize", "at": "2027-01-01T00:00:00+00:00"}]
    repo.update_record(build_id, row)
    manager = manager_for(repo, build)
    adjudication_writes: list[dict] = []
    monkeypatch.setattr(
        review_actions,
        "remember_adjudication",
        lambda **kwargs: adjudication_writes.append(kwargs),
    )

    result = manager.review_decision(build_id, "r1", "accepted", expected_revision=1)

    assert result["applied"] is True
    stored = repo.get_record(build_id, "r1")
    disputes = stored.get("metadata_disputes") or []
    assert len(disputes) == 1
    assert not disputes[0].get("resolved_at")
    assertion = stance_assertion(stored)
    assert assertion is not None and assertion.authority_status == "unreviewed"
    assert adjudication_writes == []


def test_cached_adjudication_is_not_attributed_as_a_new_confirmation(tmp_path: Path, monkeypatch):
    """A cached decision from an earlier act is never a fresh confirmation (O-2).

    The adjudication cache remembers a prior human decision for this Record
    text and field. When the dispute reopens the field and the Record is
    accepted, the cache must not be read as a new human act: acceptance writes
    no adjudication memory, the cached row stays a cache row, and the stance
    stays unreviewed. An explicit decision, by contrast, still writes the
    cache.
    """
    record = stance_record("rc1", "b1")
    repo, build = install_repo(tmp_path, [record])
    build_id = build["build_id"]
    row = repo.get_record(build_id, "rc1")
    row["metadata_disputes"] = [{"field": "stance", "proposed": "criticize", "at": "2027-01-01T00:00:00+00:00"}]
    repo.update_record(build_id, row)
    clear_adjudication_cache(record_id="rc1")
    remember_adjudication(
        record_id="rc1", text=str(row["text"]), field="stance", value="qualify",
        schema_version=str(build.get("schema_version") or ""), decision="value",
    )
    manager = manager_for(repo, build)
    adjudication_writes: list[dict] = []
    monkeypatch.setattr(
        review_actions,
        "remember_adjudication",
        lambda **kwargs: adjudication_writes.append(kwargs),
    )

    manager.review_decision(build_id, "rc1", "accepted", expected_revision=1)

    stored = repo.get_record(build_id, "rc1")
    assertion = stance_assertion(stored)
    assert assertion is not None and assertion.authority_status == "unreviewed"
    disputes = stored.get("metadata_disputes") or []
    assert disputes and not disputes[0].get("resolved_at")
    # The cache row survived untouched as suggestion state, not as authority.
    cached = adjudication_suggestions(
        record_id="rc1", text=str(row["text"]), field="stance", cardinality="single",
        schema_version=str(build.get("schema_version") or ""),
    )
    assert cached is not None and cached.get("latest_value") == "qualify"
    assert adjudication_writes == []

    # Control: an explicit decision on the field writes adjudication memory.
    manager.metadata_decision(build_id, "rc1", "stance", "qualify", expected_revision=int(stored["record_revision"]))
    assert len(adjudication_writes) == 1
    decided = repo.get_record(build_id, "rc1")
    decided_assertion = stance_assertion(decided)
    assert decided_assertion is not None and decided_assertion.authority_status == "human_confirmed"


# --- T12 history: restore must not create fresh confirmations ----------------


def test_undo_and_redo_of_an_acceptance_create_no_confirmation(tmp_path: Path):
    """Restoring historical acceptance events replays state; it never confirms.

    Undo restores the pre-acceptance Record and redo replays the
    post-acceptance Record. Neither may invent a confirmation the reviewer
    never made: the stance stays unreviewed at every step, while the
    disposition follows the restored state and revisions keep advancing.
    """
    repo, build = install_repo(tmp_path, [stance_record("r1", "b1"), stance_record("r2", "b2")])
    build_id = build["build_id"]
    manager = manager_for(repo, build)

    manager.review_decision(build_id, "r1", "accepted", expected_revision=1)

    def stance_state(rid: str) -> tuple[str, str]:
        stored = repo.get_record(build_id, rid)
        assertion = stance_assertion(stored)
        return str(stored["review_disposition"]), str(assertion.authority_status if assertion else "")

    assert stance_state("r1") == ("accepted", "unreviewed")

    manager.undo_last_review_edit(build_id)
    assert stance_state("r1") == ("pending", "unreviewed")

    manager.redo_last_review_edit(build_id)
    assert stance_state("r1") == ("accepted", "unreviewed")
    # Replaying the acceptance advanced the revision; it confirmed nothing.
    assert repo.get_record(build_id, "r1")["record_revision"] >= 3


def test_bulk_restore_of_an_acceptance_creates_no_confirmation(tmp_path: Path):
    """Bulk undo/redo of an acceptance restores dispositions, never confirmations."""
    repo, build = install_repo(tmp_path, [stance_record("r1", "b1"), stance_record("r2", "b2")])
    build_id = build["build_id"]
    manager = manager_for(repo, build)

    manager.bulk_disposition(build_id, "accepted", record_ids=["r1", "r2"])
    assert all(stance_assertion(repo.get_record(build_id, rid)).authority_status == "unreviewed" for rid in ("r1", "r2"))

    manager.undo_last_review_edit(build_id)
    for rid in ("r1", "r2"):
        stored = repo.get_record(build_id, rid)
        assert stored["review_disposition"] == "pending"
        assertion = stance_assertion(stored)
        assert assertion is not None and assertion.authority_status == "unreviewed"

    manager.redo_last_review_edit(build_id)
    for rid in ("r1", "r2"):
        stored = repo.get_record(build_id, rid)
        assert stored["review_disposition"] == "accepted"
        assertion = stance_assertion(stored)
        assert assertion is not None and assertion.authority_status == "unreviewed"


def test_acceptance_does_not_bypass_a_blind_second_opinion(tmp_path: Path):
    """Accepting cannot launder a value the reviewer was never allowed to see.

    The stance is sealed for the current reviewer (a second opinion is owed to
    them). Acceptance must not confirm the field behind the blind boundary and
    must not consume or settle the pending second opinion.
    """
    repo, build = install_repo(tmp_path, [stance_record("r1", "b1")])
    build_id = build["build_id"]
    row = repo.get_record(build_id, "r1")
    row["second_opinion"] = {"stance": {"first_reviewer": "reviewer-a"}}
    repo.update_record(build_id, row)
    manager = manager_for(repo, build)
    token = current_reviewer.set("reviewer-b")
    try:
        result = manager.review_decision(build_id, "r1", "accepted", expected_revision=1)
    finally:
        current_reviewer.reset(token)

    assert result["applied"] is True
    stored = repo.get_record(build_id, "r1")
    assertion = stance_assertion(stored)
    assert assertion is not None and assertion.authority_status == "unreviewed"
    entry = (stored.get("second_opinion") or {}).get("stance")
    assert isinstance(entry, dict) and not entry.get("done")


# --- T12 attribution: actor, scope, prior derivation, public redaction -------


def test_confirmation_records_actor_type_on_every_explicit_path(tmp_path: Path):
    """Every explicit human decision path records the actor TYPE (Q11 + D08).

    Single-field confirmation, confirmed absence and bulk metadata editing all
    record "human" as the actor — the human-versus-machine distinction — and
    never a reviewer identity.
    """
    repo, build = install_repo(tmp_path, [stance_record("r1", "b1"), stance_record("r2", "b2")])
    build_id = build["build_id"]
    manager = manager_for(repo, build)
    token = current_reviewer.set("reviewer-alpha")
    try:
        edited = manager.patch_metadata(build_id, "r1", {"speaker": "Derrida"}, expected_revision=1)
        speaker = stance_assertion(edited, "speaker")
        assert speaker is not None
        assert speaker.authority_status == "human_confirmed"
        assert speaker.actor == "human"

        absent = manager.metadata_decision(
            build_id, "r1", "position_holder", None, expected_revision=2,
            confirm_no_supported_value=True,
        )
        position = stance_assertion(absent["record"], "position_holder")
        assert position is not None
        assert position.value_status == "confirmed_absent"
        assert position.actor == "human"

        bulk = manager.bulk_patch_metadata(build_id, {"target": "hospitality"}, record_ids=["r1", "r2"])
        assert bulk["changed"] == 2
        for rid in ("r1", "r2"):
            target = stance_assertion(repo.get_record(build_id, rid), "target")
            assert target is not None
            assert target.authority_status in {"human_confirmed", "human_override"}
            assert target.actor == "human"
    finally:
        current_reviewer.reset(token)
    serialized = json.dumps(repo.load_records(build_id), ensure_ascii=False)
    assert "reviewer-alpha" not in serialized


def test_publication_carries_confirmation_provenance_without_reviewer_identity(tmp_path: Path):
    """Internal attribution stays public-safe: type rides along, identity does not.

    The confirmed assertion is declared scholarly provenance and publication
    carries it through: derivation, authority and the "human" actor type are
    visible. Reviewer-identity fields (reviewed_by, accepted_by, review events
    and second opinions) are excluded, so no identity reaches the public row.
    """
    repo, build = install_repo(tmp_path, [stance_record("r1", "b1")])
    build_id = build["build_id"]
    manager = manager_for(repo, build)
    token = current_reviewer.set("reviewer-alpha")
    try:
        manager.review_decision(build_id, "r1", "accepted", expected_revision=1)
        manager.metadata_decision(build_id, "r1", "stance", "qualify", expected_revision=2)
    finally:
        current_reviewer.reset(token)

    stored = repo.get_record(build_id, "r1")
    # Identity-bearing review fields, whatever they hold, must never publish.
    stored["reviewed_by"] = "reviewer-alpha"
    stored["accepted_by"] = "reviewer-alpha"
    stored["review_events"] = [{"at": "2027-01-01T00:00:00+00:00", "event": "reviewed", "reviewer": "reviewer-alpha"}]
    stored["second_opinion"] = {"stance": {"first_reviewer": "reviewer-alpha"}}

    public = serialize_public_record(stored)
    payload = json.dumps(public, ensure_ascii=False)
    assert "reviewer-alpha" not in payload
    assert "reviewed_by" not in public
    assert "accepted_by" not in public

    stance = stance_assertion(public)
    assert stance is not None
    assert stance.authority_status == "human_confirmed"
    assert stance.derivation_method == "model"
    assert stance.actor == "human"
    assert stance.confidence == 0.31


def test_voice_assignment_projection_records_the_actor_type_not_the_reviewer(tmp_path: Path):
    """Diarized-voice projection records "human", never the reviewer identity.

    The speaker assertion is declared provenance that publication carries
    through, so the recorded actor is the human/machine TYPE (owner decision
    D08), not which human assigned the voice.
    """
    record = stance_record("r1", "b1")
    record["source_spans"] = [{"block_id": "b1", "page": 1, "speaker": "v1"}]
    repo, build = install_repo(tmp_path, [record], media_kind="audio", speakers={"b1": "v1"})
    build_id = build["build_id"]
    manager = manager_for(repo, build)
    token = current_reviewer.set("reviewer-alpha")
    try:
        result = manager.update_voice_assignments("a", {"v1": "Ada"})
    finally:
        current_reviewer.reset(token)

    assert result["records_updated"] == 1
    stored = repo.get_record(build_id, "r1")
    speaker = stance_assertion(stored, "speaker")
    assert speaker is not None
    assert speaker.value == "Ada"
    assert speaker.authority_status == "human_override"
    assert speaker.actor == "human"
