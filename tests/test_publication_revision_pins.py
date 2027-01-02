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

"""Evidence pins must survive serialization and never be substituted (cELF remediation R02).

Why: publication stripped ``record_revision`` from Records, and both the support
binding writer and the resolver substituted revision 1 when the value was
missing. A revision-7 passage re-exported from a published artifact therefore
acquired pin 1 and could validate against different text.
How: the publication serializer, the claim-binding writer and the binding
resolver are exercised directly with revision-7 fixtures, absent pins and
edited Records. The second half of this file is the full T02 acceptance
surface: a real publish/rehydrate/bind cycle compared against revisions 1, 7
and a later edit; the omitted-pin versus explicit-first-revision distinction
through the real ledger; an immutable publication-row reference resolved to
the exact retained bytes (or labelled unresolved); the same text with a
changed reviewed state; conflicting sources under one key; and the T11
selected confirmation verified in the same export, with the R12 boundary
(acceptance never implies field confirmation) respected.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

sys.modules.setdefault("chromadb", types.SimpleNamespace())
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "api") not in sys.path:
    sys.path.insert(0, str(ROOT / "api"))

from app.corpus import corpus_builder as cb
from app.corpus.corpus_publication import serialize_public_record
from app.derridai_ledger import iter_jsonl_zst
from app.field_assertions import (
    confirm_assertion,
    create_model_assertion,
    current_assertion,
    field_identity,
)
from app.jobs.job_rag import RAGJobManager
from app.provenance_memory import (
    PublicationRowReference,
    SupportBinding,
    resolve_historical_support_binding,
    resolve_support_binding,
    resolve_support_binding_candidates,
)


def _record(revision: int | None, *, text: str = "Stable documentary text.", document: str = "doc-a") -> dict:
    record: dict = {
        "record_id": "r1",
        "text": text,
        "source_document_id": document,
        "source_block_ids": ["b1"],
        "source_spans": [{"source_document_id": document, "source_unit_id": "b1", "block_id": "b1"}],
    }
    if revision is not None:
        record["record_revision"] = revision
    return record


# --- Serialization carries the revision ---------------------------------------


def test_publication_keeps_the_record_revision() -> None:
    """A published Record still identifies the state evidence pins must name."""
    record = _record(7)
    record["text_revision_history"] = [{"at": "x"}]
    public = serialize_public_record(record)
    assert public["record_revision"] == 7
    # Internal review maps stay out of the public projection.
    assert "text_revision_history" not in public


def test_publication_of_an_unversioned_record_stays_honest() -> None:
    """A Record without a revision is published without one, never as revision 1."""
    public = serialize_public_record(_record(None))
    assert "record_revision" not in public


# --- The binding writer never substitutes a revision --------------------------


def test_binding_writer_pins_the_evidenced_revision() -> None:
    result = {
        "raw_answer": "The claim is supported [E0].",
        "evidence": [{"evidence_id": "E0", "record": _record(7)}],
    }
    outcome = RAGJobManager._persist_response_provenance(
        result, run_id="run-1", response_record_id="resp-1", owner="owner-1",
    )
    bindings = outcome["support_bindings"]
    assert len(bindings) == 1
    assert bindings[0]["record_revision"] == 7


def test_binding_writer_leaves_an_absent_revision_absent() -> None:
    result = {
        "raw_answer": "The claim is supported [E0].",
        "evidence": [{"evidence_id": "E0", "record": _record(None)}],
    }
    outcome = RAGJobManager._persist_response_provenance(
        result, run_id="run-1", response_record_id="resp-1", owner="owner-1",
    )
    bindings = outcome["support_bindings"]
    assert len(bindings) == 1
    assert bindings[0]["record_revision"] is None


# --- The resolver distinguishes pins, never substitutes ------------------------


def _binding(revision: int | None) -> SupportBinding:
    return SupportBinding(
        claim_id="claim-1",
        owner="owner-1",
        record_id="r1",
        record_revision=revision,
        source_document_id="doc-a",
        relation="supports",
    )


def test_resolver_validates_the_exact_revision() -> None:
    resolved = resolve_support_binding(_binding(7), lambda _requested: _record(7))
    assert resolved.validation_status == "validated"


def test_resolver_marks_a_superseded_revision_stale() -> None:
    resolved = resolve_support_binding(_binding(1), lambda _requested: _record(9))
    assert resolved.validation_status == "stale"


def test_resolver_never_validates_against_a_substituted_revision() -> None:
    """Baseline defect: a missing revision on either side became 1 and matched."""
    pinned = resolve_support_binding(_binding(1), lambda _requested: _record(None))
    assert pinned.validation_status == "stale"
    absent = resolve_support_binding(_binding(None), lambda _requested: _record(7))
    assert absent.validation_status == "unresolved"
    both = resolve_support_binding(_binding(None), lambda _requested: _record(None))
    assert both.validation_status == "unresolved"


def test_resolver_still_honours_a_genuine_first_revision_pin() -> None:
    resolved = resolve_support_binding(_binding(1), lambda _requested: _record(1))
    assert resolved.validation_status == "validated"


# --- T02: the full publication-surface acceptance ------------------------------

_SPEAKER_FID = field_identity("speaker")


def _publishable(revision: int | None, *, text: str = "Seventh-state text.") -> dict:
    """A Record the publication gate accepts, at the revision T02 names."""
    record: dict = {
        "record_id": "r1",
        "text": text,
        "text_length": len(text),
        "source_asset_id": "pdf-test",
        "source_block_ids": ["b1"],
        "source_spans": [{"block_id": "b1", "page": 1}],
        "accepted": True,
        "review_disposition": "accepted",
        "needs_review": False,
        "region_type": "main_text",
        "primary_text": True,
        "discourse_role": "assertion",
        "metadata_complete": True,
        "metadata_incomplete_fields": [],
        "metadata_field_status": {
            "region_type": {"status": "human_confirmed"},
            "primary_text": {"status": "human_confirmed"},
            "discourse_role": {"status": "human_confirmed"},
        },
    }
    if revision is not None:
        record["record_revision"] = revision
    return record


def _install_build(repo: cb.PdfCorpusRepository, record: dict):
    """Create the asset and a ready build holding one accepted, publishable Record."""
    asset = {
        "asset_id": "pdf-test", "sha256": "source-sha", "filename": "test.pdf",
        "page_count": 1, "block_count": 1, "ocr_pages": 0, "warnings": [],
        "metadata": {}, "pages": [],
    }
    cb._json_write(repo.asset_meta_path("pdf-test"), asset)
    repo.asset_blocks_path("pdf-test").write_text(
        json.dumps({"block_id": "b1", "page": 1, "bbox": [0, 0, 1, 1], "type": "paragraph",
                    "text": "Record text", "extraction_method": "native", "confidence": 1.0}) + "\n"
    )
    build = repo.create_build({
        "asset_id": "pdf-test", "source_sha256": "source-sha", "source_filename": "test.pdf",
        "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION,
        "profile_version": 8, "app_version": "0.60.0",
        "document_prompt_version": cb.DOCUMENT_PROMPT_VERSION,
        "segmentation_prompt_version": cb.SEGMENTATION_PROMPT_VERSION,
        "metadata_prompt_version": cb.METADATA_PROMPT_VERSION,
        "provider": "ollama", "model": "profile-model",
        "request": {"provider_profile_id": "primary",
                    "record_sizing": {"preferred_record_chars": 1750}},
        "manifest": {"title": "Test Book", "document_author": "Test Author"},
        "validation": {"valid": True},
    })
    repo.save_records(build["build_id"], [record])
    build.update({
        "record_count": 1, "accepted_count": 1, "rejected_count": 0,
        "needs_review_count": 0, "validation": {"valid": True},
        "status": "ready", "stage": "ready", "progress": 0.98,
    })
    repo.save_build(build)
    return build


def _rehydrate(repo: cb.PdfCorpusRepository, publication: dict) -> dict:
    """One published row, exactly as a consumer of the artifact reads it."""
    return next(iter_jsonl_zst(repo.publication_path(publication["publication_id"]), rehydrate_evidence=False))


def _bind(row: dict) -> SupportBinding:
    """Bind evidence from a rehydrated published row through the real writer."""
    outcome = RAGJobManager._persist_response_provenance(
        {"raw_answer": "The claim is supported [E0].",
         "evidence": [{"evidence_id": "E0", "record": row}]},
        run_id="run-1", response_record_id="resp-1", owner="owner-1",
    )
    return SupportBinding.model_validate(outcome["support_bindings"][0])


def test_published_revision_seven_validates_only_its_own_state(tmp_path: Path) -> None:
    """T02: publish revision 7, rehydrate, bind; only the revision-7 state validates.

    The same binding is compared against the Record at revision 1 (the state
    before the revision-7 edit), at revision 7 (the published state) and after
    a later edit. A binding that validated against any state other than its
    own would be the R02 defect in its original form.
    """
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    build = _install_build(repo, _publishable(7))
    publication = manager.publish(build["build_id"])
    row = _rehydrate(repo, publication)
    assert row["record_revision"] == 7
    binding = _bind(row)
    assert binding.record_revision == 7

    def state(revision: int, text: str) -> dict:
        return {
            "record_id": "r1",
            "record_revision": revision,
            "text": text,
            "source_document_id": row["source_document_id"],
            "source_spans": row["source_spans"],
        }

    # Compare the fixed binding against each retained state in turn: the
    # published revision-7 row, the pre-edit revision-1 state and a later edit.
    states = (
        (1, state(1, "First-state text.")),
        (7, row),
        (8, state(8, "Eighth-state text, edited after publication.")),
    )
    for revision, candidate in states:
        resolved = resolve_support_binding(
            binding, lambda requested, candidate=candidate: candidate
        )
        expected = "validated" if revision == 7 else "stale"
        assert resolved.validation_status == expected, revision


def test_genuine_first_revision_pin_survives_publication(tmp_path: Path) -> None:
    """T02 control: a genuine pin to revision 1 still works through publication."""
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    build = _install_build(repo, _publishable(1, text="First-state text."))
    publication = manager.publish(build["build_id"])
    row = _rehydrate(repo, publication)
    assert row["record_revision"] == 1
    binding = _bind(row)
    first_state = {**row, "record_revision": 1}
    later_state = {**row, "record_revision": 2, "text": "Second-state text."}
    assert resolve_support_binding(binding, lambda _requested: first_state).validation_status == "validated"
    assert resolve_support_binding(binding, lambda _requested: later_state).validation_status == "stale"


def test_omitted_mutable_pin_is_distinct_from_an_explicit_first_revision(tmp_path: Path) -> None:
    """T02: an omitted pin stays omitted; revision 1 is a real, published state."""
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    build = _install_build(repo, _publishable(1, text="First-state text."))
    publication = manager.publish(build["build_id"])
    row_with_one = _rehydrate(repo, publication)

    # An unversioned Record publishes without a revision — never as revision 1.
    unversioned = _publishable(None, text="Unversioned text.")
    unversioned["record_id"] = "r-unversioned"
    build_two = _install_build(repo, unversioned)
    publication_two = manager.publish(build_two["build_id"])
    row_without = _rehydrate(repo, publication_two)

    assert row_with_one["record_revision"] == 1
    assert "record_revision" not in row_without

    # The writer keeps the distinction: an explicit 1 pins 1; absence stays absent.
    pinned = _bind(row_with_one)
    absent = _bind(row_without)
    assert pinned.record_revision == 1
    assert absent.record_revision is None

    # The resolver treats them differently: 1 confirms revision 1; no pin
    # cannot prove which revision was bound, even against a revision-1 state.
    first_state = {**row_with_one}
    assert resolve_support_binding(pinned, lambda _requested: first_state).validation_status == "validated"
    assert resolve_support_binding(absent, lambda _requested: row_without).validation_status == "unresolved"
    assert resolve_support_binding(absent, lambda _requested: first_state).validation_status == "unresolved"


def _historical_reader(repo: cb.PdfCorpusRepository, manager: cb.PdfCorpusBuildManager):
    """Resolve an immutable reference through the retained manifest and verified bytes.

    This is the production wiring pattern for historical support: verify the
    publication against its retained manifest digests first, then read exactly
    the row the reference names. An unverified or missing artifact produces
    nothing — never a substitute row.
    """
    def reader(reference: PublicationRowReference) -> dict | None:
        report = manager.verify_publication(reference.publication_id)
        if not report.get("verified"):
            return None
        for candidate in iter_jsonl_zst(
            repo.publication_path(reference.publication_id), rehydrate_evidence=False
        ):
            if str(candidate.get("record_id")) != reference.record_id:
                continue
            if reference.record_revision is not None and candidate.get("record_revision") != reference.record_revision:
                continue
            return candidate
        return None
    return reader


def test_immutable_historical_reference_resolves_to_the_exact_retained_bytes(
    tmp_path: Path, monkeypatch
) -> None:
    """T02: an immutable publication-row reference names the exact retained bytes.

    After a later edit moved the live Record, the current lookup stays stale —
    but the retained publication row still resolves through its own manifest.
    Tampered bytes, a revision the publication never retained, a missing
    reference and a reference that disagrees with the pin all stay visibly
    unresolved; none falls back to current state.
    """
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    build = _install_build(repo, _publishable(7))
    publication = manager.publish(build["build_id"])
    row = _rehydrate(repo, publication)
    binding = _bind(row)
    manifest = manager.load_publication_manifest(publication["publication_id"])
    assert publication["corpus_id"] == manifest["corpus_id"]

    reference = PublicationRowReference(
        corpus_id=manifest["corpus_id"],
        publication_id=manifest["publication_id"],
        publication_version=manifest["publication_version"],
        record_id="r1",
        record_revision=7,
    )
    historical = binding.model_copy(update={"publication_reference": reference})

    # The reference survives the durable store untouched (the store hop).
    import app.provenance_memory as memory_module
    import app.system_store as store_module
    from app.persistence import SQLiteSystemRepository
    from app.system_store import SystemStore

    monkeypatch.setattr(
        store_module, "system_repository", SQLiteSystemRepository(tmp_path / "system.sqlite3")
    )
    store = SystemStore()
    monkeypatch.setattr(memory_module, "system_store", store)
    memory_module.persist_support_binding(historical)
    reloaded = SupportBinding.model_validate(
        store.list_claim_support_bindings(historical.claim_id)[0]
    )
    assert reloaded.publication_reference == reference

    reader = _historical_reader(repo, manager)
    assert resolve_historical_support_binding(historical, reader).validation_status == "validated"

    # A later edit moves the live Record; the current lookup stays stale while
    # the retained row still resolves to its exact bytes.
    records = manager.repo.load_records(build["build_id"])
    current = records[0]
    previous = dict(current)
    current["topics"] = ["edited after publication"]
    current["record_revision"] = int(previous.get("record_revision") or 1) + 1
    manager._rewrite_targeted_record(build["build_id"], current, previous)
    assert resolve_support_binding(
        binding, lambda _requested: manager.repo.get_record(build["build_id"], "r1")
    ).validation_status == "stale"
    assert resolve_historical_support_binding(historical, reader).validation_status == "validated"

    # Altered retained bytes are never resolved as if they were the originals.
    archive = repo.publication_path(publication["publication_id"])
    archive.write_bytes(archive.read_bytes() + b"tampered")
    assert resolve_historical_support_binding(historical, reader).validation_status == "unresolved"


def test_historical_reference_boundaries_stay_unresolved(tmp_path: Path) -> None:
    """T02: every way an immutable reference can fail stays visibly unresolved."""
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    build = _install_build(repo, _publishable(7))
    publication = manager.publish(build["build_id"])
    row = _rehydrate(repo, publication)
    binding = _bind(row)
    manifest = manager.load_publication_manifest(publication["publication_id"])
    reader = _historical_reader(repo, manager)

    def reference(**overrides: object) -> PublicationRowReference:
        payload: dict = {
            "corpus_id": manifest["corpus_id"],
            "publication_id": manifest["publication_id"],
            "publication_version": manifest["publication_version"],
            "record_id": "r1",
            "record_revision": 7,
        }
        payload.update(overrides)
        return PublicationRowReference.model_validate(payload)

    # No immutable reference: nothing historical to resolve.
    assert resolve_historical_support_binding(binding, reader).validation_status == "unresolved"
    # A reference naming a different Record than the binding.
    other = binding.model_copy(update={"publication_reference": reference(record_id="other")})
    assert resolve_historical_support_binding(other, reader).validation_status == "unresolved"
    # A reference that disagrees with the binding's own revision pin.
    mismatched = binding.model_copy(update={"publication_reference": reference(record_revision=3)})
    assert resolve_historical_support_binding(mismatched, reader).validation_status == "unresolved"
    # A revision the retained publication never carried.
    missing_row = binding.model_copy(update={"publication_reference": reference(record_revision=99)})
    assert resolve_historical_support_binding(missing_row, reader).validation_status == "unresolved"
    # A publication that was never retained.
    absent = binding.model_copy(update={"publication_reference": reference(publication_id="publication-absent")})
    assert resolve_historical_support_binding(absent, reader).validation_status == "unresolved"


def test_same_text_with_changed_reviewed_state_is_not_the_same_support(tmp_path: Path) -> None:
    """T02: identical text under a different reviewed state is different support.

    A review edit that leaves the text byte-identical still advances the
    Record's revision. A revision-7 pin stays stale against it — text equality
    never substitutes for the pinned state — and a binding with no pin cannot
    claim the edited state either.
    """
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    build = _install_build(repo, _publishable(7))
    publication = manager.publish(build["build_id"])
    row = _rehydrate(repo, publication)
    binding = _bind(row)
    published_text = row["text"]

    records = manager.repo.load_records(build["build_id"])
    current = records[0]
    previous = dict(current)
    # A reviewed-state change only: the text stays byte-identical.
    current["topics"] = ["reviewed after publication"]
    current["record_revision"] = int(previous.get("record_revision") or 1) + 1
    manager._rewrite_targeted_record(build["build_id"], current, previous)
    edited = manager.repo.get_record(build["build_id"], "r1")
    assert edited["text"] == published_text
    assert edited["record_revision"] == 8

    assert resolve_support_binding(binding, lambda _requested: edited).validation_status == "stale"
    unpinned = binding.model_copy(update={"record_revision": None})
    assert resolve_support_binding(unpinned, lambda _requested: edited).validation_status == "unresolved"
    # The published state itself still validates against its own pin.
    assert resolve_support_binding(binding, lambda _requested: row).validation_status == "validated"
    # A pin written for the edited state never validates the published state.
    forward = binding.model_copy(update={"record_revision": 8})
    assert resolve_support_binding(forward, lambda _requested: row).validation_status == "stale"


def _shared_key_records() -> list[dict]:
    """One Record key reused under two source documents (legacy collision shape)."""
    return [
        {
            "record_id": "shared-1",
            "record_revision": 3,
            "text": "Passage under doc-a.",
            "source_document_id": "doc-a",
            "source_spans": [{"source_document_id": "doc-a", "source_unit_id": "u1"}],
        },
        {
            "record_id": "shared-1",
            "record_revision": 3,
            "text": "Passage under doc-b.",
            "source_document_id": "doc-b",
            "source_spans": [{"source_document_id": "doc-b", "source_unit_id": "u1"}],
        },
    ]


def test_conflicting_source_under_the_same_key_is_unresolved_and_visible() -> None:
    """T02: one Record key under two sources never validates by silent choice.

    A binding that names its source document resolves against the unique
    authorized match. A binding without a source pin is ambiguous between the
    two documents and stays visibly unresolved; it is never dropped and never
    borrows one document's identity.
    """
    records = _shared_key_records()

    scoped = SupportBinding(
        claim_id="claim-1", owner="owner-1", record_id="shared-1",
        record_revision=3, source_document_id="doc-a", relation="supports",
    )
    assert resolve_support_binding_candidates(
        scoped, records
    ).validation_status == "validated"

    unscoped = scoped.model_copy(update={"source_document_id": None})
    assert resolve_support_binding_candidates(
        unscoped, records
    ).validation_status == "unresolved"

    # A pin naming neither document stays unresolved even alone...
    assert resolve_support_binding_candidates(
        unscoped, records[:1]
    ).validation_status == "unresolved"
    # ...while a pin naming a document absent from the candidate set is stale.
    foreign = scoped.model_copy(update={"source_document_id": "doc-c"})
    assert resolve_support_binding_candidates(
        foreign, records
    ).validation_status == "stale"
    # The binding object itself is never mutated or discarded: the outcome is
    # a visible status on the same binding.
    assert unscoped.record_id == "shared-1"


def test_selected_confirmation_is_verified_in_the_same_export(tmp_path: Path) -> None:
    """T02: the T11 selected confirmation survives in the same export as the pin.

    One published export carries both the revision-7 evidence pin and the
    reviewer's confirmed selection: the selection stays authoritative (the
    model's derivation is not rewritten into a human decision), and — the R12
    boundary — accepting the Record confirms nothing: an unreviewed proposal
    on another field stays unreviewed.
    """
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    record = _publishable(7)
    record["speaker"] = "Derrida"
    proposal = create_model_assertion(record, "speaker", "Derrida", confidence=0.4, model="test-model")
    confirm_assertion(record, proposal, actor="reviewer-1", reason="Verified against the source.")
    selected_id = str(record["current_field_assertions"][_SPEAKER_FID])
    # An unreviewed proposal on a different field: acceptance must not confirm it.
    create_model_assertion(record, "target", "The addressee", confidence=0.3, model="test-model")
    build = _install_build(repo, record)
    publication = manager.publish(build["build_id"])
    row = _rehydrate(repo, publication)

    # The pin and the confirmation ride in the same exported row.
    assert row["record_revision"] == 7
    assert row["current_field_assertions"][_SPEAKER_FID] == selected_id
    selected = current_assertion(row, _SPEAKER_FID)
    assert selected is not None
    assert selected.authority_status == "human_confirmed"
    assert selected.derivation_method == "model"
    target = current_assertion(row, field_identity("target"))
    assert target is not None
    assert target.authority_status == "unreviewed", "acceptance implied a field confirmation (R12)"

    # The evidence bound from the rehydrated row pins revision 7 and validates
    # against the exported state — the confirmation export and the pin agree.
    binding = _bind(row)
    assert binding.record_revision == 7
    assert resolve_support_binding(binding, lambda _requested: row).validation_status == "validated"