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

"""Canonical field assertions and the legacy record compatibility boundary.

Field names are presentation/storage labels.  A FieldAssertion is the durable
account of how a value entered the research model, what evaluation occurred,
what authority it has, and whether the value is present, absent, invalid, or
unresolved.  The top-level record value and metadata_field_status are derived
projections retained for old clients and human-readable JSONL.
"""

from __future__ import annotations

import copy
import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator

from .metadata.metadata_values import is_placeholder
from .record_revision import declared_record_revision_or_none

logger = logging.getLogger(__name__)

# The specification lets a profile add namespaced derivation methods. ``derridai:memory`` is a value
# suggested by reviewed precedents matched on the source span, ``derridai:nlp`` a statistical tagger's
# judgement, ``derridai:computed`` an exact pattern or arithmetic. None of them is authoritative.
DerivationMethod = Literal[
    "deterministic", "model", "human", "inherited", "imported", "other",
    "derridai:memory", "derridai:nlp", "derridai:computed",
]
EvaluationStatus = Literal["not_evaluated", "value_supported", "no_supported_value", "evaluation_failed"]
AuthorityStatus = Literal["unreviewed", "human_confirmed", "human_override", "disputed"]
ValueStatus = Literal["present", "confirmed_absent", "invalid", "unresolved"]

_STATUS_TO_CANONICAL: dict[str, tuple[DerivationMethod, EvaluationStatus, AuthorityStatus, ValueStatus]] = {
    "model_inferred": ("model", "value_supported", "unreviewed", "present"),
    "llm_inferred": ("model", "value_supported", "unreviewed", "present"),
    "human_confirmed": ("model", "value_supported", "human_confirmed", "present"),
    "human_override": ("human", "value_supported", "human_override", "present"),
    "deterministic": ("deterministic", "value_supported", "unreviewed", "present"),
    "inherited": ("inherited", "not_evaluated", "unreviewed", "present"),
    "confirmed_absent": ("imported", "no_supported_value", "human_confirmed", "confirmed_absent"),
    "human_confirmed_absent": ("human", "no_supported_value", "human_confirmed", "confirmed_absent"),
    "unresolved": ("model", "no_supported_value", "unreviewed", "unresolved"),
    "invalid": ("model", "evaluation_failed", "unreviewed", "invalid"),
}

_NON_ASSERTION_FIELDS = {
    "record_id", "record_revision", "source_document_id", "source_asset_id",
    # Build warnings published with the record they concern: provenance, not a metadata field.
    "provenance_warnings",
    # Whether a reviewer accepted the record or it was published unreviewed: review provenance.
    "publication_review_status",
    "source_spans", "source_units", "source_unit_ids", "source_block_ids",
    "source_extracted_text", "text", "text_length", "page_start", "page_end",
    "pdf_file", "pdf_page", "pdf_pages", "inline_citation", "full_citation",
    "accepted", "rejected", "review_disposition", "review_state", "needs_review",
    "review_reason", "metadata_complete", "metadata_incomplete_fields",
    "metadata_review_fields", "metadata_attention_reasons", "metadata_needs_attention",
    "metadata_stage_status", "metadata_execution_ledger", "metadata_decisions",
    "metadata_enrichment_state", "metadata_enrichment_history", "metadata_disputes",
    "human_touched_fields", "human_touched_at", "activity", "updates",
    "review_events", "source_quality_issues", "resolved_source_quality_issues",
    "text_noise", "can_accept", "build_id", "publication_id", "app_version",
    "schema_version", "profile_id", "profile_version", "provider_profile_id",
    "provider", "model", "document_prompt_version", "segmentation_prompt_version",
    "metadata_prompt_version", "record_sizing_policy", "topology_quality",
    "topology_index", "topology_count", "queue_state_version", "boundary_review", "boundary_suspicion",
    "corpus_build_details", "schema", "schema_id", "schema_hash", "schema_name",
    "human_touched_revision", "accepted_by", "reviewed_by", "autonomous_decision",
    "editorial_memory_used", "metadata_precedents_cache", "metadata_adjudication_prefills", "llm_rejections",
    "metadata_enrichment_finished", "metadata_requeue_requested",
    "metadata_requeue_reason", "metadata_reviewed_at", "review_issue_codes",
    "metadata_stage_results", "field_assessments", "field_evidence",
    "recheck_scheduled", "recheck_results", "second_opinion", "blind_reveals",
    "semantic_classification_confidence", "attribution_confidence", "extraction_quality",
    "acceptance_blocking_fields", "slice_lineage", "boundary_quality_issues",
    "text_cleanup_status", "text_cleanup_report", "text_touchup_proposal",
    "nlp_candidates", "document_intelligence",
    "field_assertion_errors",
}


# Bookkeeping keys that live on a Record but are not scholarly metadata. Anything matching is never
# turned into a legacy assertion, however new: without this every operational key added to a Record
# (segmentation evidence, NLP hints, lineage...) would surface as a "metadata assertion" in review.
_OPERATIONAL_PREFIXES = (
    "boundary_", "metadata_", "review_", "text_", "source_", "topology_", "nlp_", "slice_",
    "human_", "llm_", "segmentation_", "unit_", "recheck", "second_opinion", "blind_",
    "printed_page", "extraction_", "acceptance_", "field_assertion", "current_field", "record_sizing",
    "editorial_", "autonomous_", "pdf_", "inline_", "full_", "memory_",
)
_OPERATIONAL_KEYS = {"lineage", "media_kind", "parent_block_id"}


def _operational_key(key: str) -> bool:
    return key in _OPERATIONAL_KEYS or key.startswith(_OPERATIONAL_PREFIXES)


# The reserved-name registry (cELF remediation R06): every Record key DerridAI's own
# machinery owns — record identity, source binding and locators, contract/run
# provenance, revision and audit state, and assertion bookkeeping. A custom metadata
# field must never claim one of these names: its projected value would silently
# replace machine state. Audit finding R06 (probes P13-P15) showed a field named
# ``source_document_id`` re-origin'ing a Record while its spans still named the
# original document, and a field named ``field_assertions`` overwriting the
# assertion store itself.
#
# The set is this codebase's own "not scholarly metadata" classification
# (_NON_ASSERTION_FIELDS) plus the assertion bookkeeping keys, so one registry can
# govern schema creation, rename, configuration import and projection alike. It is
# imported by the schema layer (metadata_schema.RESERVED_NAMES) and enforced here at
# the assertion-creation and projection seams.
RESERVED_RECORD_KEYS = frozenset(
    _NON_ASSERTION_FIELDS
    | {
        "field_assertions",
        "current_field_assertions",
        "field_assertion_errors",
        "metadata_field_status",
        "metadata_evidence",
    }
)


def is_reserved_field_name(name: Any) -> bool:
    """True when ``name`` is a Record key DerridAI reserves for its own machinery."""
    return str(name or "") in RESERVED_RECORD_KEYS


def _reject_reserved_field_name(name: Any, *, kind: str) -> None:
    """Refuse a reserved Record key before any mutation; the message names the key only."""
    if is_reserved_field_name(name):
        raise ValueError(
            f"'{name}' is a Record key DerridAI reserves for its own identity, source, "
            f"provenance, revision, audit or assertion state; it cannot be {kind}."
        )


def _now() -> str:
    return datetime.now(UTC).isoformat()


