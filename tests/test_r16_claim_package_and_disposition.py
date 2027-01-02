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

"""R16 remainder: the conformance claim package and the signed release disposition.

Why: wave 5 landed the R16 core (per-rule ledger, ``tested_scope``, the
``full_conformance`` invariant, and the same scoped report on the publication
payload, CLI and site). The remainder adds the two artifacts the plan names:
an explicit reference JSON for every candidate conformance claim (the claim
package), and the mechanism by which a proposed release commit's evidence
package becomes signed and the full claim becomes available. Signing is the
owner's act — no code path signs anything or emits a full conformance claim.

How: the claim package is built from real evaluator reports and checked
against the documented lossless mapping; the T16 injections (missing
behavioral evidence, lost selector, unknown extension, invalid vocabulary) are
re-run through the package to prove no incomplete scope ever receives a full
label; the disposition mechanism is exercised for binding, tamper detection and
the evidence gate. Owner signing is simulated only by fixtures — the tests
assert the code itself never produces a signed record. The CLI and site
surfaces are built through their real code paths so the comparison across
surfaces is a comparison of real diagnostics, not reader summaries.
"""

from __future__ import annotations

import copy
import io
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

import pytest
from app import site_publication
from app.celf_conformance import (
    CELF_PROFILE_LABELS,
    CELF_PROFILES,
    CONFORMANCE_CLAIM_PACKAGE_SCHEMA,
    CONFORMANCE_REPORT_SCHEMA,
    FILE_LEVEL_SCOPE,
    FULL_CONFORMANCE_CLAIM_ID,
    RELEASE_DISPOSITION_SCHEMA,
    RELEASE_DISPOSITION_VERIFICATION_SCHEMA,
    build_conformance_claim_package,
    build_release_disposition,
    candidate_claim_id,
    evaluate_celf_conformance,
    labelled_sha256_digest,
    verify_release_disposition,
)
from app.corpus.corpus_publication import serialize_public_record
from app.corpus.corpus_run_config import CorpusRunConfigV2, default_run_envelope
from app.field_assertions import field_identity
from app.headless_corpus_runner import HeadlessCorpusRunner
from app.metadata.metadata_schema import DEFAULT_SCHEMA_ID, default_schema

_STANCE_FID = field_identity("stance")

# A well-formed proposed release commit reference (40 lowercase hex characters).
_COMMIT = "0123456789abcdef0123456789abcdef01234567"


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


def _claim(package: dict, claim_id: str) -> dict:
    return next(
        claim for claim in package["candidate_claims"] if claim["claim_id"] == claim_id
    )


def _owner_signed(disposition: dict) -> dict:
    """Simulate the owner's out-of-band signing act (test fixture, not code).

    The real signature is produced by the owner's tooling and recorded in the
    disposition out of band; this fixture stands in for that record. The
    verification mechanism deliberately delegates cryptographic verification
    to the declared signature form, so the fixture values are placeholders.
    """
    signed = copy.deepcopy(disposition)
    signed["signature"] = {
        "state": "signed",
        "form": "fixture-detached-signature",
        "value": "fixture-signature-bytes",
        "signed_by": "fixture-owner",
        "signed_at": "2027-01-02T00:00:00Z",
    }
    return signed


def _complete_scope_report() -> dict:
    """A simulated complete-scope report (a fixture, not an evaluator output).

    The current file-level evaluator can never reach this state — behavioral
    and deployment evidence stay unevaluated — so this fixture represents the
    shape a future complete-scope evaluation would carry, letting the
    disposition gate be tested on both sides.
    """
    return {
        "report_schema": CONFORMANCE_REPORT_SCHEMA,
        "spec_version": "1.0",
        "contract_versions": {
            "celf_specification": "1.0",
            "publication_format": "derridai-corpus-jsonl-v1",
            "metadata_schema": {"id": DEFAULT_SCHEMA_ID, "schema_version": "2.0.0"},
        },
        "profiles": {
            name: {
                "label": CELF_PROFILE_LABELS[name],
                "status": "conformant",
                "tested": True,
                "scope": FILE_LEVEL_SCOPE,
            }
            for name in CELF_PROFILES
        },
        "tested_scope": {
            "file_level": True,
            "behavioral_evidence": True,
            "deployment_evidence": True,
        },
        "rules": [],
        "extensions": {"preserved": [], "interpreted": False},
        "limitations": [],
        "core": {"status": "conformant", "blockers": []},
        "publication": {"status": "conformant", "blockers": []},
        "conformant": True,
        "full_conformance": True,
    }


