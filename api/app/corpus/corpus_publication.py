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

"""Pure public JSONL schema validation, internal-field filtering, and publication readiness."""

from __future__ import annotations

import copy
import hashlib
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from ..field_assertions import (
    FieldAssertion,
    accept_unreviewed_suggestions,
    current_assertion_by_name,
    field_identity,
    migrate_record_assertions,
    project_record_assertions,
    store_assertion,
)
from ..record_revision import declared_record_revision_or_none
from .corpus_metadata import DISCOURSE_ROLES, REGION_TYPES


def warning_key(text: str) -> str:
    """A stable identity for a build warning, so an acknowledgement stays attached to the warning it names."""
    return hashlib.blake2b(str(text).encode("utf-8"), digest_size=8).hexdigest()


_RECORD_SCOPED = re.compile(r"^\s*([\w.\-]+):\s")


def provenance_warnings(
    build: dict[str, Any], record_ids: set[str]
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """The build's warnings as provenance: (build-wide warnings, warnings per record ID), with acknowledgements.

    A warning is part of how a corpus was made, so it travels with the corpus. One that names a record
    ("cosmopolitanism-00006: LLM text touch-up failed") belongs to that record; the rest belong to the build.
    """
    acknowledgements = build.get("warning_acknowledgements") or {}
    build_wide: list[dict[str, Any]] = []
    per_record: dict[str, list[dict[str, Any]]] = {}
    for text in [str(item) for item in build.get("warnings") or [] if str(item).strip()]:
        key = warning_key(text)
        entry: dict[str, Any] = {"warning_id": key, "text": text}
        acknowledged = acknowledgements.get(key)
        if isinstance(acknowledged, dict):
            entry["acknowledged_by"] = acknowledged.get("acknowledged_by")
            entry["acknowledged_at"] = acknowledged.get("acknowledged_at")
        match = _RECORD_SCOPED.match(text)
        if match and match.group(1) in record_ids:
            per_record.setdefault(match.group(1), []).append(entry)
        else:
            build_wide.append(entry)
    return build_wide, per_record


# Record-level metadata types, mirroring the declared shapes of
# `corpus_models.RecordMetadataModel`. The publication gate enforces them
# explicitly so a wrong-typed value is rejected, never coerced: pydantic's lax
# mode would silently turn the string "true" into a Boolean, and the locked
# core policy forbids coercing truthy strings (see the quarantine contract).
_RECORD_STRING_FIELDS = (
    "language", "region_author", "speaker", "position_holder", "target",
    "stance", "claim_scope", "proposition_status",
    "quoted_speaker", "quoted_author", "quoted_work", "quoted_position_holder",
    "quoted_addressee", "quoted_referent",
)
_RECORD_LIST_FIELDS = (
    "semantic_function", "quotation_chain", "topics", "concepts",
    "persons", "works_referenced",
)

# Span members that together locate a passage inside its source document. A
# span naming only its document carries no locator and cannot be published
# (R13, P03).
_SPAN_LOCATOR_KEYS = (
    "source_unit_id", "block_id", "page", "pdf_page",
    "physical_page_start", "physical_page_end", "printed_page",
    "char_start", "char_end", "printed_page_label",
)


def _strict_choice_vocabulary(schema: Any) -> dict[str, set[str]]:
    """Field name -> allowed values for every strict choice field a pinned schema declares.

    A strict choice is the schema's statement that its values are the only
    permitted ones; publication enforces that statement instead of treating
    the vocabulary as advisory (R13, P32). Non-strict choices stay advisory:
    a person may still enter another value.
    """
    vocabulary: dict[str, set[str]] = {}
    fields = schema.get("fields") if isinstance(schema, dict) else None
    if not isinstance(fields, list):
        return vocabulary
    for field in fields:
        if not isinstance(field, dict) or field.get("type") != "choice" or not field.get("strict"):
            continue
        name = str(field.get("name") or "")
        values = field.get("values")
        if not name or not isinstance(values, list):
            continue
        allowed: set[str] = set()
        for item in values:
            candidate = item.get("value") if isinstance(item, dict) else item
            if candidate is not None and str(candidate).strip():
                allowed.add(str(candidate))
        if allowed:
            vocabulary[name] = allowed
    return vocabulary


def validate_publication_record(record: dict[str, Any], schema: Any = None) -> list[str]:
    errors: list[str] = []
    record_id = str(record.get("record_id") or "").strip()

    def add(message: str) -> None:
        prefix = f"Record {record_id}: " if record_id else ""
        errors.append(f"{prefix}{message}")

    if not str(record.get("record_id") or "").strip():
        add("record_id is required")
    if (
        not isinstance(record.get("text"), str)
        or not str(record.get("text") or "").strip()
    ):
        add("text is required")
    if not str(record.get("source_document_id") or "").strip():
        add("source_document_id is required")
    spans = record.get("source_spans")
    if not isinstance(spans, list) or not spans:
        add("source_spans is required")
    else:
        source_document_id = str(record.get("source_document_id") or "")
        for index, span in enumerate(spans):
            if not isinstance(span, dict):
                add(f"source_spans[{index}] must be an object")
                continue
            span_source_id = str(span.get("source_document_id") or source_document_id)
            if span_source_id != source_document_id:
                add(f"source_spans[{index}] must resolve to source_document_id")
            if not any(span.get(key) not in (None, "") for key in _SPAN_LOCATOR_KEYS):
                add(f"source_spans[{index}] lacks a usable locator (unit, block, page or character span)")
    region = record.get("region_type")
    role = record.get("discourse_role")
    primary = record.get("primary_text")
    if region not in (None, "") and str(region) not in REGION_TYPES:
        add(f"region_type is not a supported enum value: {region}")
    if role not in (None, "") and str(role) not in DISCOURSE_ROLES:
        add(f"discourse_role is not a supported enum value: {role}")
    if primary is not None and not isinstance(primary, bool):
        add("primary_text must be boolean when present")
    for field in _RECORD_STRING_FIELDS:
        value = record.get(field)
        if value is not None and not isinstance(value, str):
            add(f"{field} must be a string when present")
    for field in _RECORD_LIST_FIELDS:
        value = record.get(field)
        if value is not None and (
            not isinstance(value, list) or not all(isinstance(item, str) for item in value)
        ):
            add(f"{field} must be a list of strings when present")
    direct_quote = record.get("is_direct_quote")
    if direct_quote is not None and not isinstance(direct_quote, bool):
        add("is_direct_quote must be boolean when present")
    for name, allowed in _strict_choice_vocabulary(schema).items():
        value = record.get(name)
        if value is None or value == "":
            continue
        if str(value) not in allowed:
            add(f"{name} is outside the strict vocabulary of the pinned schema")
    discarded = record.get("field_assertion_errors")
    if isinstance(discarded, list) and discarded:
        # Normalization dropped malformed assertion input (including a
        # selected assertion that could not be carried). Publishing that
        # Record silently would conceal the invalid input, so the gate
        # refuses it instead (R13, P40).
        add(
            f"field assertion normalization discarded {len(discarded)} malformed "
            "input(s); the Record cannot receive a clean verdict"
        )
    return errors


# Internal Record keys that must never reach a public projection (R14). The
# list covers build/provenance plumbing, review aids, rebuildable projections
# and workflow state; declared scholarly provenance (record_revision,
# publication_review_status, assertion history) stays public by contract.
_INTERNAL_PUBLICATION_FIELDS = frozenset({
    "accepted",
    "rejected",
    "review_disposition",
    "build_id",
    "publication_id",
    "app_version",
    "schema_version",
    "profile_id",
    "profile_version",
    "provider_profile_id",
    "provider",
    "model",
    "document_prompt_version",
    "segmentation_prompt_version",
    "metadata_prompt_version",
    "record_sizing_policy",
    "topology_quality",
    "source_asset_id",
    "source_unit_ids",
    "source_block_ids",
    "source_extracted_text",
    "pdf_pages",
    "topology_index",
    "topology_count",
    "queue_state_version",
    "boundary_review",
    "boundary_suspicion",
    "metadata_field_status",
    "metadata_evidence",
    "metadata_guidance_matches",
    "metadata_decisions",
    "metadata_stage_status",
    "metadata_execution_ledger",
    "metadata_incomplete_fields",
    "metadata_review_fields",
    "metadata_attention_reasons",
    "metadata_needs_attention",
    "metadata_complete",
    "metadata_enrichment_state",
    "metadata_enrichment_history",
    "metadata_disputes",
    # Review aid: references to other records' reviewed precedents, not scholarly metadata.
    "metadata_precedents_cache",
    # Same boundary: memory-prefill similarity hints derived from other
    # records' exemplars are a review aid, never published metadata.
    "memory_hints",
    # Rebuildable linguistic projections stay outside canonical publication JSONL.
    "nlp_candidates",
    "document_intelligence",
    # record_revision is deliberately NOT excluded: evidence pins and
    # publication rows must carry the revision they were bound to (R02).
    "review_state",
    "can_accept",
    "text_review_status",
    "text_revision_history",
    "source_quality_issues",
    "resolved_source_quality_issues",
    "text_noise",
    "inline_citation",
    "full_citation",
    "text_length",
    "corpus_build_details",
    # Operational cache telemetry (§4.9, PUB-ID-004): the bounded
    # stage-cache summary belongs to build.json alone. The block is
    # build-level today; this entry keeps a record-level copy from ever
    # reaching a publication payload.
    "stage_cache",
    # R14: draft and operational payloads. A pending touch-up proposal can
    # carry draft replacements, source text and provider details; review
    # events and second opinions carry reviewer identities; enrichment
    # flags and review state are workflow telemetry. None is declared
    # scholarly provenance, so none may ride along with a public Record.
    "text_touchup_proposal",
    # The same boundary covers automatic cleanup: its report is a review aid
    # whose removed lines and change log carry source-text fragments, and its
    # status is build workflow state. Reviewers compare originals against
    # cleaned text inside the review workspace, not through a publication.
    "text_cleanup_status",
    "text_cleanup_report",
    "metadata_enrichment_finished",
    "review_events",
    "second_opinion",
    "review_reason",
    "needs_review",
    "reviewed_by",
    "accepted_by",
    "autonomous_decision",
})

# Assertion containers are declared provenance with a schema-controlled key
# set, so the deep scrub carries them through untouched (R14 positive
# control: selected authority and evidence must survive exactly).
_ASSERTION_CONTAINERS = frozenset({"field_assertions", "current_field_assertions"})


# Internal telemetry namespace (server-internal storage bookkeeping, e.g. the
# source-sync fingerprint an upsert job stamps on a stored row). It is stripped
# at any nesting depth even though it is not in the named exclusion set: the
# namespace belongs to storage machinery, never to scholarly content. The
# browser comparison applies the same rule (web/src/domain/recordValues.ts).
_INTERNAL_TELEMETRY_PREFIX = "__derridai_"


def _strip_internal_fields(value: Any, internal_fields: frozenset[str]) -> Any:
    """Remove internal workflow keys at any nesting depth (R14).

    A canary hidden in a nested list or a repeatable row must not escape
    merely because the exclusion list was only applied to the top level.
    """
    if isinstance(value, dict):
        return {
            key: _strip_internal_fields(item, internal_fields)
            for key, item in value.items()
            if key not in internal_fields
            and not (isinstance(key, str) and key.startswith(_INTERNAL_TELEMETRY_PREFIX))
        }
    if isinstance(value, list):
        return [_strip_internal_fields(item, internal_fields) for item in value]
    return value


def serialize_public_record(record: dict[str, Any]) -> dict[str, Any]:
    # Deep-copy first: normalization below mutates nested assertion state in
    # place, and a shallow copy would let serialization rewrite the caller's
    # in-memory Record through shared nested state (cELF remediation R11:
    # the caller's input must be unchanged by the projection).
    public_record = copy.deepcopy(record)
    migrate_record_assertions(public_record)
    if not public_record.get("source_document_id") and public_record.get("source_asset_id"):
        public_record["source_document_id"] = public_record["source_asset_id"]
    source_document_id = public_record.get("source_document_id")
    if source_document_id and isinstance(public_record.get("source_spans"), list):
        preserved_spans: list[Any] = []
        for span in public_record["source_spans"]:
            if not isinstance(span, dict):
                # A malformed member stays visible so the publication gate
                # rejects the Record instead of the serializer quietly
                # dropping it and publishing a lossy prefix (R13, P04).
                preserved_spans.append(span)
                continue
            preserved_spans.append(
                {
                    **span,
                    "source_document_id": span.get("source_document_id") or source_document_id,
                    "source_unit_id": span.get("source_unit_id") or span.get("block_id"),
                }
            )
        public_record["source_spans"] = preserved_spans
    public_record = {
        key: value
        for key, value in public_record.items()
        if key not in _INTERNAL_PUBLICATION_FIELDS and not key.startswith("_")
    }
    return {
        key: value if key in _ASSERTION_CONTAINERS else _strip_internal_fields(value, _INTERNAL_PUBLICATION_FIELDS)
        for key, value in public_record.items()
    }


def build_text_touchup_prompt(current_text: str, instructions: str) -> str:
    return f"""You are performing a conservative scholarly text touch-up on OCR/PDF extracted text.

RULES:
- Preserve wording, meaning, quotations, terminology, paragraph order, and authorial style.
- Do NOT paraphrase, summarize, modernize, translate, or add content.
- Correct only obvious OCR artifacts, broken words, spacing, punctuation, accidental line wrapping, duplicated running headers/footers/page numbers, and clear textual errata caused by extraction.
- Preserve poetry, verse, block quotations, lists, footnotes, and deliberate typographic/orthographic oddities unless the artifact is unambiguous.
- When uncertain, leave the source text unchanged and mention the uncertainty in warnings.
- Return the COMPLETE touched-up text.
- In the JSON text field, return ONLY the corrected passage text. Do not add Markdown fences, triple-hyphen separators, SOURCE_TEXT labels, quotation wrappers, or commentary around the passage.

Optional reviewer instruction: {instructions or 'None'}

SOURCE_TEXT:
<SOURCE_TEXT>
{current_text}
</SOURCE_TEXT>
"""


# Segmentation must conserve text even when review is skipped; page mapping and metadata
# validation issues are review-resolvable and are carried as unreviewed instead.
TEXT_CONSERVATION_ERROR_KEYS = (
    "missing_block_ids",
    "missing_source_unit_ids",
    "duplicate_block_ids",
    "unknown_source_unit_ids",
    "source_reference_errors",
    "source_conservation_errors",
    "text_fidelity_errors",
    "source_order_errors",
)
UNREVIEWED_PUBLISHABLE_STATUSES = frozenset({"ready", "awaiting_review"})
# Public per-record marker for publications that bypassed human review.
REVIEWER_ACCEPTED = "reviewer_accepted"
UNREVIEWED = "unreviewed_suggestion"


def _normalize_legacy_reviewed_primary_text(record: dict[str, Any]) -> bool:
    """Repair only unambiguous, already-reviewed boolean literals in a snapshot.

    Older review endpoints validated "false"/"true" as booleans but persisted
    the original strings. Their human decisions were about the boolean meaning;
    a lossless type repair retains that authority and both assertion versions.
    This never mutates the source build, guesses ambiguous values, or upgrades
    an unreviewed candidate (which must still be quarantined).
    """
    raw = record.get("primary_text")
    if not isinstance(raw, str) or raw.strip().lower() not in {"true", "false"}:
        return False
    assertion = current_assertion_by_name(record, "primary_text")
    if (
        assertion is None
        or assertion.authority_status not in {"human_confirmed", "human_override"}
        or assertion.value != raw
    ):
        return False

    normalized = raw.strip().lower() == "true"
    store_assertion(record, assertion.model_copy(update={
        "assertion_id": f"assertion-{uuid.uuid4().hex}",
        "value": normalized,
        "legacy_metadata": {
            **copy.deepcopy(assertion.legacy_metadata or {}),
            "publication_type_normalization": {
                "reason_code": "legacy_reviewed_boolean_string",
                "original_value": raw,
                "normalized_value": normalized,
                "prior_assertion_id": assertion.assertion_id,
            },
        },
        "supersedes_assertion_id": assertion.assertion_id,
        "created_at": datetime.now(UTC).isoformat(),
    }))
    project_record_assertions(record)
    return True


def _quarantine_invalid_autonomous_core_values(record: dict[str, Any]) -> int:
    """Keep malformed core candidates as invalid assertions, never public scalar values.

    An as-is publication may bypass human review, not the public JSONL schema.
    The source candidate remains in assertion history; only this publication
    snapshot receives an invalid/unresolved current assertion with no value.
    Do not coerce truthy strings (especially `"false"`) into booleans.
    Human-confirmed values are not overridden by an autonomous policy.
    """
    invalid_count = 0
    for field in ("region_type", "primary_text", "discourse_role"):
        value = record.get(field)
        invalid = (
            value is not None and not isinstance(value, bool)
            if field == "primary_text"
            else value not in (None, "")
            and str(value) not in (REGION_TYPES if field == "region_type" else DISCOURSE_ROLES)
        )
        if not invalid:
            continue
        existing = current_assertion_by_name(record, field)
        if existing is not None and existing.authority_status in {"human_confirmed", "human_override"}:
            # A human-owned invalid value requires correction, not silent masking.
            continue
        reason = f"Invalid {field} candidate excluded from the autonomous publication projection."
        provenance = {
            "reason_code": "invalid_publication_core_value",
            "candidate_value": copy.deepcopy(value),
            "prior_assertion_id": existing.assertion_id if existing else None,
        }
        if existing is None:
            invalid_assertion = FieldAssertion(
                record_id=str(record.get("record_id") or ""),
                # The FieldAssertion contract carries an absent revision as
                # None (T02 pins it). mypy 2.3.1's synthesized pydantic init
                # drops the None from optional-field parameters under this
                # module's strict-optional setting, so a legitimately optional
                # value is rejected here; remove this ignore if the synthesis
                # is ever fixed (warn-unused-ignores will flag it).
                record_revision=declared_record_revision_or_none(record, operation="the publication projection"),  # type: ignore[arg-type]
                field_id=field_identity(field),
                field_name=field,
                value=None,
                derivation_method="imported",
                evaluation_status="evaluation_failed",
                value_status="invalid",
                method="publication_core_value_validation",
                reason=reason,
                legacy_metadata={"publication_validation": provenance},
            )
        else:
            invalid_assertion = existing.model_copy(update={
                "assertion_id": f"assertion-{uuid.uuid4().hex}",
                "value": None,
                "evaluation_status": "evaluation_failed",
                "value_status": "invalid",
                "legacy_status": None,
                "reason": reason,
                "legacy_metadata": {
                    **copy.deepcopy(existing.legacy_metadata),
                    "publication_validation": provenance,
                },
                "supersedes_assertion_id": existing.assertion_id,
                "created_at": datetime.now(UTC).isoformat(),
            })
        store_assertion(record, invalid_assertion)
        invalid_count += 1
    if invalid_count:
        project_record_assertions(record)
    return invalid_count


def mark_unreviewed_publication(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int, int]:
    """Accept every outstanding suggestion in a publication snapshot, without changing stored review state.

    Reviewer decisions made before the bypass are preserved: rejected records are already
    excluded, and human-confirmed or overridden fields are never replaced. Every other
    suggested value is accepted as-is (see `accept_unreviewed_suggestions`), and each record
    is labelled `reviewer_accepted` or `unreviewed_suggestion`.
    Returns the snapshot, the number of unreviewed records, and the number of accepted fields.
    """
    marked: list[dict[str, Any]] = []
    unreviewed = 0
    accepted_fields = 0
    for record in records:
        snapshot = copy.deepcopy(record)
        fields = accept_unreviewed_suggestions(snapshot)
        # Fix representations from the old review-write bug without overriding
        # the reviewer's semantic decision or rewriting the authoritative build.
        _normalize_legacy_reviewed_primary_text(snapshot)
        invalid_fields = _quarantine_invalid_autonomous_core_values(snapshot)
        accepted_fields += fields
        reviewed = bool(record.get("accepted")) and not record.get("needs_review") and not fields and not invalid_fields
        unreviewed += 0 if reviewed else 1
        snapshot["needs_review"] = False
        snapshot["publication_review_status"] = REVIEWER_ACCEPTED if reviewed else UNREVIEWED
        marked.append(snapshot)
    return marked, unreviewed, accepted_fields


def publishable_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        record
        for record in records
        if str(record.get("review_disposition") or ("accepted" if record.get("accepted") else "pending")) != "rejected"
        and not record.get("rejected")
    ]


