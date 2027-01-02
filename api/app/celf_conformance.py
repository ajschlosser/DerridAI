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

"""Deterministic cELF conformance evaluation with an explicit, scoped claim report.

Why this module reports scope and limitations, not just a verdict (cELF remediation
R16): a conformance label is a claim, and a claim must not exceed the evidence
behind it. This evaluator checks *file-level* record structure, identity and
integrity. It does not observe review workflow or runtime behavior, and it does
not deploy anything. An artifact that passes every file-level check therefore
earns the words "file-level conformance verified for the tested profiles" — never
a bare, unqualified "conformant". The core invariant implemented here: **no
incomplete scope receives a full conformance label** (`full_conformance` stays
false while any tested scope, profile or extension semantics remain unevaluated).

The report is the explicit reference JSON for every candidate conformance claim
(D05). Surfaces that render a summary — the publication payload, the headless CLI
run manifest, the static-site manifest — carry this report (or a documented
lossless projection of it):

- ``spec_version`` (kept) equals ``contract_versions.celf_specification``.
- ``core`` / ``publication`` blockers are exactly the ``rules`` entries with
  ``outcome == "fail"`` for that profile, in evaluation order.
- ``conformant`` means "no blockers within the tested scope"; it is not a claim
  of full conformance. ``full_conformance`` is the only field that may ever
  support an unqualified label, and it requires complete tested scope.

Profiles (owner ruling D05, 2027-01-02): Core, Evidence, Claim-Binding,
Reproducible Research, Researcher-Controlled Execution, Retrieval,
CorpusPublication. This evaluator tests Core and CorpusPublication at file
level; the remaining profiles are reported ``not_evaluated`` with a matching
limitation rather than silently dropped.

Unknown extension terms (SPECIFICATION.md "Unknown extensions"): a Record field
that no authoritative contract visible to the evaluator declares is preserved
exactly as-is — never reinterpreted, never dropped — and reported as an
unverified limitation. Preservation is spec-preferred behavior; silence would
not be.

A lost selector is treated the same way: a current selection that cannot be
resolved in the record's own assertion bucket fails the verdict
(`current_selection_unresolvable`), checked on the raw Record so that
normalization's silent repair cannot hide it. A publication whose declared
selection cannot be honored as declared earns no conformance label.
"""

from __future__ import annotations

from typing import Any

from .corpus.corpus_metadata import (
    ALLOWED_METADATA_FIELDS,
    FIXED_RECORD_METADATA_FIELDS,
    SOURCE_BOUND_FIELDS,
)
from .corpus.corpus_models import RecordMetadataModel
from .corpus.corpus_publication import (
    serialize_public_record,
    validate_publication_record,
)
from .field_assertions import current_assertions

# The serialization-profile contract version for the publication format. This is
# the single source of truth: the build manager re-exports the name for its
# facade, and every conformance report quotes it under `contract_versions`.
PUBLICATION_SCHEMA_VERSION = "derridai-corpus-jsonl-v1"

CELF_SPECIFICATION_VERSION = "1.0"
CONFORMANCE_REPORT_SCHEMA = "derridai-celf-conformance-report-v1"

# Owner ruling D05 (2027-01-02): the target profile set. Claims stay
# evidence-backed; the set fixes what may be *reported*, not what is claimed
# without evidence.
CELF_PROFILES: tuple[str, ...] = (
    "core",
    "evidence",
    "claim_binding",
    "reproducible_research",
    "researcher_controlled_execution",
    "retrieval",
    "corpus_publication",
)
CELF_PROFILE_LABELS: dict[str, str] = {
    "core": "Core",
    "evidence": "Evidence",
    "claim_binding": "Claim-Binding",
    "reproducible_research": "Reproducible Research",
    "researcher_controlled_execution": "Researcher-Controlled Execution",
    "retrieval": "Retrieval",
    "corpus_publication": "CorpusPublication",
}

# The profiles this evaluator can check, and the only scope it checks them in.
# Every other profile is reported not_evaluated; behavioral and deployment
# evidence is never inferred from file-level checks.
_FILE_LEVEL_PROFILES = ("core", "corpus_publication")

_SOURCE_INTEGRITY_KEYS = (
    "missing_block_ids",
    "missing_source_unit_ids",
    "duplicate_block_ids",
    "unknown_source_unit_ids",
    "source_reference_errors",
    "source_conservation_errors",
    "text_fidelity_errors",
    "source_order_errors",
)