# --- The claim package: explicit reference JSON for every candidate claim ----


def test_claim_package_states_every_candidate_claim():
    """One candidate claim per D05 profile, plus the deferred full claim."""
    report = evaluate_celf_conformance({"validation": {}, "schema": _pinned_schema()}, [_record()])
    package = build_conformance_claim_package(report)

    assert package["schema"] == CONFORMANCE_CLAIM_PACKAGE_SCHEMA
    assert package["specification"] == {"id": "celf", "version": "1.0"}
    claim_ids = [claim["claim_id"] for claim in package["candidate_claims"]]
    assert claim_ids == [*map(candidate_claim_id, CELF_PROFILES), FULL_CONFORMANCE_CLAIM_ID]

    # The two file-level profiles are evidenced; the rest are visibly not
    # evaluated rather than silently dropped.
    assert _claim(package, candidate_claim_id("core"))["status"] == "evidenced"
    assert _claim(package, candidate_claim_id("corpus_publication"))["status"] == "evidenced"
    for profile_name in CELF_PROFILES:
        entry = _claim(package, candidate_claim_id(profile_name))
        assert entry["profile_label"] == CELF_PROFILE_LABELS[profile_name]
        assert entry["scope"] == FILE_LEVEL_SCOPE
        assert entry["specification_version"] == "1.0"
        if profile_name not in ("core", "corpus_publication"):
            assert entry["status"] == "not_evaluated"
            assert entry["permitted_statement"] is None
            assert entry["reason"]

    # The full claim is deferred and can never be spoken by the system.
    full = _claim(package, FULL_CONFORMANCE_CLAIM_ID)
    assert full["status"] == "deferred"
    assert full["permitted_statement"] is None
    assert "owner" in full["reason"]
    assert full["report_full_conformance"] is False


def test_claim_package_mapping_is_lossless():
    """The package embeds the report verbatim and projects it without drift."""
    report = evaluate_celf_conformance({"validation": {}, "schema": _pinned_schema()}, [_record()])
    package = build_conformance_claim_package(report)

    # Lossless by construction: the reference report is embedded unchanged.
    assert package["reference_report"] == report
    mapping = package["lossless_mapping"]
    assert mapping["reference_report_digest"] == labelled_sha256_digest(
        report, scope="conformance_report", representation="canonical-json"
    )

    # Every projection quotes the report verbatim; nothing is invented.
    for claim in package["candidate_claims"]:
        assert claim["tested_scope"] == report["tested_scope"]
        assert claim["contract_versions"] == report["contract_versions"]
        assert claim["limitations"] == report["limitations"]
        if claim["profile"]:
            expected_rules = [
                {"code": rule["code"], "outcome": rule["outcome"]}
                for rule in report["rules"]
                if rule["profile"] == claim["profile"]
            ]
            assert claim["rule_outcomes"] == expected_rules


def test_claim_package_refuses_input_that_is_not_a_conformance_report():
    """A foreign or malformed input fails visibly instead of packaging fiction."""
    with pytest.raises(ValueError, match="conformance report"):
        build_conformance_claim_package({"validation": {}})
    with pytest.raises(ValueError, match="conformance report"):
        build_conformance_claim_package({"report_schema": "wrong-schema"})
    with pytest.raises(ValueError, match="profile section"):
        build_conformance_claim_package({"report_schema": CONFORMANCE_REPORT_SCHEMA})


def test_evidenced_statements_never_overclaim_the_evidence():
    """The permitted statement names the tested scope; deferred claims are silent."""
    report = evaluate_celf_conformance({"validation": {}, "schema": _pinned_schema()}, [_record()])
    package = build_conformance_claim_package(report)
    for claim in package["candidate_claims"]:
        if claim["status"] == "evidenced":
            statement = claim["permitted_statement"]
            assert statement is not None
            assert "File-level" in statement
            assert "tested scope" in statement
            assert "behavioral and deployment evidence were not evaluated" in statement
        elif claim["status"] == "deferred":
            assert claim["permitted_statement"] is None


# --- T16 injections re-run through the claim package --------------------------


def test_missing_behavioral_evidence_keeps_the_full_claim_deferred():
    """T16 injection 1: clean files still carry no behavioral evidence."""
    report = evaluate_celf_conformance({"validation": {}, "schema": _pinned_schema()}, [_record()])
    package = build_conformance_claim_package(report)
    for claim in package["candidate_claims"]:
        if claim["status"] == "evidenced":
            assert claim["tested_scope"]["behavioral_evidence"] is False
            assert claim["tested_scope"]["deployment_evidence"] is False
    full = _claim(package, FULL_CONFORMANCE_CLAIM_ID)
    assert full["status"] == "deferred"
    assert full["report_full_conformance"] is False


