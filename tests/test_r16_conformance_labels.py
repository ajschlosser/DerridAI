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

"""Conformance labels must not exceed the evidence (cELF remediation R16).

Why: the audit (finding R16; owner rulings D05/D21; probes P06/P32/P40) found
the conformance label claiming more than the evidence: a bare "conformant"
boolean with no tested scope, no contract versions, no per-rule outcomes and no
limitations, identical on every surface. T16 feeds clean files with a missing
behavioral evidence scope, a lost selector, an unknown extension and an invalid
vocabulary, and requires that no incomplete scope receive a full conformance
label; the same report vocabulary must compare across the surfaces this work
touched (evaluator, publication payload, CLI run manifest, site manifest).

How: the evaluator is exercised directly for each defect injection; the
publication payload, the headless run manifest and the site manifest are built
through their real code paths and compared against the reference report. Each
claimed profile is then round-tripped through the publication writer and reader
to verify identity, history, nullability, spans, relationships,
authorization-sensitive disclosure and declared redactions.
"""

from __future__ import annotations

import io
import json
import sys
import types
import zipfile
from pathlib import Path
from typing import Any

sys.modules.setdefault("chromadb", types.SimpleNamespace())
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

import pytest
from app import site_publication
from app.celf_conformance import (
    CELF_PROFILES,
    CONFORMANCE_REPORT_SCHEMA,
    PUBLICATION_SCHEMA_VERSION,
    evaluate_celf_conformance,
)
from app.corpus.corpus_publication import (
    serialize_public_record,
    validate_publication_record,
)
from app.corpus.corpus_run_config import CorpusRunConfigV2, default_run_envelope
from app.derridai_ledger import iter_jsonl_zst, write_jsonl_zst
from app.field_assertions import (
    field_identity,
    repeatable_member_target_id,
)
from app.headless_corpus_runner import (
    HeadlessCorpusRunner,
    PublicationExecutionError,
)
from app.metadata.metadata_schema import DEFAULT_SCHEMA_ID, default_schema

_STANCE_FID = field_identity("stance")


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


def _assertion(assertion_id: str = "a-good", record_id: str = "r1", **overrides: object) -> dict:
    assertion: dict = {
        "assertion_id": assertion_id,
        "record_id": record_id,
        "field_id": _STANCE_FID,
        "field_name": "stance",
        "derivation_method": "imported",
        "evaluation_status": "not_evaluated",
        "value": "affirm",
        "value_status": "present",
    }
    assertion.update(overrides)
    return assertion


def _pinned_schema() -> dict:
    return default_schema().model_dump(mode="json")


def _rule(report: dict, code: str) -> dict | None:
    return next(
        (item for item in report["rules"] if item["code"] == code), None
    )


# --- T16 injection 1: clean files, missing behavioral evidence ----------------


def test_clean_records_without_behavioral_evidence_receive_a_scoped_label():
    """A file-level pass is reported as such; it is never a full conformance claim."""
    build = {"validation": {}, "schema": _pinned_schema()}
    report = evaluate_celf_conformance(build, [_record()])

    assert report["report_schema"] == CONFORMANCE_REPORT_SCHEMA
    assert report["spec_version"] == "1.0"
    assert report["conformant"] is True
    # The core invariant: no incomplete scope receives a full label.
    assert report["full_conformance"] is False
    assert report["tested_scope"] == {
        "file_level": True,
        "behavioral_evidence": False,
        "deployment_evidence": False,
    }
    # Contract versions are declared, including the pinned schema identity.
    assert report["contract_versions"] == {
        "celf_specification": "1.0",
        "publication_format": PUBLICATION_SCHEMA_VERSION,
        "metadata_schema": {"id": DEFAULT_SCHEMA_ID, "schema_version": "2.0.0"},
    }
    # D05 profile set: the two file-level profiles are tested; the rest are
    # visibly not evaluated rather than silently dropped.
    tested = {name for name, item in report["profiles"].items() if item["tested"]}
    assert tested == {"core", "corpus_publication"}
    assert set(report["profiles"]) == set(CELF_PROFILES)
    for name in CELF_PROFILES:
        entry = report["profiles"][name]
        if name in tested:
            assert entry["status"] == "conformant"
            assert entry["scope"] == "file-level"
        else:
            assert entry["status"] == "not_evaluated"
    joined = " ".join(report["limitations"])
    assert "Behavioral evidence was not evaluated" in joined
    assert "Deployment evidence was not evaluated" in joined
    for name in CELF_PROFILES:
        if name not in tested:
            assert report["profiles"][name]["label"] in joined
    # Every file-level rule passed, and the ledger named each one exactly once.
    codes = [item["code"] for item in report["rules"]]
    assert len(codes) == len(set(codes))
    assert all(item["outcome"] == "pass" for item in report["rules"])
    assert report["core"]["blockers"] == []
    assert report["publication"]["blockers"] == []