def field_identity(field_name: str, schema: Any | None = None) -> str:
    """Resolve a stable field identity without requiring a mutable schema."""
    name = str(field_name or "").strip()
    if schema is not None:
        try:
            compatibility_id = schema.semantic_compatibility_id(name)
            if compatibility_id:
                return str(compatibility_id)
        except AttributeError:
            pass
        try:
            return str(schema.field_id(name))
        except (AttributeError, KeyError):
            pass
    if name in {"region_type", "primary_text", "discourse_role"}:
        return f"derridai.{name}"
    return f"legacy.{uuid.uuid5(uuid.NAMESPACE_URL, 'derridai:field:' + name)}"


# The actor recorded on a scholarly assertion is a ROLE TYPE, never a person
# (owner ruling D08). Assertion containers are declared provenance that
# publications carry through, so an identity here would leak a reviewer's
# name into public JSONL. Identities belong in internal stores (audit ledgers,
# review history) where they are not published.
HUMAN_ACTOR_TYPE = "human"


class FieldAssertion(BaseModel):
    """One value assertion with independent derivation, evaluation and authority."""

    model_config = ConfigDict(extra="forbid")

    assertion_id: str = Field(default_factory=lambda: f"assertion-{uuid.uuid4().hex}")
    record_id: str
    record_revision: int | None = Field(default=None, ge=1)
    field_id: str
    field_name: str | None = None
    container_field_id: str | None = None
    instance_id: str | None = None
    member_field_id: str | None = None
    member_name: str | None = None
    value: Any = None
    derivation_method: DerivationMethod
    evaluation_status: EvaluationStatus
    authority_status: AuthorityStatus = "unreviewed"
    value_status: ValueStatus = "present"
    method: str | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    calibration: dict[str, Any] | None = None
    reason: str = ""
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    actor: str | None = None
    model: str | None = None
    run_id: str | None = None
    schema_id: str | None = None
    schema_version: str | None = None
    legacy_metadata: dict[str, Any] = Field(default_factory=dict)
    legacy_status: str | None = None
    supersedes_assertion_id: str | None = None
    created_at: str = Field(default_factory=_now)

    @model_validator(mode="after")
    def _valid_state(self) -> FieldAssertion:
        member_identity = (
            self.container_field_id,
            self.instance_id,
            self.member_field_id,
            self.member_name,
        )
        if any(member_identity) and not all(member_identity):
            raise ValueError("Repeatable member assertions require complete container, instance and member identity.")
        if self.evaluation_status == "not_evaluated" and self.confidence is not None:
            raise ValueError("not_evaluated assertions must not carry confidence")
        if self.value_status == "confirmed_absent" and self.value not in (None, "", []):
            raise ValueError("confirmed_absent assertions cannot carry a value")
        if self.evaluation_status == "evaluation_failed" and self.value_status == "confirmed_absent":
            raise ValueError("evaluation_failed cannot establish confirmed absence")
        if self.value_status == "present" and self.value in (None, "", []):
            raise ValueError("present assertions require a value")
        return self

    @model_serializer(mode="wrap")
    def _serialize(self, handler: Any) -> dict[str, Any]:
        data = handler(self)
        # Omission means the field was not evaluated; evaluated-but-unknown is
        # intentionally serialized as JSON null.
        if self.evaluation_status == "not_evaluated":
            data.pop("confidence", None)
        return data


def assertion_from_dict(value: Any) -> FieldAssertion:
    if isinstance(value, FieldAssertion):
        return value
    if not isinstance(value, dict):
        raise ValueError("A field assertion must be an object.")
    return FieldAssertion.model_validate(value)


def _assertions(record: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    value = record.get("field_assertions")
    if not isinstance(value, dict):
        if value is not None:
            # A present but wrong-typed value is corrupt, not merely absent.
            # Normalization stays (callers read dicts), but the wipe is an
            # integrity failure: name the record and the type, never the
            # content - it can carry source text.
            logger.warning(
                "Replacing corrupt non-object field_assertions (%s) for record %r",
                type(value).__name__, record.get("record_id"),
            )
        value = {}
        record["field_assertions"] = value
    return value


def get_assertions(record: dict[str, Any], field_id: str) -> list[FieldAssertion]:
    """Valid assertions for one field; malformed entries are dropped, never silent.

    A dropped entry is a data-integrity failure and stays visible per
    AGENTS.md: the warning names the record, the field, and how many entries
    were malformed - and nothing about their content, because assertion values
    can carry source text and pydantic error messages embed input excerpts.
    """
    entries = _assertions(record).get(field_id, [])
    if not isinstance(entries, list):
        if entries:
            # A per-field value that is not a list cannot hold assertions;
            # iterating it (a string yields characters, a dict yields keys)
            # would only manufacture drops. Treat it as empty, visibly.
            logger.warning(
                "Ignoring non-list field_assertions value for record %r field %r",
                record.get("record_id"), field_id,
            )
        return []
    result: list[FieldAssertion] = []
    dropped = 0
    for item in entries:
        try:
            result.append(assertion_from_dict(item))
        except ValueError:
            dropped += 1
    if dropped:
        logger.warning(
            "Dropped %d malformed field assertion(s) for record %r field %r",
            dropped, record.get("record_id"), field_id,
        )
    return result


def current_assertion(record: dict[str, Any], field_id: str) -> FieldAssertion | None:
    selected = record.get("current_field_assertions")
    selected_id = selected.get(field_id) if isinstance(selected, dict) else None
    values = get_assertions(record, field_id)
    if selected_id:
        for item in values:
            if item.assertion_id == selected_id:
                return item
    return values[-1] if values else None


def current_assertions(record: dict[str, Any]) -> list[FieldAssertion]:
    """Return the selected assertion for every field identity on a record."""
    selected = record.get("current_field_assertions")
    if not isinstance(selected, dict):
        return []
    result: list[FieldAssertion] = []
    for field_id in selected:
        assertion = current_assertion(record, str(field_id))
        if assertion is not None:
            result.append(assertion)
    return result


def current_assertion_by_name(record: dict[str, Any], field_name: str) -> FieldAssertion | None:
    """Return the selected assertion for a field regardless of schema identity."""
    selected = record.get("current_field_assertions")
    if isinstance(selected, dict):
        for field_id, assertion_id in reversed(list(selected.items())):
            for assertion in get_assertions(record, field_id):
                if (
                    assertion.assertion_id == assertion_id
                    and assertion.field_name == field_name
                    and assertion.container_field_id is None
                ):
                    return assertion
    for field_id, _values in _assertions(record).items():
        current = current_assertion(record, field_id)
        if current is not None and current.field_name == field_name and current.container_field_id is None:
            return current
    return None


def _same_assertion(existing: FieldAssertion, candidate: FieldAssertion) -> bool:
    return (
        existing.record_id == candidate.record_id
        and existing.field_id == candidate.field_id
        and existing.value_status == candidate.value_status
        and existing.value == candidate.value
        and existing.derivation_method == candidate.derivation_method
        and existing.authority_status == candidate.authority_status
        and existing.evaluation_status == candidate.evaluation_status
        and existing.supersedes_assertion_id == candidate.supersedes_assertion_id
        and existing.confidence == candidate.confidence
        and existing.reason == candidate.reason
        and existing.evidence == candidate.evidence
    )


def store_assertion(record: dict[str, Any], assertion: FieldAssertion, *, select: bool = True) -> FieldAssertion:
    """Persist one assertion idempotently and optionally select it as current."""
    # R06: an assertion may never target a Record key DerridAI's machinery owns.
    # Reject before any mutation so no partial bucket or selection is written.
    _reject_reserved_field_name(assertion.field_name, kind="an asserted field name")
    buckets = _assertions(record)
    values = buckets.setdefault(assertion.field_id, [])
    existing = [assertion_from_dict(item) for item in values if isinstance(item, dict)]
    for item in existing:
        if item.assertion_id == assertion.assertion_id or _same_assertion(item, assertion):
            assertion = item
            break
    else:
        values.append(assertion.model_dump(mode="json"))
    if select:
        current = record.setdefault("current_field_assertions", {})
        current[assertion.field_id] = assertion.assertion_id
    return assertion


def _new_assertion(
    record: dict[str, Any],
    *,
    field_name: str,
    schema: Any | None,
    value: Any,
    derivation_method: DerivationMethod,
    evaluation_status: EvaluationStatus,
    authority_status: AuthorityStatus = "unreviewed",
    value_status: ValueStatus = "present",
    select: bool = True,
    field_id_override: str | None = None,
    **kwargs: Any,
) -> FieldAssertion:
    assertion = store_assertion(
        record,
        FieldAssertion(
            record_id=str(record.get("record_id") or ""),
            record_revision=declared_record_revision_or_none(record, operation="building the field assertion"),
            field_id=field_id_override or field_identity(field_name, schema),
            field_name=field_name,
            value=value,
            derivation_method=derivation_method,
            evaluation_status=evaluation_status,
            authority_status=authority_status,
            value_status=value_status,
            **kwargs,
        ),
        select=select,
    )
    _store_repeatable_member_assertions(
        record,
        container_assertion=assertion,
        schema=schema,
        select=select,
    )
    return assertion


def repeatable_member_target_id(
    container_field_id: str, instance_id: str, member_field_id: str
) -> str:
    """Stable assertion target for one member in one stable repeatable instance."""
    return "repeatable:" + uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"derridai:repeatable:{container_field_id}:{instance_id}:{member_field_id}",
    ).hex