def test_lost_selector_marks_the_core_claim_non_conformant_in_the_package():
    """T16 injection 2: a lost selector fails the verdict and the claim."""
    dangling = _record(
        field_assertions={_STANCE_FID: [_assertion()]},
        current_field_assertions={_STANCE_FID: "a-dangling"},
    )
    report = evaluate_celf_conformance({"validation": {}}, [dangling])
    package = build_conformance_claim_package(report)

    core = _claim(package, candidate_claim_id("core"))
    assert core["status"] == "non_conformant"
    assert report["conformant"] is False
    outcomes = {item["code"]: item["outcome"] for item in core["rule_outcomes"]}
    assert outcomes["current_selection_unresolvable"] == "fail"
    assert _claim(package, FULL_CONFORMANCE_CLAIM_ID)["status"] == "deferred"


def test_unknown_extension_keeps_the_scope_incomplete():
    """T16 injection 3: a preserved extension term is not verified semantics."""
    record = _record(unknown_extension_field={"nested": "value 0"})
    report = evaluate_celf_conformance({"validation": {}}, [record])
    package = build_conformance_claim_package(report)

    # Nothing invalid, so the file-level claims are evidenced...
    assert _claim(package, candidate_claim_id("core"))["status"] == "evidenced"
    # ...but the scope stays incomplete and the full claim stays deferred.
    assert _claim(package, FULL_CONFORMANCE_CLAIM_ID)["status"] == "deferred"
    joined = " ".join(_claim(package, candidate_claim_id("core"))["limitations"])
    assert "preserved uninterpreted" in joined
    embedded = package["reference_report"]["extensions"]["preserved"]
    assert {"record_id": "r1", "field": "unknown_extension_field"} in embedded


def test_invalid_vocabulary_marks_the_publication_claim_non_conformant():
    """T16 injection 4: a strict vocabulary violation fails the claim."""
    schema = {"fields": [
        {"name": "text_type", "type": "choice", "strict": True,
         "values": [{"value": "verse"}, {"value": "prose"}]},
    ]}
    report = evaluate_celf_conformance({"validation": {}, "schema": schema}, [_record(text_type="drama")])
    package = build_conformance_claim_package(report)

    publication = _claim(package, candidate_claim_id("corpus_publication"))
    assert publication["status"] == "non_conformant"
    outcomes = {item["code"]: item["outcome"] for item in publication["rule_outcomes"]}
    assert outcomes["publication_record_invalid"] == "fail"
    assert _claim(package, FULL_CONFORMANCE_CLAIM_ID)["status"] == "deferred"


# --- The release disposition: the mechanism, never the signature --------------


def test_built_disposition_is_always_unsigned():
    """No code path signs: the built record starts unsigned with null owner fields."""
    report = evaluate_celf_conformance({"validation": {}}, [_record()])
    package = build_conformance_claim_package(report)
    disposition = build_release_disposition(proposed_release_commit=_COMMIT, claim_package=package)

    assert disposition["schema"] == RELEASE_DISPOSITION_SCHEMA
    assert disposition["proposed_release_commit"] == _COMMIT
    assert disposition["claim_package_digest"] == labelled_sha256_digest(
        package, scope="claim_package", representation="canonical-json"
    )
    assert disposition["publication_identity"] is None
    signature = disposition["signature"]
    assert signature["state"] == "unsigned"
    assert signature["form"] is None
    assert signature["value"] is None
    assert signature["signed_by"] is None
    joined = " ".join(disposition["limitations"])
    assert "owner's act" in joined
    assert "full conformance claim" in joined


def test_disposition_refuses_malformed_commit_references():
    """A disposition must name a real Git object id, visibly."""
    report = evaluate_celf_conformance({"validation": {}}, [_record()])
    package = build_conformance_claim_package(report)
    for bad in ("", "not-a-commit", "0123456789abcdef", _COMMIT.upper(), _COMMIT + "0"):
        with pytest.raises(ValueError, match="Git object id"):
            build_release_disposition(proposed_release_commit=bad, claim_package=package)


def test_disposition_refuses_input_that_is_not_a_claim_package():
    for bad in (None, {}, {"schema": "wrong"}):
        with pytest.raises(ValueError, match="claim package"):
            build_release_disposition(proposed_release_commit=_COMMIT, claim_package=bad)


