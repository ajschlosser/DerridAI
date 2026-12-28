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

"""Durable review-event and claim provenance.

The reviewed corpus RecordRevision remains authoritative for current metadata.
This module keeps a durable audit binding for each human decision plus
claim/support relationships in SQLite. Chroma and other search indexes are
derived projections and are always resolved back to current corpus state before
they can be used as evidence.
"""

from __future__ import annotations

import copy
import hashlib
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .field_assertions import (
    current_assertion_by_name,
    field_identity,
    migrate_record_assertions,
)
from .system_store import system_store

DecisionKind = Literal["value", "absence", "correction"]
SupportRelation = Literal["supports", "contrasts", "qualifies", "quotes", "attribution"]


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _optional_int(value: Any) -> int | None:
    if value in (None, "") or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _legacy_offset(primary: Any, legacy: Any) -> Any:
    """Prefer the current offset field, falling back to the legacy field only when absent.

    Zero is a legitimate character offset (the first block of a source), so the
    fallback must test for absence rather than falsiness.
    """
    return primary if primary is not None else legacy


class EvidenceSpan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_document_id: str
    source_unit_ids: list[str] = Field(default_factory=list)
    physical_page_start: int | None = None
    physical_page_end: int | None = None
    printed_page_start: str | int | None = None
    printed_page_end: str | int | None = None
    character_start: int | None = Field(default=None, ge=0)
    character_end: int | None = Field(default=None, ge=0)


class MetadataMemoryBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    binding_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    record_id: str
    scope_id: str | None = None
    record_revision: int | None = Field(default=None, ge=1)
    source_document_id: str | None = None
    field_id: str
    field_name: str | None = None
    schema_id: str | None = None
    schema_version: str | None = None
    decision_kind: DecisionKind
    value: Any = None
    evidence: list[EvidenceSpan] = Field(default_factory=list)
    visibility: Literal["corpus", "owner"] = "corpus"
    owner: str | None = None
    created_at: str = Field(default_factory=_now)

    @classmethod
    def absence(cls, **kwargs: Any) -> MetadataMemoryBinding:
        return cls(decision_kind="absence", value=None, **kwargs)

    @classmethod
    def correction(cls, *, rejected_value: Any = None, **kwargs: Any) -> MetadataMemoryBinding:
        payload = dict(kwargs)
        payload["value"] = {"accepted": payload.get("value"), "rejected": rejected_value}
        return cls(decision_kind="correction", **payload)


class GeneratedClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claim_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    run_id: str | None = None
    response_record_id: str | None = None
    owner: str | None = None
    claim_text: str = Field(min_length=1)
    answer_start: int | None = Field(default=None, ge=0)
    answer_end: int | None = Field(default=None, ge=0)
    validation_status: Literal["unvalidated", "validated", "rejected", "unresolved"] = "unvalidated"
    validated_by: str | None = None
    validated_at: str | None = None
    created_at: str = Field(default_factory=_now)


class SupportBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    support_binding_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    claim_id: str
    owner: str | None = None
    record_id: str
    record_revision: int | None = Field(default=None, ge=1)
    source_document_id: str | None = None
    source_spans: list[EvidenceSpan] = Field(default_factory=list)
    relation: SupportRelation
    citation: dict[str, Any] | None = None
    validation_status: Literal["unvalidated", "validated", "stale", "rejected", "unresolved"] = "unvalidated"
    created_at: str = Field(default_factory=_now)