def _store_repeatable_member_assertions(
    record: dict[str, Any],
    *,
    container_assertion: FieldAssertion,
    schema: Any | None,
    select: bool,
) -> None:
    """Explode a repeatable container into independently recoverable cELF assertions."""
    if schema is None or container_assertion.field_name is None:
        return
    try:
        field = schema.by_name().get(container_assertion.field_name)
    except AttributeError:
        return
    if field is None or getattr(field, "type", None) != "repeatable":
        return
    rows = container_assertion.value if isinstance(container_assertion.value, list) else []
    members = {member.name: member for member in field.members}
    active_targets: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        instance_id = str(row.get("instance_id") or "").strip()
        if not instance_id:
            continue
        for member_name, member in members.items():
            target_id = repeatable_member_target_id(
                field.field_id, instance_id, member.field_id
            )
            active_targets.add(target_id)
            value = copy.deepcopy(row.get(member_name))
            present = value not in (None, "", [])
            previous = current_assertion(record, target_id)
            expected_value_status = (
                container_assertion.value_status if present else "unresolved"
            )
            expected_evaluation = (
                container_assertion.evaluation_status
                if present
                else "no_supported_value"
            )
            if (
                previous is not None
                and previous.value == value
                and previous.value_status == expected_value_status
                and previous.evaluation_status == expected_evaluation
                and previous.derivation_method == container_assertion.derivation_method
                and previous.authority_status == container_assertion.authority_status
                and previous.evidence == container_assertion.evidence
            ):
                continue
            member_assertion = FieldAssertion(
                record_id=container_assertion.record_id,
                record_revision=container_assertion.record_revision,
                field_id=target_id,
                field_name=container_assertion.field_name,
                container_field_id=field.field_id,
                instance_id=instance_id,
                member_field_id=member.field_id,
                member_name=member_name,
                value=value,
                derivation_method=container_assertion.derivation_method,
                evaluation_status=expected_evaluation,
                authority_status=container_assertion.authority_status,
                value_status=expected_value_status,
                method=container_assertion.method,
                confidence=container_assertion.confidence if present else None,
                calibration=copy.deepcopy(container_assertion.calibration),
                reason=container_assertion.reason,
                evidence=copy.deepcopy(container_assertion.evidence),
                actor=container_assertion.actor,
                model=container_assertion.model,
                run_id=container_assertion.run_id,
                schema_id=container_assertion.schema_id,
                schema_version=container_assertion.schema_version,
                legacy_metadata={
                    **copy.deepcopy(container_assertion.legacy_metadata),
                    "container_assertion_id": container_assertion.assertion_id,
                },
                supersedes_assertion_id=previous.assertion_id if previous else None,
            )
            store_assertion(record, member_assertion, select=select)

    # A human removal is an explicit assertion, never a silent row renumbering.
    if container_assertion.derivation_method == "human" and select:
        for current in list(current_assertions(record)):
            if (
                current.container_field_id == field.field_id
                and current.field_id not in active_targets
                and current.value_status != "confirmed_absent"
            ):
                store_assertion(
                    record,
                    current.model_copy(
                        update={
                            "assertion_id": f"assertion-{uuid.uuid4().hex}",
                            "value": None,
                            "derivation_method": "human",
                            "evaluation_status": "no_supported_value",
                            "authority_status": "human_override",
                            "value_status": "confirmed_absent",
                            "confidence": None,
                            "supersedes_assertion_id": current.assertion_id,
                            "created_at": _now(),
                        }
                    ),
                )


def create_deterministic_assertion(record: dict[str, Any], field_name: str, value: Any, *, schema: Any | None = None, method: str, reason: str = "", confidence: float | None = None) -> FieldAssertion:
    """A value established by an exact, repeatable rule.

    ``confidence`` stays unreported unless the rule itself supplies a documented
    numerical basis: a deterministic derivation without one is evaluated but
    unscored (null), never a synthetic 1.0 (cELF remediation R10, D07).
    """
    present = value not in (None, "", [])
    return _new_assertion(
        record,
        field_name=field_name,
        schema=schema,
        value=value,
        derivation_method="deterministic",
        evaluation_status="value_supported" if present else "no_supported_value",
        value_status="present" if present else "unresolved",
        method=method,
        reason=reason,
        confidence=confidence if present else None,
    )


def create_inherited_assertion(record: dict[str, Any], field_name: str, value: Any, *, schema: Any | None = None, method: str = "manifest_inheritance", reason: str = "") -> FieldAssertion:
    present = value not in (None, "", [])
    return _new_assertion(
        record,
        field_name=field_name,
        schema=schema,
        value=value,
        derivation_method="inherited",
        evaluation_status="not_evaluated",
        value_status="present" if present else "unresolved",
        method=method,
        reason=reason,
        confidence=None,
    )