def test_publication_identity_must_be_durable_or_absent():
    """D16: the disposition respects the durable identity or names none."""
    report = evaluate_celf_conformance({"validation": {}}, [_record()])
    package = build_conformance_claim_package(report)

    identity = build_release_disposition(
        proposed_release_commit=_COMMIT,
        claim_package=package,
        publication_identity={
            "corpus_id": "corpus-1",
            "publication_id": "publication-1",
            "publication_version": 2,
        },
    )["publication_identity"]
    assert identity == {
        "corpus_id": "corpus-1",
        "publication_id": "publication-1",
        "publication_version": 2,
    }

    for partial in (
        {"corpus_id": "corpus-1"},
        {"publication_id": "publication-1", "publication_version": 1},
        {"corpus_id": "c", "publication_id": "p", "publication_version": 0},
        {"corpus_id": "c", "publication_id": "p", "publication_version": "1"},
    ):
        with pytest.raises(ValueError, match="D16"):
            build_release_disposition(
                proposed_release_commit=_COMMIT,
                claim_package=package,
                publication_identity=partial,
            )


def test_verification_binds_an_unsigned_disposition_to_its_package():
    report = evaluate_celf_conformance({"validation": {}}, [_record()])
    package = build_conformance_claim_package(report)
    disposition = build_release_disposition(proposed_release_commit=_COMMIT, claim_package=package)
    result = verify_release_disposition(disposition, package)

    assert result["schema"] == RELEASE_DISPOSITION_VERIFICATION_SCHEMA
    assert result["valid"] is True
    assert result["binding_verified"] is True
    assert result["signed"] is False
    assert result["full_conformance_claim_available"] is False
    assert any("unsigned" in reason for reason in result["reasons"])


def test_verification_rejects_a_tampered_package():
    """Any change to the package breaks the digest binding."""
    report = evaluate_celf_conformance({"validation": {}}, [_record()])
    package = build_conformance_claim_package(report)
    disposition = build_release_disposition(proposed_release_commit=_COMMIT, claim_package=package)
    tampered = copy.deepcopy(package)
    tampered["candidate_claims"][0]["status"] = "non_conformant"

    result = verify_release_disposition(disposition, tampered)
    assert result["valid"] is False
    assert result["checks"]["claim_package_digest_matches"] is False
    assert any("does not bind" in reason for reason in result["reasons"])


def test_verification_refuses_a_malformed_commit_in_the_record():
    report = evaluate_celf_conformance({"validation": {}}, [_record()])
    package = build_conformance_claim_package(report)
    disposition = build_release_disposition(proposed_release_commit=_COMMIT, claim_package=package)
    disposition["proposed_release_commit"] = "HEAD"
    result = verify_release_disposition(disposition, package)
    assert result["valid"] is False
    assert result["checks"]["commit_reference_well_formed"] is False


def test_verification_refuses_a_partial_signature():
    """A 'signed' record missing form, value or signer is refused visibly."""
    report = evaluate_celf_conformance({"validation": {}}, [_record()])
    package = build_conformance_claim_package(report)
    disposition = build_release_disposition(proposed_release_commit=_COMMIT, claim_package=package)
    disposition["signature"] = {"state": "signed", "form": "fixture-form", "value": None, "signed_by": None}
    result = verify_release_disposition(disposition, package)
    assert result["signed"] is True
    assert result["full_conformance_claim_available"] is False
    assert any("owner's act" in reason for reason in result["reasons"])


def test_signature_over_incomplete_evidence_never_opens_the_full_claim():
    """The core invariant at the release gate: signing cannot exceed the evidence.

    The file-level package's scope is incomplete by construction, so even a
    fully recorded owner signature leaves the full claim unavailable.
    """
    report = evaluate_celf_conformance({"validation": {}}, [_record()])
    package = build_conformance_claim_package(report)
    disposition = build_release_disposition(proposed_release_commit=_COMMIT, claim_package=package)

    result = verify_release_disposition(_owner_signed(disposition), package)
    assert result["binding_verified"] is True
    assert result["signed"] is True
    assert result["evidence_supports_full_claim"] is False
    assert result["full_conformance_claim_available"] is False
    assert any("exceed its evidence" in reason for reason in result["reasons"])