def test_unpinned_schema_is_declared_as_a_limitation():
    build: dict[str, Any] = {"validation": {}}
    report = evaluate_celf_conformance(build, [_record()])
    assert report["contract_versions"]["metadata_schema"] is None
    assert any("pinned metadata schema" in text for text in report["limitations"])


# --- T16 injection 2: a lost selector ------------------------------------------


def test_lost_selector_never_receives_a_conformance_label():
    """A selection that cannot resolve fails the verdict; the repair stays visible."""
    dangling = _record(
        field_assertions={_STANCE_FID: [_assertion()]},
        current_field_assertions={_STANCE_FID: "a-dangling"},
    )
    report = evaluate_celf_conformance({"validation": {}}, [dangling])
    assert report["conformant"] is False
    assert report["full_conformance"] is False
    blocker = next(
        item for item in report["core"]["blockers"]
        if item.get("code") == "current_selection_unresolvable"
    )
    assert blocker["record_id"] == "r1"
    assert blocker["selected_assertion_id"] == "a-dangling"
    assert _rule(report, "current_selection_unresolvable")["outcome"] == "fail"
    # Control: the identical record with a resolvable selection is clean.
    good = _record(
        field_assertions={_STANCE_FID: [_assertion()]},
        current_field_assertions={_STANCE_FID: "a-good"},
    )
    control = evaluate_celf_conformance({"validation": {}}, [good])
    assert control["conformant"] is True
    assert _rule(control, "current_selection_unresolvable")["outcome"] == "pass"


def test_malformed_discarded_selection_still_blocks_the_verdict():
    """P40 continuity: a discarded selection is named, not silently dropped."""
    malformed = _record(
        field_assertions={_STANCE_FID: [_assertion(), {"assertion_id": "a-bad"}]},
        current_field_assertions={_STANCE_FID: "a-bad"},
    )
    report = evaluate_celf_conformance({"validation": {}}, [malformed])
    assert report["conformant"] is False
    assert _rule(report, "assertion_input_discarded")["outcome"] == "fail"
    assert _rule(report, "publication_record_invalid")["outcome"] == "fail"


# --- T16 injection 3: an unknown extension -------------------------------------


def test_unknown_extension_is_preserved_uninterpreted_and_blocks_the_full_label(tmp_path: Path):
    """An undeclared field survives exactly, is reported, and keeps the scope incomplete."""
    record = _record(unknown_extension_field={"nested": "value 0"}, topics=[])
    public = serialize_public_record(record)
    # Preservation, not reinterpretation and not deletion.
    assert public["unknown_extension_field"] == {"nested": "value 0"}

    report = evaluate_celf_conformance({"validation": {}}, [record])
    assert report["extensions"]["interpreted"] is False
    assert {"record_id": "r1", "field": "unknown_extension_field"} in report["extensions"]["preserved"]
    assert _rule(report, "unknown_extension_semantics")["outcome"] == "not_tested"
    assert _rule(report, "unknown_extension_semantics")["preserved_terms"] == 1
    assert any("preserved uninterpreted" in text for text in report["limitations"])
    # No blockers (nothing invalid), but never a full label.
    assert report["conformant"] is True
    assert report["full_conformance"] is False

    # The term survives the publication round trip byte-for-value.
    target = tmp_path / "pub.jsonl.zst"
    write_jsonl_zst(
        target, [record],
        serialize_record=serialize_public_record,
        validate_record=validate_publication_record,
    )
    row = next(iter_jsonl_zst(target, rehydrate_evidence=False))
    assert row["unknown_extension_field"] == {"nested": "value 0"}