# Record fields whose meaning the publication contract declares, so their
# presence is not an "unknown extension". Source-bound identity/text/locator
# fields, the fixed scholarly metadata fields, the legacy-compatible metadata
# allow-list, the record-metadata model, and the carriers the publication
# contract itself defines. Anything else is an extension term: preserved,
# uninterpreted, and reported.
_CONTRACT_CARRIER_FIELDS = frozenset({
    "field_assertions",
    "current_field_assertions",
    "field_assertion_errors",
    "publication_review_status",
    "provenance_warnings",
    "review_notes",
    "field_authority",
})
_KNOWN_RECORD_FIELDS = (
    set(SOURCE_BOUND_FIELDS)
    | set(FIXED_RECORD_METADATA_FIELDS)
    | set(ALLOWED_METADATA_FIELDS)
    | set(RecordMetadataModel.model_fields)
    | _CONTRACT_CARRIER_FIELDS
    | {"record_id", "text", "source_document_id", "source_spans"}
)


def _status(blockers: list[dict[str, Any]]) -> str:
    return "conformant" if not blockers else "non_conformant"


def _schema_identity(schema: Any) -> dict[str, str] | None:
    """The pinned schema's identity, for the report's contract versions."""
    if not isinstance(schema, dict):
        return None
    identity: dict[str, str] = {}
    for key in ("id", "schema_version"):
        value = schema.get(key)
        if value not in (None, ""):
            identity[key] = str(value)
    return identity or None


def _schema_field_names(schema: Any) -> set[str]:
    if not isinstance(schema, dict):
        return set()
    fields = schema.get("fields")
    if not isinstance(fields, list):
        return set()
    return {
        str(field.get("name") or "")
        for field in fields
        if isinstance(field, dict) and str(field.get("name") or "")
    }