def test_signature_over_a_non_conformant_package_never_opens_the_full_claim():
    """A failing evaluation stays failed behind a signature."""
    dangling = _record(
        field_assertions={_STANCE_FID: [_assertion()]},
        current_field_assertions={_STANCE_FID: "a-dangling"},
    )
    report = evaluate_celf_conformance({"validation": {}}, [dangling])
    package = build_conformance_claim_package(report)
    disposition = build_release_disposition(proposed_release_commit=_COMMIT, claim_package=package)

    result = verify_release_disposition(_owner_signed(disposition), package)
    assert result["valid"] is True
    assert result["evidence_supports_full_claim"] is False
    assert result["full_conformance_claim_available"] is False


def test_complete_scope_package_with_owner_signature_opens_the_claim():
    """The gate opens only on complete-scope evidence plus a recorded signature.

    Both halves are fixtures here: the complete-scope report represents a
    future full-scope evaluation (the current evaluator never reaches it), and
    the signature stands in for the owner's out-of-band signing act. The test
    pins the gate's shape, not a real signature.
    """
    package = build_conformance_claim_package(_complete_scope_report())
    disposition = build_release_disposition(proposed_release_commit=_COMMIT, claim_package=package)
    assert verify_release_disposition(disposition, package)["full_conformance_claim_available"] is False

    result = verify_release_disposition(_owner_signed(disposition), package)
    assert result["valid"] is True
    assert result["evidence_supports_full_claim"] is True
    assert result["full_conformance_claim_available"] is True
    assert result["reasons"] == []


def test_verification_never_mutates_the_disposition_or_emits_a_signed_record():
    """The mechanism verifies; it never signs. The record stays what the owner made it."""
    report = evaluate_celf_conformance({"validation": {}}, [_record()])
    package = build_conformance_claim_package(report)
    disposition = build_release_disposition(proposed_release_commit=_COMMIT, claim_package=package)
    before = copy.deepcopy(disposition)

    verify_release_disposition(disposition, package)
    verify_release_disposition(_owner_signed(disposition), package)
    assert disposition == before  # verification is read-only
    # The only record the builder can ever produce is unsigned.
    assert build_release_disposition(
        proposed_release_commit=_COMMIT, claim_package=package
    )["signature"]["state"] == "unsigned"


# --- Cross-surface: the CLI run manifest --------------------------------------


class _FakeRepository:
    """Minimal repository for the CLI surface tests (publish is faked upstream)."""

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
        path.write_bytes(b"claim-package-fixture")
        self.repository.publication_integrity_path(self.publication["publication_id"]).write_text(
            "abc  publication-1.jsonl.zst\n", encoding="ascii",
        )
        return dict(self.publication)

    def cancel(self, build_id: str):
        return {"build_id": build_id, "cancel_requested": True}


def _run_profile(tmp_path: Path, publication: dict, profile: str):
    repository = _FakeRepository(tmp_path / "workspace")
    manager = _FakeManager(repository, publication)
    runner = HeadlessCorpusRunner(
        workspace=repository.root, repository=repository, manager=manager, poll_seconds=0.01,
    )
    source = tmp_path / "source.txt"
    source.write_text("Deconstruction begins where structure ends.", encoding="utf-8")
    payload = default_run_envelope().public_snapshot()
    payload["publication"]["profile"] = profile
    config = CorpusRunConfigV2.model_validate(payload)
    output = tmp_path / f"{profile}.jsonl.zst"
    return runner, source, config, output


def test_run_manifest_carries_the_claim_package(tmp_path: Path):
    """The CLI surface emits the explicit reference JSON for every candidate claim."""
    build = {"validation": {}, "schema": _pinned_schema()}
    report = evaluate_celf_conformance(build, [_record()])
    publication = {
        "publication_id": "publication-1",
        "record_count": 1,
        "archive_sha256": "claim-archive-sha",
        "celf_conformant": report["conformant"],
        "celf_conformance": report,
    }
    runner, source, config, output = _run_profile(tmp_path, publication, "celf")
    result = runner.run(source, config, output=output)
    manifest = json.loads(Path(result.manifest or "").read_text(encoding="utf-8"))

    package = manifest["output"]["celf_claim_package"]
    # Diagnostic comparison across surfaces: the manifest's package is built
    # from the same reference report the publication payload carries.
    assert package["schema"] == CONFORMANCE_CLAIM_PACKAGE_SCHEMA
    assert package["reference_report"] == manifest["output"]["celf_conformance"] == report
    assert package == build_conformance_claim_package(report)
    assert _claim(package, FULL_CONFORMANCE_CLAIM_ID)["status"] == "deferred"