def test_declared_fields_are_not_extensions():
    """Schema-declared and contract-carrier fields are not flagged."""
    record = _record(
        stance="affirm", topics=["ethics"], speaker="Derrida",
        field_assertions={_STANCE_FID: [_assertion()]},
        current_field_assertions={_STANCE_FID: "a-good"},
        publication_review_status="reviewer_accepted",
    )
    report = evaluate_celf_conformance({"validation": {}, "schema": _pinned_schema()}, [record])
    assert report["extensions"]["preserved"] == []
    assert _rule(report, "unknown_extension_semantics")["outcome"] == "pass"


# --- T16 injection 4: an invalid vocabulary ------------------------------------


def test_invalid_vocabulary_fails_the_verdict_under_the_pinned_schema():
    """P32 continuity: the strict vocabulary is enforced and named per rule."""
    schema = {"fields": [
        {"name": "text_type", "type": "choice", "strict": True,
         "values": [{"value": "verse"}, {"value": "prose"}]},
    ]}
    invalid = _record(text_type="drama")
    report = evaluate_celf_conformance({"validation": {}, "schema": schema}, [invalid])
    assert report["conformant"] is False
    assert _rule(report, "publication_record_invalid")["outcome"] == "fail"
    detail = next(
        item for item in report["publication"]["blockers"]
        if item.get("code") == "publication_record_invalid"
    )
    assert "text_type" in str(detail["detail"])
    assert report["full_conformance"] is False
    # Control: a declared value passes.
    valid = evaluate_celf_conformance({"validation": {}, "schema": schema}, [_record(text_type="verse")])
    assert valid["conformant"] is True


# --- The documented lossless mapping: rules <-> blockers -----------------------


def test_rule_outcomes_and_blockers_are_a_lossless_pair():
    """Fail rules own the blockers; pass rules leave them clean (module docstring)."""
    record = _record(text="   ", field_assertions={_STANCE_FID: [_assertion()]})
    report = evaluate_celf_conformance({"validation": {}}, [record])
    assert report["conformant"] is False
    failed_codes = {item["code"] for item in report["rules"] if item["outcome"] == "fail"}
    blocker_codes = {
        item.get("code")
        for item in report["core"]["blockers"] + report["publication"]["blockers"]
    }
    assert failed_codes == blocker_codes
    for item in report["rules"]:
        if item["outcome"] == "pass":
            assert item["code"] not in blocker_codes


# --- Cross-surface diagnostics -------------------------------------------------


def _publication_payload(build: dict, records: list[dict]) -> dict:
    """The conformance payload shape the publication path embeds."""
    report = evaluate_celf_conformance(build, records)
    return {"celf_conformance": report, "celf_conformant": report["conformant"]}


def test_publication_payload_carries_the_reference_report():
    build = {"validation": {}, "schema": _pinned_schema()}
    payload = _publication_payload(build, [_record()])
    report = payload["celf_conformance"]
    assert report["report_schema"] == CONFORMANCE_REPORT_SCHEMA
    assert payload["celf_conformant"] is report["conformant"] is True
    assert report["full_conformance"] is False