def create_model_assertion(
    record: dict[str, Any],
    field_name: str,
    value: Any,
    *,
    schema: Any | None = None,
    outcome: str = "supported_value",
    confidence: float | None = None,
    method: str = "llm",
    reason: str = "",
    evidence: list[dict[str, Any]] | None = None,
    model: str | None = None,
    run_id: str | None = None,
    schema_id: str | None = None,
    schema_version: str | None = None,
    select: bool = True,
) -> FieldAssertion:
    evaluation: EvaluationStatus = {
        "supported_value": "value_supported",
        "no_supported_value": "no_supported_value",
        "uncertain": "value_supported" if value not in (None, "", []) else "no_supported_value",
        "evaluation_failed": "evaluation_failed",
    }.get(str(outcome), "evaluation_failed")
    status: ValueStatus = "present" if value not in (None, "", []) else "unresolved"
    if evaluation == "evaluation_failed":
        status = "invalid" if value not in (None, "", []) else "unresolved"
    return _new_assertion(
        record, field_name=field_name, schema=schema, value=value,
        derivation_method="model", evaluation_status=evaluation,
        value_status=status, method=method, confidence=confidence, reason=reason,
        evidence=evidence or [], model=model, run_id=run_id, schema_id=schema_id,
        schema_version=schema_version, select=select,
    )


def create_nlp_assertion(
    record: dict[str, Any],
    field_name: str,
    value: Any,
    *,
    schema: Any | None = None,
    reason: str,
    evidence: list[dict[str, Any]],
    method: str = "nlp",
    confidence: float | None = None,
    model: str | None = None,
    legacy_metadata: dict[str, Any] | None = None,
    select: bool = True,
) -> FieldAssertion:
    """An unreviewed value candidate derived from current-text linguistic analysis."""
    return _new_assertion(
        record,
        field_name=field_name,
        schema=schema,
        value=value,
        derivation_method="derridai:nlp",
        evaluation_status="value_supported",
        method=method,
        confidence=confidence,
        reason=reason,
        evidence=evidence,
        model=model,
        legacy_metadata=copy.deepcopy(legacy_metadata or {}),
        select=select,
    )


def create_memory_assertion(
    record: dict[str, Any],
    field_name: str,
    value: Any,
    *,
    schema: Any | None = None,
    confidence: float | None = None,
    reason: str,
    evidence: list[dict[str, Any]],
    model: str | None = None,
    legacy_metadata: dict[str, Any] | None = None,
    select: bool = True,
) -> FieldAssertion:
    """A value suggested by reviewed precedents whose evidence matched this record's source span.

    Exemplar similarity is a retrieval diagnostic, not calibrated confidence: the
    prefill pipeline reports it through ``legacy_metadata`` and keeps ``confidence``
    unreported unless an independently defined and approved confidence method
    supplies it (cELF remediation R30, ruling A5).
    """
    return _new_assertion(
        record, field_name=field_name, schema=schema, value=value,
        derivation_method="derridai:memory", evaluation_status="value_supported",
        method="metadata_memory", confidence=confidence, reason=reason,
        evidence=evidence, model=model, select=select,
        legacy_metadata=copy.deepcopy(legacy_metadata or {}),
    )


def confirm_assertion(record: dict[str, Any], assertion: FieldAssertion, *, actor: str | None = None, reason: str = "") -> FieldAssertion:
    present = assertion.value not in (None, "", [])
    confirmed = store_assertion(
        record,
        assertion.model_copy(update={
            "assertion_id": f"assertion-{uuid.uuid4().hex}",
            "authority_status": "human_confirmed",
            "evaluation_status": "value_supported" if present else assertion.evaluation_status,
            "value_status": "present" if present else assertion.value_status,
            "actor": actor,
            "reason": reason or assertion.reason,
            "legacy_status": None,
            "record_revision": declared_record_revision_or_none(record, operation="the human-confirmation supersession"),
            "supersedes_assertion_id": assertion.assertion_id,
            "created_at": _now(),
        }),
    )
    for member in list(current_assertions(record)):
        if member.legacy_metadata.get("container_assertion_id") != assertion.assertion_id:
            continue
        store_assertion(
            record,
            member.model_copy(update={
                "assertion_id": f"assertion-{uuid.uuid4().hex}",
                "authority_status": "human_confirmed",
                "actor": actor,
                "reason": reason or member.reason,
                "supersedes_assertion_id": member.assertion_id,
                "created_at": _now(),
                "legacy_metadata": {
                    **member.legacy_metadata,
                    "container_assertion_id": confirmed.assertion_id,
                },
            }),
        )
    return confirmed


def create_human_assertion(
    record: dict[str, Any],
    field_name: str,
    value: Any,
    *,
    schema: Any | None = None,
    supersedes: FieldAssertion | None = None,
    override: bool = False,
    actor: str | None = None,
    reason: str = "",
    method: str = "human_review",
    evidence: list[dict[str, Any]] | None = None,
) -> FieldAssertion:
    present = value not in (None, "", [])
    return _new_assertion(
        record,
        field_name=field_name,
        schema=schema,
        value=value,
        derivation_method="human",
        evaluation_status="value_supported" if present else "no_supported_value",
        authority_status="human_override" if override else "human_confirmed",
        value_status="present" if present else "unresolved",
        method=method,
        actor=actor,
        reason=reason or ("Human record-level override." if override else "Human-reviewed value."),
        supersedes_assertion_id=supersedes.assertion_id if supersedes else None,
        field_id_override=supersedes.field_id if supersedes else None,
        evidence=copy.deepcopy(evidence or []),
    )


def override_assertion(record: dict[str, Any], field_name: str, value: Any, *, schema: Any | None = None, supersedes: FieldAssertion | None = None, actor: str | None = None, reason: str = "") -> FieldAssertion:
    return create_human_assertion(
        record,
        field_name,
        value,
        schema=schema,
        supersedes=supersedes,
        override=True,
        actor=actor,
        reason=reason,
        method="human_review",
    )


def confirm_absence(record: dict[str, Any], field_name: str, *, schema: Any | None = None, prior: FieldAssertion | None = None, actor: str | None = None, reason: str = "") -> FieldAssertion:
    legacy_model_placeholder = bool(
        prior
        and prior.derivation_method == "model"
        and is_placeholder(prior.value)
    )
    confirms_prior_absence = bool(
        prior
        and (
            (
                prior.evaluation_status == "no_supported_value"
                and prior.value_status in {"unresolved", "confirmed_absent"}
            )
            or legacy_model_placeholder
        )
    )
    derivation: DerivationMethod = (
        prior.derivation_method if prior and confirms_prior_absence else "human"
    )
    return _new_assertion(
        record, field_name=field_name, schema=schema, value=None,
        derivation_method=derivation, evaluation_status="no_supported_value",
        authority_status="human_confirmed", value_status="confirmed_absent",
        method="human_review", actor=actor,
        confidence=prior.confidence if prior and confirms_prior_absence else None,
        calibration=copy.deepcopy(prior.calibration) if prior and confirms_prior_absence else None,
        evidence=copy.deepcopy(prior.evidence) if prior and confirms_prior_absence else [],
        model=prior.model if prior and confirms_prior_absence else None,
        run_id=prior.run_id if prior and confirms_prior_absence else None,
        schema_id=prior.schema_id if prior else None,
        schema_version=prior.schema_version if prior else None,
        reason=reason or "Reviewer confirmed that no supported value applies.",
        supersedes_assertion_id=prior.assertion_id if prior else None,
        field_id_override=prior.field_id if prior else None,
    )