def evaluate_celf_conformance(
    build: dict[str, Any],
    records: list[dict[str, Any]],
) -> dict[str, Any]:
    """Evaluate the cELF profiles supported by the publication contract.

    Human review is deliberately absent from this evaluator. Review provenance is
    reported by publication metadata; cELF conformance is derived from identity,
    source, structural, and integrity requirements instead.

    The result is the reference JSON described in the module docstring: per-rule
    outcomes, the tested scope, contract versions, preserved unknown extension
    terms, and the limitations that keep a file-level pass from becoming an
    unqualified conformance claim.
    """
    normalized_records = [serialize_public_record(record) for record in records]
    schema = build.get("schema") if isinstance(build.get("schema"), dict) else None
    validation = build.get("validation") if isinstance(build.get("validation"), dict) else {}
    known_fields = _KNOWN_RECORD_FIELDS | _schema_field_names(schema)

    # Per-rule outcome ledger: every rule this evaluator checks is named exactly
    # once with the outcome it reached. Failures additionally become the profile
    # blockers below, so the two views cannot drift apart: the blockers are the
    # failed rules' instances, in rule order.
    rules: list[dict[str, Any]] = []
    core_instances: dict[str, list[dict[str, Any]]] = {}
    publication_instances: dict[str, list[dict[str, Any]]] = {}

    def record_core_failure(code: str, **detail: Any) -> None:
        core_instances.setdefault(code, []).append(detail)

    for key in _SOURCE_INTEGRITY_KEYS:
        values = validation.get(key)
        if values:
            record_core_failure(f"source_{key}", detail=values)

    unknown_extensions: list[dict[str, str]] = []
    for record in normalized_records:
        record_id = str(record.get("record_id") or "")
        if not record_id:
            record_core_failure("missing_record_id", record_id=record_id)
        if not isinstance(record.get("text"), str) or not str(record.get("text") or "").strip():
            # Text fidelity is a Core requirement, not only a publication one:
            # a blank-text Record must not earn a clean Core verdict the
            # publication gate would refuse (R13, P06).
            record_core_failure("missing_text", record_id=record_id)
        discarded = record.get("field_assertion_errors")
        if isinstance(discarded, list) and discarded:
            # Normalization dropped malformed assertion input; the Core
            # verdict must not stay clean over hidden invalid input (P40).
            record_core_failure("assertion_input_discarded", record_id=record_id)
        if not str(record.get("source_document_id") or "").strip():
            record_core_failure("missing_source_document_id", record_id=record_id)
        # Unknown extension terms: preserved exactly, never reinterpreted, and
        # never silently treated as verified semantics.
        for field_name in record:
            if field_name not in known_fields:
                unknown_extensions.append({"record_id": record_id, "field": field_name})
        spans = record.get("source_spans")
        if not isinstance(spans, list) or not spans:
            record_core_failure("missing_source_spans", record_id=record_id)
            continue
        source_id = str(record.get("source_document_id") or "")
        for span in spans:
            if not isinstance(span, dict) or str(span.get("source_document_id") or source_id) != source_id:
                record_core_failure("source_span_document_mismatch", record_id=record_id)
                break

    # A lost selector: a current selection whose assertion ID cannot be
    # resolved in the record's own assertion bucket. Normalization repairs
    # such a selection silently (re-selecting another assertion), which
    # would change decision provenance without a visible verdict; the check
    # runs on the RAW records so the repair cannot hide it (R16, T16).
    for source_record in records:
        record_id = str(source_record.get("record_id") or "")
        raw_selection = source_record.get("current_field_assertions")
        if not isinstance(raw_selection, dict):
            continue
        raw_buckets = source_record.get("field_assertions")
        raw_buckets = raw_buckets if isinstance(raw_buckets, dict) else {}
        for field_id, selected_id in raw_selection.items():
            selected = str(selected_id or "")
            if not selected:
                continue
            bucket = raw_buckets.get(str(field_id))
            available = {
                str(item.get("assertion_id") or "")
                for item in (bucket if isinstance(bucket, list) else [])
                if isinstance(item, dict) and str(item.get("assertion_id") or "")
            }
            if selected not in available:
                record_core_failure(
                    "current_selection_unresolvable",
                    record_id=record_id,
                    field_id=str(field_id),
                    selected_assertion_id=selected,
                )

    # Repeatable scholarly values are conformant only when every projected member
    # has its own stable, independently recoverable assertion target.
    for source_record in records:
        record_id = str(source_record.get("record_id") or "")
        member_assertions = {
            (
                assertion.field_name,
                assertion.instance_id,
                assertion.member_name,
            )
            for assertion in current_assertions(source_record)
            if assertion.container_field_id
            and assertion.instance_id
            and assertion.member_field_id
            and assertion.member_name
            and assertion.value_status == "present"
        }
        for field_name, value in source_record.items():
            if not isinstance(value, list) or not value or not all(isinstance(row, dict) for row in value):
                continue
            if not all("instance_id" in row for row in value):
                continue
            instance_ids = [str(row.get("instance_id") or "") for row in value]
            if any(not instance_id for instance_id in instance_ids) or len(instance_ids) != len(set(instance_ids)):
                record_core_failure(
                    "repeatable_instance_identity_invalid",
                    record_id=record_id,
                    field=field_name,
                )
                continue
            for row in value:
                instance_id = str(row["instance_id"])
                for member_name, member_value in row.items():
                    if member_name == "instance_id" or member_value in (None, "", []):
                        continue
                    if (field_name, instance_id, member_name) not in member_assertions:
                        core_instances.setdefault("repeatable_member_assertion_missing", []).append({
                            "record_id": record_id,
                            "field": field_name,
                            "instance_id": instance_id,
                            "member": member_name,
                        })

    for record in normalized_records:
        for error in validate_publication_record(record, schema=schema):
            publication_instances.setdefault("publication_record_invalid", []).append({
                "record_id": record.get("record_id"),
                "detail": error,
            })
    if not normalized_records:
        publication_instances.setdefault("empty_publication", []).append({})

    # Assemble the per-rule ledger and the profile blockers from the same
    # collected instances, in a fixed rule order. A rule fails when it has
    # instances; it passes when it was checked and found clean. Unknown
    # extension semantics are the one rule that can be neither: the terms
    # survive untouched (spec-preferred preservation), but their meaning is
    # outside this evaluator's contract, so the rule is not_tested and the
    # report carries a matching limitation.
    rule_order: list[tuple[str, str]] = [
        *[(f"source_{key}", "core") for key in _SOURCE_INTEGRITY_KEYS],
        ("missing_record_id", "core"),
        ("missing_text", "core"),
        ("assertion_input_discarded", "core"),
        ("current_selection_unresolvable", "core"),
        ("missing_source_document_id", "core"),
        ("missing_source_spans", "core"),
        ("source_span_document_mismatch", "core"),
        ("repeatable_instance_identity_invalid", "core"),
        ("repeatable_member_assertion_missing", "core"),
        ("unknown_extension_semantics", "core"),
        ("publication_record_invalid", "corpus_publication"),
        ("empty_publication", "corpus_publication"),
    ]
    # Rules that inspect individual Records have nothing to inspect when the
    # publication is empty; reporting them "pass" would claim a check that
    # never ran, so they are reported not_tested instead. Build-level source
    # integrity rules are genuinely checked either way.
    per_record_core_rules = frozenset(code for code, profile in rule_order if profile == "core") - {
        f"source_{key}" for key in _SOURCE_INTEGRITY_KEYS
    } - {"unknown_extension_semantics"}
    core: list[dict[str, Any]] = []
    publication: list[dict[str, Any]] = []
    for code, profile in rule_order:
        instances = core_instances.get(code) if profile == "core" else publication_instances.get(code)
        if code == "unknown_extension_semantics":
            rules.append({
                "code": code,
                "profile": profile,
                "outcome": "not_tested" if unknown_extensions else "pass",
                **({"preserved_terms": len(unknown_extensions)} if unknown_extensions else {}),
            })
            continue
        if instances:
            rules.append({"code": code, "profile": profile, "outcome": "fail"})
            blockers = [{"code": code, **detail} for detail in instances]
            if profile == "core":
                core.extend(blockers)
            else:
                publication.extend(blockers)
        elif not normalized_records and code in per_record_core_rules:
            rules.append({"code": code, "profile": profile, "outcome": "not_tested"})
        else:
            rules.append({"code": code, "profile": profile, "outcome": "pass"})

    core_status = _status(core)
    publication_status = _status(publication) if not core else "non_conformant"

    tested_scope = {
        "file_level": True,
        "behavioral_evidence": False,
        "deployment_evidence": False,
    }
    profiles: dict[str, dict[str, Any]] = {}
    not_evaluated_profiles: list[str] = []
    for profile_name in CELF_PROFILES:
        if profile_name in _FILE_LEVEL_PROFILES:
            status = core_status if profile_name == "core" else publication_status
            profiles[profile_name] = {
                "label": CELF_PROFILE_LABELS[profile_name],
                "status": status,
                "tested": True,
                "scope": "file-level",
            }
        else:
            not_evaluated_profiles.append(profile_name)
            profiles[profile_name] = {
                "label": CELF_PROFILE_LABELS[profile_name],
                "status": "not_evaluated",
                "tested": False,
            }

    limitations: list[str] = [
        "Behavioral evidence was not evaluated: this report checks file-level Record "
        "structure, identity and integrity only. Review-workflow and runtime behavior "
        "remain unverified.",
        "Deployment evidence was not evaluated; how a publication behaves in a deployed "
        "archive or research site is outside this report.",
    ]
    for profile_name in not_evaluated_profiles:
        limitations.append(
            f"The {CELF_PROFILE_LABELS[profile_name]} profile was not evaluated by "
            "this conformance report."
        )
    if unknown_extensions:
        limitations.append(
            f"{len(unknown_extensions)} Record field(s) are not declared by any contract "
            "visible to this evaluator; they were preserved uninterpreted and their "
            "semantics were not verified."
        )
    if not _schema_identity(schema):
        limitations.append(
            "No pinned metadata schema was available, so strict schema vocabulary "
            "checks were limited to the contract's declared fields."
        )

    scope_complete = (
        tested_scope["behavioral_evidence"]
        and tested_scope["deployment_evidence"]
        and not not_evaluated_profiles
        and not unknown_extensions
    )
    conformant = core_status == "conformant" and publication_status == "conformant"
    return {
        "spec_version": CELF_SPECIFICATION_VERSION,
        "report_schema": CONFORMANCE_REPORT_SCHEMA,
        "contract_versions": {
            "celf_specification": CELF_SPECIFICATION_VERSION,
            "publication_format": PUBLICATION_SCHEMA_VERSION,
            "metadata_schema": _schema_identity(schema),
        },
        "profiles": profiles,
        "tested_scope": tested_scope,
        "rules": rules,
        "extensions": {
            "preserved": unknown_extensions,
            "interpreted": False,
        },
        "limitations": limitations,
        "core": {"status": core_status, "blockers": core},
        "publication": {
            "status": publication_status,
            "blockers": publication,
        },
        "conformant": conformant,
        # The only field that may support an unqualified conformance label. It
        # stays false while any scope, profile or extension semantics are
        # unevaluated (R16: no incomplete scope receives a full label).
        "full_conformance": bool(conformant and scope_complete),
    }


def conformance_failure_summary(report: Any) -> str:
    """A scope-aware, readable summary of a failed conformance report.

    Used by surfaces that must explain a refusal (the headless CLI gate) without
    dumping the whole report and without implying the failure was anything other
    than what the tested scope found. Returns an empty string when no report was
    recorded, so the caller can say so explicitly.
    """
    if not isinstance(report, dict):
        return ""
    codes: list[str] = []
    for profile in ("core", "publication"):
        section = report.get(profile)
        if not isinstance(section, dict):
            continue
        for blocker in section.get("blockers") or []:
            if isinstance(blocker, dict):
                code = str(blocker.get("code") or "unspecified")
                record_id = str(blocker.get("record_id") or "")
                codes.append(f"{code} ({record_id})" if record_id else code)
    if not codes:
        return ""
    preview = "; ".join(codes[:8])
    remainder = len(codes) - min(8, len(codes))
    if remainder:
        preview += f" (+{remainder} more)"
    tested_scope = report.get("tested_scope")
    scope_note = ""
    if isinstance(tested_scope, dict) and tested_scope.get("file_level"):
        scope_note = (
            " Findings are file-level: behavioral and deployment evidence were not "
            "evaluated."
        )
    return f"{preview}.{scope_note}"