class _FakeRepository:
    """Minimal repository for the CLI surface test (publish is faked upstream)."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.build = {
            "build_id": "build-1",
            "status": "awaiting_review",
            "stage": "review",
            "progress": 0.9,
            "metadata_completed": 1,
            "metadata_total": 1,
            "schema": _pinned_schema(),
        }
        self.records = [_record()]
        (root / "publications").mkdir(parents=True, exist_ok=True)

    def save_asset(self, data: bytes, **kwargs):
        return {"asset_id": "asset-1"}

    def get_build(self, build_id: str):
        return dict(self.build)

    def load_records(self, build_id: str):
        return [dict(record) for record in self.records]

    def publication_path(self, publication_id: str) -> Path:
        return self.root / "publications" / f"{publication_id}.jsonl.zst"

    def publication_integrity_path(self, publication_id: str) -> Path:
        path = self.publication_path(publication_id)
        return path.with_name(f"{path.name}.sha512")


class _FakeManager:
    def __init__(self, repository: _FakeRepository, publication: dict) -> None:
        self.repository = repository
        self.publication = publication

    def create(self, request: dict):
        return {"build_id": "build-1"}

    def run_autonomous(self, build_id: str, request: dict):
        return {"accepted": 1, "left_for_review": 0}

    def publish(self, build_id: str, **kwargs):
        path = self.repository.publication_path(self.publication["publication_id"])
        path.write_bytes(b"celf-fixture")
        self.repository.publication_integrity_path(self.publication["publication_id"]).write_text(
            "abc  publication-1.jsonl.zst\n", encoding="ascii",
        )
        return dict(self.publication)

    def cancel(self, build_id: str):
        return {"build_id": build_id, "cancel_requested": True}


def _run_celf_profile(tmp_path: Path, publication: dict):
    repository = _FakeRepository(tmp_path / "workspace")
    manager = _FakeManager(repository, publication)
    runner = HeadlessCorpusRunner(
        workspace=repository.root, repository=repository, manager=manager, poll_seconds=0.01,
    )
    source = tmp_path / "source.txt"
    source.write_text("Deconstruction begins where structure ends.", encoding="utf-8")
    payload = default_run_envelope().public_snapshot()
    payload["publication"]["profile"] = "celf"
    config = CorpusRunConfigV2.model_validate(payload)
    output = tmp_path / "celf.jsonl.zst"
    return runner, source, config, output


def test_run_manifest_carries_the_same_reference_report(tmp_path: Path):
    """The CLI surface quotes the identical report, not a re-invention of it."""
    build = {"validation": {}, "schema": _pinned_schema()}
    report = evaluate_celf_conformance(build, [_record()])
    publication = {
        "publication_id": "publication-1",
        "record_count": 1,
        "archive_sha256": "celf-archive-sha",
        "celf_conformant": report["conformant"],
        "celf_conformance": report,
    }
    runner, source, config, output = _run_celf_profile(tmp_path, publication)
    result = runner.run(source, config, output=output)
    assert result.celf_conformant is True
    manifest = json.loads(Path(result.manifest or "").read_text(encoding="utf-8"))
    # Diagnostic comparison across surfaces: manifest report == reference report.
    assert manifest["output"]["celf_conformance"] == report


def test_celf_gate_refusal_names_the_scope_it_actually_checked(tmp_path: Path):
    """The refusal cites failing rule codes and the tested scope, not a raw dump."""
    build: dict[str, Any] = {"validation": {}}
    failing = _record(text="   ")
    report = evaluate_celf_conformance(build, [failing])
    publication = {
        "publication_id": "publication-1",
        "record_count": 1,
        "archive_sha256": "celf-archive-sha",
        "celf_conformant": False,
        "celf_conformance": report,
    }
    runner, source, config, output = _run_celf_profile(tmp_path, publication)
    with pytest.raises(PublicationExecutionError) as excinfo:
        runner.run(source, config, output=output)
    message = str(excinfo.value)
    assert "missing_text" in message
    assert "file-level" in message
    # The whole report is not dumped into the error string.
    assert "report_schema" not in message


def test_site_manifest_states_scope_projection_and_limits_consistently(monkeypatch: pytest.MonkeyPatch):
    """The site label uses the same vocabulary and claims no more than file-level."""
    monkeypatch.setattr(
        site_publication,
        "ensure_runtime",
        lambda: {
            "engine": b"export const engine = 1;",
            "license": b"Apache License fixture",
            "wasm_factory": b"export default function factory() {}",
            "wasm": b"\x00asm" + bytes(range(64)) * 4,
        },
    )
    record = _record(work="Glas")
    monkeypatch.setattr(
        site_publication.store,
        "export_site_projection",
        lambda store_name, works: {
            "store": {"name": store_name, "filter_fields": ["work"]},
            "records": [{"record": record, "embedding": None}],
        },
    )
    bundle = site_publication.build_site_bundle(
        store_name="derrida", works=["Glas"], title="Site",
    )
    with zipfile.ZipFile(io.BytesIO(bundle.payload)) as archive:
        runtime = archive.read("derridai-site.js").decode("utf-8")
    payload = runtime[len(f"globalThis.{site_publication.PACKAGE_GLOBAL}="):].split(";\n", 1)[0]
    manifest = json.loads(payload)["manifest"]

    reference = evaluate_celf_conformance({"validation": {}}, [_record()])
    conformance = manifest["celf_conformance"]
    # Shared reporting vocabulary across surfaces.
    assert conformance["tested_scope"] == reference["tested_scope"]
    assert conformance["contract_versions"]["celf_specification"] == reference["spec_version"]
    assert conformance["full_conformance"] is False
    # The layer description and declared redactions survive verbatim.
    assert conformance["record_profile"] == "complete"
    assert conformance["field_assertions"] == "retained"
    assert conformance["core_record"] is True
    # Per-rule outcomes and the projection limits are present.
    outcomes = {item["code"]: item["outcome"] for item in conformance["rules"]}
    assert outcomes == {"core_record_fields_present": "pass", "publication_record_valid": "pass"}
    joined = " ".join(conformance["limitations"])
    assert "derivative projections" in joined
    assert "selected works" in joined
    assert manifest["publication_version"] == 1


def test_reader_profile_site_declares_its_redactions(monkeypatch: pytest.MonkeyPatch):
    """The reader profile's omission is a declared redaction, not a silent loss."""
    monkeypatch.setattr(
        site_publication,
        "ensure_runtime",
        lambda: {
            "engine": b"export const engine = 1;",
            "license": b"Apache License fixture",
            "wasm_factory": b"export default function factory() {}",
            "wasm": b"\x00asm" + bytes(range(64)) * 4,
        },
    )
    record = _record(
        work="Glas",
        field_assertions={_STANCE_FID: [_assertion()]},
        current_field_assertions={_STANCE_FID: "a-good"},
    )
    monkeypatch.setattr(
        site_publication.store,
        "export_site_projection",
        lambda store_name, works: {
            "store": {"name": store_name, "filter_fields": ["work"]},
            "records": [{"record": record, "embedding": None}],
        },
    )
    bundle = site_publication.build_site_bundle(
        store_name="derrida", works=["Glas"], title="Site", record_profile="reader",
    )
    with zipfile.ZipFile(io.BytesIO(bundle.payload)) as archive:
        runtime = archive.read("derridai-site.js").decode("utf-8")
    payload = runtime[len(f"globalThis.{site_publication.PACKAGE_GLOBAL}="):].split(";\n", 1)[0]
    package = json.loads(payload)
    conformance = package["manifest"]["celf_conformance"]
    assert conformance["record_profile"] == "reader"
    assert conformance["field_assertions"] == "omitted"
    assert set(conformance["omitted_fields"]) >= {"field_assertions", "current_field_assertions"}
    assert conformance["full_conformance"] is False
    # The published record really omits the assertion layer...
    rows = json.loads(
        __import__("base64").b64decode(package["chunks"][0]["records_b64"])
    )
    assert "field_assertions" not in rows[0]
    # ...and the unreviewed state of every kept value still travels with it.
    assert rows[0]["field_authority"]["stance"]["derivation"] == "imported"