def create_unresolved_assertion(
    record: dict[str, Any],
    field_name: str,
    *,
    schema: Any | None = None,
    derivation_method: DerivationMethod = "other",
    evaluation_status: EvaluationStatus = "not_evaluated",
    method: str,
    reason: str,
    confidence: float | None = None,
    legacy_metadata: dict[str, Any] | None = None,
) -> FieldAssertion:
    """Record an unresolved field without inventing semantic absence."""
    if evaluation_status == "not_evaluated":
        confidence = None
    return _new_assertion(
        record,
        field_name=field_name,
        schema=schema,
        value=None,
        derivation_method=derivation_method,
        evaluation_status=evaluation_status,
        value_status="unresolved",
        method=method,
        reason=reason,
        confidence=confidence,
        legacy_metadata=copy.deepcopy(legacy_metadata or {}),
    )


def record_evaluation_failure(
    record: dict[str, Any],
    field_name: str,
    *,
    family: str,
    reason: str,
    failure_code: str = "",
    failure_class: str = "",
    method: str = "llm",
    schema: Any | None = None,
) -> FieldAssertion | None:
    """Record that one field's evaluation attempt failed operationally.

    A timeout, a crash, or a malformed answer must never be readable as a
    completed evaluation — neither a supported value nor a supported absence.
    The marker states ``evaluation_failed`` and carries the original failure,
    so no consumer can mistake the field for a settled scholarly result
    (cELF remediation R09). A completed evaluation later supersedes the marker
    through the ordinary assertion history.

    Values a reviewer owns, or that were established deterministically or
    inherited, are never marked: a failed model family cannot replace
    authority. An assertion that already carries a value is left untouched
    too — a failure marker carries no value, and projecting it would erase
    the value the reviewer is looking at. Returns ``None`` when nothing
    changed: an authoritative or valued assertion is in place, or the
    identical failure is already recorded.
    """
    current = current_assertion_by_name(record, field_name)
    if current is not None:
        if current.authority_status in {"human_confirmed", "human_override"}:
            return None
        if current.derivation_method in {"deterministic", "inherited"}:
            return None
        if current.value_status == "present" or current.value not in (None, "", []):
            return None
        prior = current.legacy_metadata or {}
        if (
            current.evaluation_status == "evaluation_failed"
            and str(prior.get("failure_family") or "") == str(family)
            and str(prior.get("failure_code") or "") == str(failure_code)
            and str(prior.get("failure_class") or "") == str(failure_class)
            and current.reason == reason
        ):
            # The same failure is already visible on this field; do not stack duplicates.
            return None
    return _new_assertion(
        record,
        field_name=field_name,
        schema=schema,
        value=None,
        derivation_method="model",
        evaluation_status="evaluation_failed",
        authority_status="unreviewed",
        value_status="unresolved",
        method=method,
        reason=reason,
        supersedes_assertion_id=current.assertion_id if current is not None else None,
        legacy_metadata={
            "failure_family": str(family),
            "failure_code": str(failure_code),
            "failure_class": str(failure_class),
        },
    )


def conclusion_from_status(
    record: dict[str, Any],
    field_name: str,
    status: dict[str, Any],
    *,
    schema: Any | None = None,
    evidence: Any = None,
) -> FieldAssertion | None:
    """The canonical assertion a freshly computed compatibility status describes.

    A completed evaluation uses this when it supersedes an earlier operational
    failure marker: the new conclusion — with its reason, evidence and
    evaluation axis — enters the assertion history instead of the stale marker
    remaining current (cELF remediation R09). The caller links the history with
    ``supersedes_assertion_id`` before storing.
    """
    return _legacy_assertion(
        record, field_name, record.get(field_name), status, schema=schema, evidence=evidence,
    )


def replace_assertion_evidence(
    record: dict[str, Any],
    assertion: FieldAssertion,
    evidence: list[dict[str, Any]],
    *,
    actor: str | None = None,
    reason: str = "",
) -> FieldAssertion:
    """Supersede an assertion when a reviewer changes its evidence binding."""
    return store_assertion(
        record,
        assertion.model_copy(update={
            "assertion_id": f"assertion-{uuid.uuid4().hex}",
            "record_revision": declared_record_revision_or_none(record, operation="the evidence-binding supersession"),
            "evidence": copy.deepcopy(evidence),
            "actor": actor or assertion.actor,
            "reason": reason or assertion.reason,
            "supersedes_assertion_id": assertion.assertion_id,
            "created_at": _now(),
        }),
    )


def reset_fields_for_evaluation(
    record: dict[str, Any],
    fields: set[str] | list[str] | tuple[str, ...],
    *,
    schema: Any | None = None,
    discard_history: bool = False,
    method: str = "metadata_rerun",
    reason: str = "Field reset for a fresh metadata evaluation.",
) -> None:
    """Reset selected fields without confusing a compatibility projection for authority.

    Ephemeral worker copies may discard assertion history. Durable records instead
    preserve history and select a new unresolved assertion until evaluation writes
    a replacement.
    """
    # R06: reject reserved keys before any mutation, so a reset can never pop or
    # re-assert a Record key DerridAI's machinery owns.
    reserved = sorted(str(item) for item in fields if is_reserved_field_name(item))
    if reserved:
        raise ValueError(
            "Reserved Record keys cannot be reset as metadata fields: " + ", ".join(reserved)
        )

    migrate_record_assertions(record, schema)
    wanted = {str(field) for field in fields if str(field)}
    buckets = _assertions(record)
    selected = record.setdefault("current_field_assertions", {})
    for field in wanted:
        matching_ids = [
            field_id
            for field_id, values in list(buckets.items())
            if any(
                isinstance(item, dict) and str(item.get("field_name") or "") == field
                for item in (values if isinstance(values, list) else [])
            )
        ]
        record.pop(field, None)
        if discard_history:
            for field_id in matching_ids:
                buckets.pop(field_id, None)
                if isinstance(selected, dict):
                    selected.pop(field_id, None)
        else:
            for field_id in matching_ids:
                member = current_assertion(record, field_id)
                if member is None or member.container_field_id is None:
                    continue
                store_assertion(
                    record,
                    member.model_copy(update={
                        "assertion_id": f"assertion-{uuid.uuid4().hex}",
                        "value": None,
                        "derivation_method": "other",
                        "evaluation_status": "not_evaluated",
                        "authority_status": "unreviewed",
                        "value_status": "unresolved",
                        "method": method,
                        "confidence": None,
                        "reason": reason,
                        "supersedes_assertion_id": member.assertion_id,
                        "created_at": _now(),
                    }),
                )
            create_unresolved_assertion(
                record,
                field,
                schema=schema,
                derivation_method="other",
                evaluation_status="not_evaluated",
                method=method,
                reason=reason,
            )
        status_map = record.get("metadata_field_status")
        if isinstance(status_map, dict):
            status_map.pop(field, None)
        evidence_map = record.get("metadata_evidence")
        if isinstance(evidence_map, dict):
            evidence_map.pop(field, None)
    project_record_assertions(record)


def reopen_assertion(
    record: dict[str, Any],
    assertion: FieldAssertion,
    *,
    actor: str | None = None,
    reason: str = "",
    legacy_metadata: dict[str, Any] | None = None,
) -> FieldAssertion:
    metadata = copy.deepcopy(assertion.legacy_metadata)
    metadata.update(copy.deepcopy(legacy_metadata or {}))
    return store_assertion(record, assertion.model_copy(update={
        "assertion_id": f"assertion-{uuid.uuid4().hex}",
        "legacy_status": None,
        "legacy_metadata": metadata,
        "authority_status": "disputed",
        "value_status": "unresolved",
        "actor": actor,
        "reason": reason or "Reopened for review.",
        "supersedes_assertion_id": assertion.assertion_id,
        "created_at": _now(),
    }))