def _source_validation_blocker_message(validation: dict[str, Any]) -> str:
    """Explain the remaining source-integrity gate without hiding it behind a 409."""
    base = "Publication is blocked until source coverage and text-fidelity validation pass."
    raw_issues = validation.get("validation_issues")
    issues: list[dict[str, Any]] = (
        [
            item
            for item in raw_issues
            if isinstance(item, dict)
            and str(item.get("code") or "").startswith("source_")
        ]
        if isinstance(raw_issues, list)
        else []
    )
    if issues:
        details: list[str] = []
        for index, item in enumerate(issues):
            if index >= 4:
                break
            code = str(item.get("code") or "source_validation")
            location = " / ".join(
                value
                for value in (
                    str(item.get("record_id") or ""),
                    str(item.get("field") or ""),
                )
                if value
            )
            reason = str(item.get("reason") or "").strip()
            label = f"{code} ({location})" if location else code
            details.append(f"{label}: {reason}" if reason else label)
        remainder = len(issues) - len(details)
        suffix = f" (+{remainder} more)" if remainder > 0 else ""
        return (
            f"{base} Remaining source-integrity findings: "
            + "; ".join(details)
            + suffix
            + ". You can also download the unfinished corpus archive for inspection."
        )

    counts = [
        (key, len(validation.get(key) or []))
        for key in TEXT_CONSERVATION_ERROR_KEYS
        if validation.get(key)
    ]
    if counts:
        summary = ", ".join(f"{key}={count}" for key, count in counts)
        return (
            f"{base} Remaining findings: {summary}. "
            "You can also download the unfinished corpus archive for inspection."
        )
    return base