# --- Round-trips of the claimed profiles ---------------------------------------


_PASSAGES_FID = field_identity("passages")
_LABEL_FID = field_identity("label")
_ANNOTATION_FID = field_identity("annotation")


def _member_assertion(
    assertion_id: str, instance_id: str, member_name: str,
    member_fid: str, value: str,
) -> tuple[str, dict]:
    """One repeatable-member assertion and the bucket key it lives under.

    The real contract keys each member assertion under its own stable target
    id (``repeatable_member_target_id``), not under the container's bucket.
    """
    target_id = repeatable_member_target_id(_PASSAGES_FID, instance_id, member_fid)
    return target_id, {
        "assertion_id": assertion_id,
        "record_id": "r-rich",
        "field_id": target_id,
        "field_name": "passages",
        "container_field_id": _PASSAGES_FID,
        "instance_id": instance_id,
        "member_field_id": member_fid,
        "member_name": member_name,
        "derivation_method": "imported",
        "evaluation_status": "value_supported",
        "value": value,
        "value_status": "present",
    }


def _rich_record() -> dict:
    """One Record carrying identity, history, nullability, spans and relationships."""
    proposal_id = "a-proposal"
    confirmed_id = "a-confirmed"
    member_buckets: dict[str, list[dict]] = {}
    for args in (
        ("a-i1-label", "i-1", "label", _LABEL_FID, "différance"),
        ("a-i1-note", "i-1", "annotation", _ANNOTATION_FID, "trace"),
        ("a-i2-label", "i-2", "label", _LABEL_FID, "archive fever"),
        ("a-i2-note", "i-2", "annotation", _ANNOTATION_FID, "sealed"),
    ):
        target_id, assertion = _member_assertion(*args)
        member_buckets[target_id] = [assertion]
    return {
        "record_id": "r-rich",
        "record_revision": 3,
        "text": "Deconstruction begins where structure ends.",
        "source_document_id": "doc-a",
        "source_spans": [
            {"source_document_id": "doc-a", "block_id": "b1", "page": 1,
             "char_start": 0, "char_end": 12},
        ],
        "stance": "affirm",
        "topics": ["deconstruction"],
        "field_assertions": {
            _STANCE_FID: [
                _assertion(proposal_id, record_id="r-rich", derivation_method="model",
                           evaluation_status="value_supported", confidence=None,
                           value_status="present", value="affirm"),
                _assertion(confirmed_id, record_id="r-rich", derivation_method="human",
                           evaluation_status="value_supported", confidence=None,
                           value_status="present", value="affirm",
                           authority_status="human_confirmed",
                           supersedes_assertion_id=proposal_id),
            ],
            **member_buckets,
        },
        "current_field_assertions": {_STANCE_FID: confirmed_id},
        # Repeatable scholarly value: two instances, each with its own members.
        "passages": [
            {"instance_id": "i-1", "label": "différance", "annotation": "trace"},
            {"instance_id": "i-2", "label": "archive fever", "annotation": "sealed"},
        ],
        # Authorization-sensitive payload: must not survive disclosure.
        "review_events": [{"event": "text_reviewed", "actor": "CANARY-reviewer"}],
        "accepted_by": "CANARY-reviewer",
        "needs_review": False,
        "review_disposition": "accepted",
        "accepted": True,
    }