def invalidate_assertion(record: dict[str, Any], assertion: FieldAssertion, *, actor: str | None = None, reason: str = "") -> FieldAssertion:
    return store_assertion(record, assertion.model_copy(update={
        "assertion_id": f"assertion-{uuid.uuid4().hex}",
        "legacy_status": None,
        "authority_status": "disputed",
        "value_status": "invalid",
        "actor": actor,
        "reason": reason or "Assertion failed validation.",
        "supersedes_assertion_id": assertion.assertion_id,
        "created_at": _now(),
    }))


def _compatibility_status(assertion: FieldAssertion) -> str:
    if assertion.legacy_status:
        legacy = {
            "llm_inferred": "model_inferred",
            "human_confirmed_absent": "confirmed_absent",
        }.get(assertion.legacy_status, assertion.legacy_status)
        if legacy in {
            "model_inferred", "human_confirmed", "human_override", "deterministic",
            "inherited", "confirmed_absent", "unresolved", "invalid",
        }:
            return legacy
    if assertion.value_status == "confirmed_absent":
        return "confirmed_absent"
    if assertion.value_status == "invalid":
        return "invalid"
    if assertion.value_status == "unresolved" or assertion.evaluation_status == "evaluation_failed":
        return "unresolved"
    if assertion.authority_status == "human_override":
        return "human_override"
    if assertion.authority_status == "human_confirmed":
        return "human_confirmed"
    if assertion.derivation_method == "model" or str(assertion.derivation_method).startswith("derridai:"):
        # Unreviewed suggestions that need a human decision, like a model proposal.
        return "model_inferred"
    if assertion.derivation_method == "deterministic":
        return "deterministic"
    if assertion.derivation_method == "inherited":
        return "inherited"
    if assertion.derivation_method == "imported":
        # Legacy records with a value but no metadata status were already
        # accepted by the compatibility surface. Keep that state review-neutral
        # while the canonical assertion remains explicitly not evaluated.
        return "inherited"
    return "unresolved"


def _note_reserved_projection(record: dict[str, Any], assertion: FieldAssertion) -> None:
    """A current assertion claims a reserved Record key: never project it, stay visible.

    The schema layer rejects reserved names at creation, import and rename, so this
    guard only fires for hand-crafted or pre-remediation records (audit R06/P13).
    The anomaly is recorded where reviewers already look — ``field_assertion_errors``
    — and the message names the record and field only; assertion values can carry
    source text and are never echoed.
    """
    name = str(assertion.field_name)
    record_id = str(record.get("record_id") or "")
    logger.warning(
        "Assertion %s on record %r targets reserved Record key %r; not projected",
        assertion.assertion_id, record_id, name,
    )
    message = (
        f"assertion {assertion.assertion_id!r} for record {record_id!r} targets reserved "
        f"Record key {name!r} and was not projected"
    )
    errors = record.setdefault("field_assertion_errors", [])
    if isinstance(errors, list) and message not in errors:
        errors.append(message)


def project_record_assertions(record: dict[str, Any]) -> dict[str, Any]:
    """Materialize current values and compatibility views from assertions."""
    status_map: dict[str, Any] = {}
    evidence_map: dict[str, Any] = {}
    repeatable_rows: dict[str, dict[str, dict[str, Any]]] = {}
    repeatable_order: dict[str, list[str]] = {}
    for assertion in current_assertions(record):
        if not (
            assertion.container_field_id
            and assertion.field_name
            and assertion.instance_id
            and assertion.member_name
        ):
            continue
        if is_reserved_field_name(assertion.field_name):
            # The container key is a Record key DerridAI owns; member rows may
            # never materialize over it (R06).
            _note_reserved_projection(record, assertion)
            continue
        rows = repeatable_rows.setdefault(assertion.field_name, {})
        row = rows.setdefault(
            assertion.instance_id,
            {"instance_id": assertion.instance_id},
        )
        if assertion.value_status == "present":
            row[assertion.member_name] = copy.deepcopy(assertion.value)
        elif assertion.value_status == "confirmed_absent":
            row[assertion.member_name] = None
    for container_name, rows in repeatable_rows.items():
        if is_reserved_field_name(container_name):
            # Defensive: assembly above already skips reserved containers.
            continue
        prior = record.get(container_name)
        prior_ids = [
            str(row.get("instance_id"))
            for row in prior
            if isinstance(row, dict) and row.get("instance_id") in rows
        ] if isinstance(prior, list) else []
        repeatable_order[container_name] = prior_ids + sorted(set(rows) - set(prior_ids))
        record[container_name] = [
            rows[instance_id]
            for instance_id in repeatable_order[container_name]
            if any(key != "instance_id" and value not in (None, "", []) for key, value in rows[instance_id].items())
        ]
    prior_status_map = record.get("metadata_field_status")
    if not isinstance(prior_status_map, dict):
        prior_status_map = {}
    compatibility_by_name: dict[str, dict[str, Any]] = {}
    for field_name, prior in prior_status_map.items():
        if isinstance(prior, dict):
            compatibility_by_name[str(field_name)] = copy.deepcopy(prior)
    for field_id, _raw_values in _assertions(record).items():
        current = current_assertion(record, field_id)
        if current is None or not current.field_name:
            continue
        # Repeatable member assertions are authoritative provenance for the
        # structured container, not additional top-level Record fields.
        if current.container_field_id is not None:
            continue
        if is_reserved_field_name(current.field_name):
            # R06: a reserved Record key (identity, source, provenance, revision
            # or assertion state) is never materialized from an assertion, and no
            # compatibility status or evidence entry is created under its name.
            _note_reserved_projection(record, current)
            continue
        selected_for_name = current_assertion_by_name(record, current.field_name)
        if selected_for_name is None or selected_for_name.assertion_id != current.assertion_id:
            continue
        if current.field_name in repeatable_rows:
            # Member assertions are canonical; the container assertion carries
            # aggregate compatibility status but cannot overwrite their projection.
            pass
        elif current.value_status == "confirmed_absent":
            record[current.field_name] = None
        elif current.value_status == "present" or current.value not in (None, "", []):
            # Unresolved/invalid assertions may intentionally carry a visible
            # candidate value for human review. Epistemic uncertainty belongs
            # in value_status/evaluation_status, not in destructive projection.
            record[current.field_name] = copy.deepcopy(current.value)
        elif (
            current.method == "human_recheck"
            or bool((current.legacy_metadata or {}).get("blind"))
            or bool((current.legacy_metadata or {}).get("recheck"))
        ):
            # Blind review requires an explicit empty control while the sealed
            # answer lives only in the audit ledger.
            record[current.field_name] = None
        else:
            record.pop(current.field_name, None)
        status = {
            "status": _compatibility_status(current),
            "method": current.method or current.derivation_method,
            "reason": current.reason,
            "confidence": current.confidence,
            "assertion_id": current.assertion_id,
            "field_id": current.field_id,
            "derivation_method": current.derivation_method,
            "evaluation_status": current.evaluation_status,
            "authority_status": current.authority_status,
            "value_status": current.value_status,
        }
        for key, value in compatibility_by_name.get(current.field_name, {}).items():
            if key not in status:
                status[key] = copy.deepcopy(value)
        prior = prior_status_map.get(current.field_name)
        if isinstance(prior, dict):
            # Preserve legacy audit keys (for example blind/recheck markers and
            # raw model values) while canonical fields become authoritative once
            # the compatibility status already points at this assertion.
            for key, value in current.legacy_metadata.items():
                if key not in status:
                    status[key] = copy.deepcopy(value)
            for key, value in prior.items():
                if key not in status:
                    status[key] = copy.deepcopy(value)
            # A legacy status has no assertion identity yet. Keep its public
            # vocabulary during the first read, even when the canonical state
            # distinguishes a proposed value from an unresolved absence.
            if not prior.get("assertion_id") and current.supersedes_assertion_id is None:
                for key in ("status", "method", "confidence", "reason"):
                    if key in prior:
                        status[key] = copy.deepcopy(prior[key])
        if current.evaluation_status == "not_evaluated":
            if not (isinstance(prior, dict) and not prior.get("assertion_id") and "confidence" in prior):
                status.pop("confidence", None)
        status_map[current.field_name] = status
        compatibility_by_name[current.field_name] = copy.deepcopy(status)
        if current.evidence:
            evidence_map[current.field_name] = copy.deepcopy(current.evidence[0] if len(current.evidence) == 1 else {"spans": current.evidence})
    if status_map:
        prior_status = record.get("metadata_field_status")
        if isinstance(prior_status, dict):
            for field, status in status_map.items():
                prior = prior_status.get(field)
                if isinstance(prior, dict):
                    for key, value in prior.items():
                        if key not in status and key not in {"status", "method", "confidence", "reason"}:
                            status[key] = value
        record["metadata_field_status"] = status_map
    record["metadata_evidence"] = evidence_map
    return record