def publication_blocker(
    build: dict[str, Any],
    publishable: list[dict[str, Any]],
    validation: dict[str, Any],
    *,
    require_acceptance: bool,
    accept_unreviewed: bool = False,
) -> str | None:
    """The first reason `publish()` would refuse, or None if the build is publishable.

    `build` MUST already reflect a fresh `_refresh_workflow_fields()` call (readiness/
    metadata totals are read from it), but `validation` is passed separately because the
    caller captures it *before* that refresh -- preserved exactly from the original
    inline `publish()` method, not changed here.

    `accept_unreviewed` skips only the human-review gates (document metadata, metadata
    completion, pending review, acceptance). Text-conservation validation and an empty
    publication still block: an unreviewed corpus may be unverified, never lossy.
    """
    if accept_unreviewed:
        if str(build.get("status") or "") not in UNREVIEWED_PUBLISHABLE_STATUSES:
            return "Publication is unavailable until the build has finished processing."
        if not validation or any(validation.get(key) for key in TEXT_CONSERVATION_ERROR_KEYS):
            return _source_validation_blocker_message(validation or {})
        if not publishable:
            return "Publication is unavailable because every record is rejected. Restore at least one record or discard this build."
        return None
    publication_readiness = build.get("publication_readiness")
    readiness: dict[str, Any] = publication_readiness if isinstance(publication_readiness, dict) else {}
    readiness_blockers_raw = readiness.get("blockers")
    readiness_blockers: list[Any] = readiness_blockers_raw if isinstance(readiness_blockers_raw, list) else []
    missing_document = [item for item in readiness_blockers if isinstance(item, dict) and item.get("code") == "required_document_metadata"]
    if missing_document:
        fields = ", ".join(str(value) for value in (missing_document[0].get("fields") or []))
        return f"Publication is blocked: required document metadata is missing ({fields})."
    metadata_total = int(build.get("metadata_total") or 0)
    metadata_completed = int(build.get("metadata_completed") or 0)
    if metadata_total and metadata_completed < metadata_total:
        summary = build.get("metadata_issue_summary") or {}
        by_field = summary.get("by_field") if isinstance(summary, dict) else {}
        detail = ", ".join(f"{field}: {count}" for field, count in sorted((by_field or {}).items()))
        suffix = f" Unresolved fields — {detail}." if detail else ""
        return f"Publication is blocked: metadata is complete for {metadata_completed} of {metadata_total} record(s).{suffix} Resolve the metadata issue queue before publishing."
    if not validation.get("source_valid", validation.get("valid", False)):
        return _source_validation_blocker_message(validation)
    if not validation.get("metadata_valid", validation.get("valid", False)):
        return "Publication is blocked until metadata validation passes. Inspect the validation issues before publishing."
    if not publishable:
        return "Publication is unavailable because every record is rejected. Restore at least one record or discard this build."
    unresolved = [record for record in publishable if record.get("needs_review")]
    if unresolved:
        return f"Publication is blocked: {len(unresolved)} publishable record(s) still need review."
    if require_acceptance:
        unaccepted = [record for record in publishable if not record.get("accepted")]
        if unaccepted:
            return f"Publication is blocked: {len(unaccepted)} publishable record(s) have not been accepted."
    return None