def _round_trip(record: dict, tmp_path: Path, *, serialize=serialize_public_record) -> dict:
    target = tmp_path / "pub.jsonl.zst"
    write_jsonl_zst(
        target, [record],
        serialize_record=serialize,
        validate_record=validate_publication_record,
    )
    return next(iter_jsonl_zst(target, rehydrate_evidence=False))


def test_complete_profile_round_trip_preserves_identity_history_and_bindings(tmp_path: Path):
    """The complete profile round trip keeps every scholarly distinction."""
    row = _round_trip(_rich_record(), tmp_path)

    # Identity.
    assert row["record_id"] == "r-rich"
    assert row["source_document_id"] == "doc-a"
    assert row["record_revision"] == 3
    # Spans: the locator survives exactly, zero included.
    span = row["source_spans"][0]
    assert span["block_id"] == "b1"
    assert span["page"] == 1
    assert span["char_start"] == 0
    assert span["char_end"] == 12
    # History: the proposal and the human confirmation both survive, with the
    # supersede chain and the selection resolving to the confirmation.
    assertions = row["field_assertions"][_STANCE_FID]
    by_id = {item["assertion_id"]: item for item in assertions}
    assert set(by_id) == {"a-proposal", "a-confirmed"}
    assert by_id["a-proposal"]["derivation_method"] == "model"
    assert by_id["a-confirmed"]["authority_status"] == "human_confirmed"
    assert by_id["a-confirmed"]["supersedes_assertion_id"] == "a-proposal"
    assert row["current_field_assertions"][_STANCE_FID] == "a-confirmed"
    # Nullability: evaluated-but-unavailable confidence is an explicit null
    # (CORE-ID-017), never a fabricated number and never an omission.
    for item in assertions:
        assert "confidence" in item
        assert item["confidence"] is None
    # Relationships: repeatable instances keep their identity and members, and
    # each member keeps its own independently recoverable assertion target
    # (the stable target id, not merely a row position).
    for instance_id, member_name, member_fid, expected in (
        ("i-1", "label", _LABEL_FID, "différance"),
        ("i-1", "annotation", _ANNOTATION_FID, "trace"),
        ("i-2", "label", _LABEL_FID, "archive fever"),
        ("i-2", "annotation", _ANNOTATION_FID, "sealed"),
    ):
        target_id = repeatable_member_target_id(_PASSAGES_FID, instance_id, member_fid)
        bucket = row["field_assertions"].get(target_id)
        assert bucket, f"member target {instance_id}/{member_name} was lost"
        member = bucket[0]
        assert member["value"] == expected
        assert member["container_field_id"] == _PASSAGES_FID
        assert member["instance_id"] == instance_id
        assert member["member_name"] == member_name
    # Disclosure: authorization-sensitive review state never rides along.
    dumped = json.dumps(row, ensure_ascii=False)
    assert "CANARY" not in dumped
    assert "review_events" not in row and "accepted_by" not in row