def _legacy_assertion(
    record: dict[str, Any],
    field_name: str,
    value: Any,
    status: dict[str, Any],
    *,
    schema: Any | None,
    evidence: Any,
) -> FieldAssertion | None:
    legacy_status_name = str(status.get("status") or "").strip()
    if not legacy_status_name and value in (None, "", []):
        return None
    derivation: DerivationMethod
    evaluation: EvaluationStatus
    authority: AuthorityStatus
    value_status: ValueStatus
    derivation, evaluation, authority, value_status = _STATUS_TO_CANONICAL.get(
        legacy_status_name,
        ("imported", "not_evaluated", "unreviewed", "present" if value not in (None, "", []) else "unresolved"),
    )
    if legacy_status_name == "unresolved":
        evaluation = "value_supported" if value not in (None, "", []) else "no_supported_value"
    if legacy_status_name == "invalid":
        evaluation = "evaluation_failed" if str(status.get("reason_code") or "") in {"invalid_value", "validation_failed"} else "value_supported"
    if legacy_status_name == "human_confirmed" and str(status.get("method") or "").casefold() not in {"llm", "human_review_of_llm_proposal", "human_adjudication_cache"}:
        derivation = "human" if str(status.get("method") or "").casefold().startswith("human") else "imported"
    if legacy_status_name == "confirmed_absent" and str(status.get("method") or "").casefold() in {"human", "human_review"}:
        derivation = "human"
    if value in (None, "", []) and value_status == "present":
        value_status = "unresolved"
        evaluation = "no_supported_value"
    if value_status == "confirmed_absent":
        value = None
    raw_evidence = evidence if isinstance(evidence, list) else [evidence] if isinstance(evidence, dict) else []
    declared_revision = declared_record_revision_or_none(record, operation="the legacy-status assertion")
    candidate = FieldAssertion(
        assertion_id=f"assertion-{uuid.uuid5(uuid.NAMESPACE_URL, json.dumps([record.get('record_id'), declared_revision, field_identity(field_name, schema), legacy_status_name, value, status, raw_evidence], default=str, sort_keys=True)).hex}",
        record_id=str(record.get("record_id") or ""),
        record_revision=declared_revision,
        field_id=field_identity(field_name, schema),
        field_name=field_name,
        value=value,
        derivation_method=derivation,
        evaluation_status=evaluation,
        authority_status=authority,
        value_status=value_status,
        method=str(status.get("method") or "") or None,
        confidence=(
            status.get("confidence")
            if evaluation != "not_evaluated" and isinstance(status.get("confidence"), (int, float))
            else None
        ),
        reason=str(status.get("reason") or status.get("reason_code") or "Migrated from legacy metadata state."),
        evidence=[item for item in raw_evidence if isinstance(item, dict)],
        actor=status.get("actor"),
        model=status.get("model"),
        run_id=status.get("run_id"),
        schema_id=str(getattr(schema, "id", "") or "") or None,
        schema_version=str(getattr(schema, "schema_version", "") or "") or None,
        legacy_metadata={
            key: copy.deepcopy(value)
            for key, value in status.items()
            if key not in {
                "status", "method", "reason", "confidence", "assertion_id", "field_id",
                "derivation_method", "evaluation_status", "authority_status", "value_status",
                "actor", "model", "run_id", "schema_id", "schema_version",
            }
        },
        legacy_status=legacy_status_name or None,
    )
    return candidate