def test_research_profile_manifest_carries_no_claim_package(tmp_path: Path):
    """The additive keys stay null outside the celf profile — no silent fabrication."""
    publication = {
        "publication_id": "publication-1",
        "record_count": 1,
        "archive_sha256": "research-archive-sha",
    }
    runner, source, config, output = _run_profile(tmp_path, publication, "research")
    result = runner.run(source, config, output=output)
    manifest = json.loads(Path(result.manifest or "").read_text(encoding="utf-8"))
    assert manifest["output"]["celf_conformant"] is None
    assert manifest["output"]["celf_conformance"] is None
    assert manifest["output"]["celf_claim_package"] is None


# --- Cross-surface: the site projection ----------------------------------------


def _site_bundle(monkeypatch: pytest.MonkeyPatch, record_profile: str = "complete") -> dict:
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
        store_name="derrida", works=["Glas"], title="Site", record_profile=record_profile,
    )
    with zipfile.ZipFile(io.BytesIO(bundle.payload)) as archive:
        runtime = archive.read("derridai-site.js").decode("utf-8")
    payload = runtime[len(f"globalThis.{site_publication.PACKAGE_GLOBAL}="):].split(";\n", 1)[0]
    return json.loads(payload)


def test_site_block_states_candidate_claims_in_the_shared_vocabulary(monkeypatch: pytest.MonkeyPatch):
    """The site uses the same claim vocabulary and claims no more than a projection."""
    package = _site_bundle(monkeypatch)
    conformance = package["manifest"]["celf_conformance"]

    claims = conformance["candidate_claims"]
    claim_ids = [claim["claim_id"] for claim in claims]
    assert claim_ids == [*map(candidate_claim_id, CELF_PROFILES), FULL_CONFORMANCE_CLAIM_ID]
    statuses = {claim["claim_id"]: claim["status"] for claim in claims}
    assert statuses[candidate_claim_id("core")] == "evidenced"
    assert statuses[candidate_claim_id("corpus_publication")] == "evidenced"
    for profile_name in CELF_PROFILES:
        if profile_name not in ("core", "corpus_publication"):
            assert statuses[candidate_claim_id(profile_name)] == "not_evaluated"
    full = claims[-1]
    assert full["status"] == "deferred"
    assert "derivative projection" in full["reason"]
    # The site never carries a full label, consistent with the other surfaces.
    assert conformance["full_conformance"] is False


def test_site_core_claim_fails_when_a_required_field_is_missing(monkeypatch: pytest.MonkeyPatch):
    """A projection missing a Core field reports non-conformance, not silence."""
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
    # The reader-profile projection keeps Core fields; simulate a Core failure
    # by checking the layer description the site builds from real records.
    record = _record(work="Glas", source_document_id="")
    monkeypatch.setattr(
        site_publication.store,
        "export_site_projection",
        lambda store_name, works: {
            "store": {"name": store_name, "filter_fields": ["work"]},
            "records": [{"record": record, "embedding": None}],
        },
    )
    # Site creation validates records first; a Core-invalid record is refused
    # there instead of ever reaching the claim projection.
    with pytest.raises(ValueError):
        site_publication.build_site_bundle(store_name="derrida", works=["Glas"], title="Site")


# --- The round-trip obligation (T16): real code paths, not reader summaries ----


def test_claim_package_round_trips_through_json_without_loss():
    """The package is machine-readable evidence: it survives serialization exactly."""
    report = evaluate_celf_conformance({"validation": {}, "schema": _pinned_schema()}, [_record()])
    package = build_conformance_claim_package(report)
    revived = json.loads(json.dumps(package, ensure_ascii=False))
    assert revived == package
    # The digest binds the canonical bytes of the revived package too.
    disposition = build_release_disposition(proposed_release_commit=_COMMIT, claim_package=revived)
    assert verify_release_disposition(disposition, revived)["binding_verified"] is True


def test_publication_serialization_does_not_alter_the_claim_evidence():
    """The reference report quotes published Records without re-deriving them (D26)."""
    record = _record(record_revision=3)
    report = evaluate_celf_conformance({"validation": {}}, [record])
    package = build_conformance_claim_package(report)
    # The evaluator normalizes for checking but the package quotes the report;
    # no Record revision is fabricated anywhere in the evidence.
    assert package["reference_report"]["report_schema"] == CONFORMANCE_REPORT_SCHEMA
    assert "record_revision" not in json.dumps(package["candidate_claims"])
    # The published projection of the same record keeps its declared revision.
    assert serialize_public_record(record)["record_revision"] == 3