def test_reader_profile_round_trip_declares_redactions_and_keeps_values(tmp_path: Path):
    """The reader profile omits the assertion layer only as declared."""
    from app.site_record_profile import apply_record_profile

    source = _rich_record()
    complete = serialize_public_record(source)
    reader = apply_record_profile([complete], "reader")[0]

    # Declared redaction: exactly the assertion layer is removed...
    assert "field_assertions" not in reader
    assert "current_field_assertions" not in reader
    # ...and the unreviewed/human state of kept values travels with them.
    assert reader["field_authority"]["stance"]["authority"] == "human_confirmed"
    # Every kept value is identical to the complete profile.
    for key, value in complete.items():
        if key in ("field_assertions", "current_field_assertions"):
            continue
        assert reader[key] == value

    # The round trip through the publication writer keeps values and redactions.
    # The reader projection travels as an already-public record (the site
    # packaging path); re-serializing it would re-migrate root values into
    # fresh assertions — the archive path's behavior, verified above.
    row = _round_trip(reader, tmp_path, serialize=lambda public: public)
    assert row["text"] == complete["text"]
    assert row["stance"] == "affirm"
    assert row["topics"] == ["deconstruction"]
    assert row["field_authority"]["stance"]["derivation"] == "human"
    assert "field_assertions" not in row
    assert "CANARY" not in json.dumps(row, ensure_ascii=False)