def migrate_record_assertions(record: dict[str, Any], schema: Any | None = None) -> dict[str, Any]:
    """Idempotently convert legacy metadata fields/status/evidence into assertions."""
    assertions = _assertions(record)
    if assertions:
        # Normalize any hand-written assertion dictionaries and ensure a
        # current selector exists; do not duplicate already migrated state.
        normalized: dict[str, list[dict[str, Any]]] = {}
        raw_selection_ids: dict[str, set[str]] = {}
        for field_id, values in assertions.items():
            raw_ids: set[str] = set()
            for value in values if isinstance(values, list) else []:
                if isinstance(value, dict) and value.get("assertion_id"):
                    raw_ids.add(str(value["assertion_id"]))
                try:
                    item = assertion_from_dict(value)
                except ValueError as exc:
                    errors = record.setdefault("field_assertion_errors", [])
                    if isinstance(errors, list):
                        errors.append(str(exc))
                    continue
                normalized.setdefault(field_id, []).append(item.model_dump(mode="json"))
            raw_selection_ids[str(field_id)] = raw_ids
        record["field_assertions"] = normalized
        current = record.setdefault("current_field_assertions", {})
        selected_names: set[str] = set()
        if isinstance(current, dict):
            for selected_field_id, selected_id in list(current.items()):
                bucket = normalized.get(str(selected_field_id)) or []
                selected_item = next(
                    (
                        item
                        for item in bucket
                        if isinstance(item, dict) and item.get("assertion_id") == selected_id
                    ),
                    None,
                )
                if selected_item is None and str(selected_id) in raw_selection_ids.get(str(selected_field_id), set()):
                    # The selected entry was present in the raw bucket but did
                    # not survive normalization: it is malformed, and the
                    # repair below would silently substitute another
                    # assertion for the choice that was made. Record it so
                    # no verdict can be clean (cELF remediation R13, P40).
                    # A selection whose ID never existed in this bucket is a
                    # legacy-identity rotation and stays the documented
                    # silent-repair case.
                    errors = record.setdefault("field_assertion_errors", [])
                    if isinstance(errors, list):
                        errors.append(
                            f"current selection {selected_id!r} for field {selected_field_id!r} "
                            "is malformed and cannot carry the selection"
                        )
                if selected_item and selected_item.get("field_name"):
                    selected_names.add(str(selected_item["field_name"]))
                elif selected_field_id not in normalized:
                    current.pop(selected_field_id, None)
        for field_id, bucket in normalized.items():
            valid_selected = bool(
                current.get(field_id)
                and any(item["assertion_id"] == current[field_id] for item in bucket)
            )
            if valid_selected:
                continue
            field_name = str((bucket[-1] if bucket else {}).get("field_name") or "")
            # A non-selected assertion bucket may use a newer schema identity
            # while the authoritative/current value is still selected under a
            # legacy identity. Preserve that non-selection across persistence;
            # otherwise migration would silently promote an advisory candidate.
            if field_name and field_name in selected_names:
                current.pop(field_id, None)
                continue
            if bucket:
                current[field_id] = bucket[-1]["assertion_id"]
                if field_name:
                    selected_names.add(field_name)
        if schema is not None:
            for selected in list(current_assertions(record)):
                if selected.container_field_id is None:
                    _store_repeatable_member_assertions(
                        record,
                        container_assertion=selected,
                        schema=schema,
                        select=True,
                    )
    statuses = record.get("metadata_field_status") if isinstance(record.get("metadata_field_status"), dict) else {}
    evidence_map = record.get("metadata_evidence") if isinstance(record.get("metadata_evidence"), dict) else {}
    names = set(statuses) | {
        key for key in record
        if key not in _NON_ASSERTION_FIELDS and not key.startswith("_") and not _operational_key(key)
        and key not in {"field_assertions", "current_field_assertions", "metadata_field_status", "metadata_evidence"}
    }
    if schema is not None:
        try:
            names.update(schema.field_names())
        except AttributeError:
            pass
    for name in sorted(str(item) for item in names):
        if not name or is_reserved_field_name(name):
            # The registry is the authoritative "not scholarly metadata" set; it
            # covers _NON_ASSERTION_FIELDS plus the assertion bookkeeping keys, so
            # legacy state (root values, status-map entries) can never mint an
            # assertion over a Record key DerridAI owns (R06).
            continue
        existing_current = current_assertion_by_name(record, name)
        status = statuses.get(name) if isinstance(statuses.get(name), dict) else {}
        field_id = existing_current.field_id if existing_current is not None else field_identity(name, schema)
        value = record.get(name)
        assertion = _legacy_assertion(record, name, value, status, schema=schema, evidence=evidence_map.get(name))
        if assertion is None:
            continue
        if assertion.field_id != field_id:
            assertion = assertion.model_copy(update={"field_id": field_id})
        current = current_assertion(record, field_id)
        if current is None:
            # A genuinely unmigrated field: carry the legacy root value into
            # assertion form.
            store_assertion(record, assertion)
        elif (
            current.value in (None, "", [])
            and value not in (None, "", [])
            and current.value_status != "confirmed_absent"
        ):
            # Value recovery, not authority replacement: the selected
            # assertion carries no value while the root does, so the root
            # value would otherwise be lost. A selection that DOES carry a
            # value is authoritative and is never replaced here — a later
            # Record revision, differing projected evidence or a legacy
            # status map must not demote it (cELF remediation R11). A
            # confirmed absence is a deliberate decision, so a root value
            # conflicting with it is never silently recovered into the
            # selection either.
            store_assertion(record, assertion)
    return project_record_assertions(record)


def accept_unreviewed_suggestions(record: dict[str, Any]) -> int:
    """Select every eligible suggested value on a publication copy.

    This compatibility helper applies autonomous selection without laundering the
    candidate's derivation, evaluation, authority, value state, confidence, or
    evidence into a human-confirmed result.
    """
    migrate_record_assertions(record)
    accepted = 0
    for field_id in list(_assertions(record)):
        current = current_assertion(record, field_id)
        if current is None or current.authority_status != "unreviewed" or current.value_status in {"present", "confirmed_absent"}:
            continue
        candidate = current if current.value_status != "invalid" and current.value not in (None, "", []) else None
        if candidate is None and current.value_status != "invalid":
            candidate = next(
                (
                    item for item in reversed(get_assertions(record, field_id))
                    if item.authority_status == "unreviewed" and item.derivation_method != "human"
                    and item.value_status != "invalid" and item.value not in (None, "", [])
                ),
                None,
            )
        if candidate is None:
            continue
        decision = {
            "at": _now(),
            "actor_kind": "autonomous_policy",
            "field": current.field_name,
            "assertion_id": candidate.assertion_id,
            "selected_value": candidate.value,
            "reason_code": (candidate.legacy_metadata or {}).get("reason_code") or "unresolved",
            "confidence_reported": candidate.confidence is not None,
        }
        store_assertion(record, candidate.model_copy(update={
            "assertion_id": f"assertion-{uuid.uuid4().hex}",
            "legacy_metadata": {**candidate.legacy_metadata, "autonomous_decision": decision},
            "reason": candidate.reason or "Selected by autonomous policy without human confirmation.",
            "record_revision": declared_record_revision_or_none(record, operation="the autonomous selection supersession"),
            "supersedes_assertion_id": current.assertion_id,
            "created_at": decision["at"],
        }))
        accepted += 1
    project_record_assertions(record)
    return accepted


def validate_projection(record: dict[str, Any]) -> list[str]:
    """Detect drift between canonical assertions and compatibility projections."""
    errors: list[str] = []
    for field_id in _assertions(record):
        assertion = current_assertion(record, field_id)
        if assertion is None or not assertion.field_name:
            continue
        if is_reserved_field_name(assertion.field_name):
            # R06: the projection guard skips reserved keys entirely, so a drift
            # comparison against the real Record key would be meaningless. The
            # collision itself is the failure; report it visibly. This also
            # covers repeatable members, whose field_name is the container key.
            errors.append(
                f"{assertion.field_name}: reserved Record key cannot be asserted or projected"
            )
            continue
        if assertion.container_field_id is not None:
            # Repeatable member assertions are authoritative provenance for the
            # structured container, not additional top-level fields; they carry
            # the container's field_name but project into its rows (see
            # project_record_assertions), so a top-level drift comparison would
            # compare a member value against the whole container projection.
            continue
        if assertion.value_status == "present":
            expected = assertion.value
        elif assertion.value_status == "confirmed_absent":
            expected = None
        else:
            expected = record.get(assertion.field_name)
        if record.get(assertion.field_name) != expected:
            errors.append(f"{assertion.field_name}: materialized value differs from current assertion")
        status = (record.get("metadata_field_status") or {}).get(assertion.field_name)
        if isinstance(status, dict) and status.get("assertion_id") not in {None, assertion.assertion_id}:
            errors.append(f"{assertion.field_name}: metadata_field_status points at another assertion")
    return errors


def migrate_records(records: list[dict[str, Any]], schema: Any | None = None) -> dict[str, Any]:
    """Migrate an in-memory corpus and return counts suitable for dry-run reports."""
    report: dict[str, Any] = {
        "records": len(records),
        "migrated": 0,
        "assertions": 0,
        "ambiguous": 0,
        "errors": [],
    }
    for record in records:
        before = bool(record.get("field_assertions"))
        migrate_record_assertions(record, schema)
        if not before:
            report["migrated"] += 1
        report["assertions"] += sum(len(values) for values in (record.get("field_assertions") or {}).values())
        report["ambiguous"] += sum(
            1 for status in (record.get("metadata_field_status") or {}).values()
            if isinstance(status, dict) and status.get("status") in {"unresolved", "invalid"}
        )
        report["errors"].extend(validate_projection(record))
    return report