def persist_record_decision(
    *,
    record: dict[str, Any],
    schema: Any,
    field_name: str,
    value: Any,
    decision_kind: DecisionKind = "value",
    owner: str | None = None,
    rejected_value: Any = None,
    scope_id: str | None = None,
) -> MetadataMemoryBinding:
    """Create a binding from the canonical record's reviewed evidence."""
    legacy_evidence = copy.deepcopy(record.get("metadata_evidence") or {})
    migrate_record_assertions(record, schema)
    spans: list[EvidenceSpan] = []
    evidence = record.get("metadata_evidence") or {}
    field_evidence = evidence.get(field_name) if isinstance(evidence, dict) else None
    if not isinstance(field_evidence, dict) and isinstance(legacy_evidence, dict):
        field_evidence = legacy_evidence.get(field_name)
    if not isinstance(field_evidence, dict):
        assertion = current_assertion_by_name(record, field_name)
        if assertion and assertion.evidence:
            candidate = assertion.evidence[0]
            field_evidence = candidate if isinstance(candidate, dict) else None
    block_ids = field_evidence.get("block_ids") if isinstance(field_evidence, dict) else []
    source_document_id = str(
        (field_evidence.get("source_document_id") if isinstance(field_evidence, dict) else None)
        or record.get("source_document_id")
        or record.get("source_asset_id")
        or ""
    ).strip()
    normalized_block_ids = [str(item) for item in block_ids if str(item).strip()]
    if normalized_block_ids and source_document_id:
        # Evidence may have been recorded through an older block-id shape. Resolve
        # every identifier we can onto canonical source spans, but retain unmatched
        # ids below instead of dropping them: later revision-aware validation must
        # be able to mark that binding stale rather than silently losing provenance.
        wanted = set(normalized_block_ids)
        matched: set[str] = set()
        for source_span in record.get("source_spans") or []:
            if not isinstance(source_span, dict):
                continue
            span_ids = {
                str(source_span.get(key) or "").strip()
                for key in ("source_unit_id", "block_id")
                if str(source_span.get(key) or "").strip()
            }
            span_ids.update(
                str(item).strip()
                for item in source_span.get("source_unit_ids") or []
                if str(item).strip()
            )
            evidence_ids = sorted(span_ids & wanted)
            if not evidence_ids:
                continue
            matched.update(evidence_ids)
            physical_page = _optional_int(
                source_span.get("pdf_page") or source_span.get("page")
            )
            printed_page = source_span.get("printed_page_label")
            spans.append(
                EvidenceSpan(
                    source_document_id=str(
                        source_span.get("source_document_id") or source_document_id
                    ),
                    source_unit_ids=evidence_ids,
                    physical_page_start=physical_page,
                    physical_page_end=physical_page,
                    printed_page_start=printed_page,
                    printed_page_end=printed_page,
                    character_start=_optional_int(
                        _legacy_offset(source_span.get("char_start"), source_span.get("start"))
                    ),
                    character_end=_optional_int(
                        _legacy_offset(source_span.get("char_end"), source_span.get("end"))
                    ),
                )
            )
        unmatched = [block_id for block_id in normalized_block_ids if block_id not in matched]
        if unmatched:
            spans.append(
                EvidenceSpan(
                    source_document_id=source_document_id,
                    source_unit_ids=unmatched,
                )
            )
    if decision_kind == "correction":
        # Keep the rejected proposal as a hard-negative precedent alongside the
        # reviewer-accepted value; downstream retrieval must never flatten the two.
        value = {"accepted": value, "rejected": rejected_value}
    field_id = field_identity(field_name, schema)
    binding = MetadataMemoryBinding(
        record_id=str(record.get("record_id") or ""),
        scope_id=str(scope_id or "") or None,
        record_revision=int(record.get("record_revision") or 1),
        source_document_id=source_document_id or None,
        field_id=field_id,
        field_name=field_name,
        schema_id=str(getattr(schema, "id", "") or "") or None,
        schema_version=str(getattr(schema, "schema_version", "") or "") or None,
        decision_kind=decision_kind,
        value=value,
        evidence=spans,
        visibility="owner" if owner else "corpus",
        owner=owner,
    )
    return persist_metadata_decision(binding)


def persist_metadata_decision(binding: MetadataMemoryBinding) -> MetadataMemoryBinding:
    """Persist one reviewed decision and enqueue rebuildable projections."""
    if binding.decision_kind == "absence" and binding.value is not None:
        raise ValueError("An explicit absence cannot carry a value.")
    system_store.put_memory_binding(binding.model_dump(mode="json"), enqueue_projection=True)
    return binding


def persist_generated_claim(claim: GeneratedClaim) -> GeneratedClaim:
    system_store.put_generated_claim(claim.model_dump(mode="json"))
    return claim


def persist_support_binding(binding: SupportBinding) -> SupportBinding:
    system_store.put_claim_support_binding(binding.model_dump(mode="json"))
    return binding


def resolve_support_binding(
    binding: SupportBinding,
    resolver: Callable[[str], dict[str, Any] | None],
) -> SupportBinding:
    """Re-resolve a support binding against current canonical corpus state.

    A missing record, revision mismatch, source mismatch, or failed exact quote
    check is represented as stale/unresolved rather than silently reused.
    """
    record = resolver(binding.record_id)
    if not record:
        return binding.model_copy(update={"validation_status": "stale"})
    current_revision = int(record.get("record_revision") or 1)
    if binding.record_revision is not None and current_revision != binding.record_revision:
        return binding.model_copy(update={"validation_status": "stale"})
    if binding.source_document_id and str(record.get("source_document_id") or "") != binding.source_document_id:
        return binding.model_copy(update={"validation_status": "stale"})
    spans = [span.model_dump(mode="json") for span in binding.source_spans]
    if spans:
        known: set[str] = {
            str(value) for value in record.get("source_block_ids") or [] if str(value).strip()
        }
        for item in record.get("source_spans") or []:
            if not isinstance(item, dict):
                continue
            known.update(str(value) for value in item.get("source_unit_ids") or [] if str(value).strip())
            for key in ("source_unit_id", "block_id"):
                value = str(item.get(key) or "").strip()
                if value:
                    known.add(value)
        requested = {unit for span in spans for unit in span.get("source_unit_ids", [])}
        if requested and not requested.issubset(known):
            return binding.model_copy(update={"validation_status": "stale"})
    return binding.model_copy(update={"validation_status": "validated"})


def semantic_identity(value: Any) -> str:
    """Stable digest for projection de-duplication, never an authority key."""
    return hashlib.sha256(
        repr(copy.deepcopy(value)).encode("utf-8", errors="replace")
    ).hexdigest()
