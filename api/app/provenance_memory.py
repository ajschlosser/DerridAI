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
import re
import unicodedata
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .field_assertions import (
    current_assertion_by_name,
    field_identity,
    migrate_record_assertions,
)
from .locator_contract import (
    AMBIGUOUS,
    classify_span,
    declared_locator_kind,
    locator_fields,
)
from .record_revision import declared_record_revision_or_none
from .system_store import system_store

DecisionKind = Literal["value", "absence", "correction"]
SupportRelation = Literal["supports", "contrasts", "qualifies", "quotes", "attribution"]

# Source-resolution outcomes of the single evidence-admission policy
# (cELF remediation R21). One policy governs every path that admits evidence:
# external workspace input, ordinary retrieval, administrator selections,
# pinned choices and recovery.
SOURCE_RESOLVED = "resolved"
SOURCE_ADVISORY = "advisory"
SOURCE_MISSING_IDENTITY = "missing_record_identity"

# Quotation verification (cELF remediation R25).
#
# A quotation result is explicit: unchecked (nothing was compared and the
# reason is disclosed), matched (the quoted wording was found at the bound
# source address), failed (the comparison ran and the wording did not match —
# never promoted), or indeterminate (the check could not run to completion —
# e.g. the source text is not locatable, or the Record declares its text is a
# translation, so exact verification against the original wording is
# impossible).
#
# The normalization policy declares exactly what comparison is authorized to
# relax: Unicode NFC and whitespace folding only. Case, punctuation, negation
# and wording are never normalized away — a dropped negation or reversed
# wording stays a failure.
QUOTATION_NORMALIZATION_POLICY = "quotation-normalization-v1"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def resolve_evidence_source(record: Any) -> dict[str, Any]:
    """The single source-resolution policy applied at every evidence-admission path.

    An evidentiary selection must resolve to exactly one source document
    (EVID-001). A Record identity without a source document stays clearly
    advisory — it may remain visible as unsourced material but can never
    validate as sourced support. A record without any identity cannot
    establish a source at all: direct spans without a Record are unsupported
    and are refused explicitly rather than silently admitted or dropped.

    Returns ``record_id``, ``source_document_id`` (the Record's document, or
    its source asset where no document is declared), ``record_revision``
    (absent stays absent — never substituted), and ``status``:
    ``resolved`` (identity plus one source document), ``advisory`` (identity
    without a source document) or ``missing_record_identity``.
    """
    if not isinstance(record, dict):
        return {
            "status": SOURCE_MISSING_IDENTITY,
            "record_id": None,
            "source_document_id": None,
            "record_revision": None,
        }
    record_id = str(record.get("record_id") or "").strip()
    source_document_id = str(
        record.get("source_document_id") or record.get("source_asset_id") or ""
    ).strip()
    raw_revision = record.get("record_revision")
    try:
        record_revision = int(raw_revision) if raw_revision is not None else None
    except (TypeError, ValueError):
        record_revision = None
    if not record_id:
        status = SOURCE_MISSING_IDENTITY
    elif source_document_id:
        status = SOURCE_RESOLVED
    else:
        status = SOURCE_ADVISORY
    return {
        "status": status,
        "record_id": record_id or None,
        "source_document_id": source_document_id or None,
        "record_revision": record_revision,
    }


class EvidenceSpan(BaseModel):
    """One source span bound as evidence, located by its own coordinate system.

    The locator contract (see ``locator_contract``) keeps the axes
    separate: audio evidence carries ``time_start``/``time_end`` in
    seconds with the source fractions intact and never character
    positions; character offsets, physical pages and printed labels are
    carried under their own keys. A span whose historical generic offsets
    cannot be trusted carries no coordinates at all and instead names the
    review marker, so a fabricated position is never invented downstream.
    """

    model_config = ConfigDict(extra="forbid")
    source_document_id: str
    source_unit_ids: list[str] = Field(default_factory=list)
    locator_kind: str | None = None
    physical_page_start: int | None = None
    physical_page_end: int | None = None
    printed_page_start: str | int | None = None
    printed_page_end: str | int | None = None
    character_start: int | None = Field(default=None, ge=0)
    character_end: int | None = Field(default=None, ge=0)
    time_start: float | None = Field(default=None, ge=0)
    time_end: float | None = Field(default=None, ge=0)
    locator_review: str | None = None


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
    """One generated claim, with everything needed to reconstruct how it was extracted.

    Beyond the claim text and its offsets, the claim persists the extraction
    contract that produced it (cELF remediation R23): the generation identity
    (run, response, provider, model, attempt — D23 records immutable model
    identity when available), the claim granularity, the text basis the
    offsets name (D15 prefers raw-answer offsets; a rendered fallback is
    declared as such and its offsets are never presented as raw-answer
    positions), the marker grammar version, and the extraction contract
    version. A claim whose offsets could not be recovered carries ``None``
    offsets rather than an invented position.
    """

    model_config = ConfigDict(extra="forbid")
    claim_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    run_id: str | None = None
    response_record_id: str | None = None
    owner: str | None = None
    claim_text: str = Field(min_length=1)
    answer_start: int | None = Field(default=None, ge=0)
    answer_end: int | None = Field(default=None, ge=0)
    granularity: str = "sentence"
    text_basis: Literal["raw_answer", "rendered_fallback"] = "raw_answer"
    marker_grammar_version: str | None = None
    extraction_contract: str | None = None
    generation_provider: str | None = None
    generation_model: str | None = None
    generation_attempt: int | None = Field(default=None, ge=1)
    validation_status: Literal["unvalidated", "validated", "rejected", "unresolved"] = "unvalidated"
    validated_by: str | None = None
    validated_at: str | None = None
    validation_history: list[dict[str, Any]] = Field(default_factory=list)
    created_at: str = Field(default_factory=_now)


class PublicationRowReference(BaseModel):
    """A verifiable immutable publication-row reference (cELF remediation R02, D16).

    A mutable revision pin names a Record state that later edits move. This
    reference instead names one exact row of one retained publication, using
    the durable identities a publication keeps for itself (R15): the corpus
    the build belongs to, the publication itself, its version, and the row's
    Record identity and revision inside it. Historical support resolved
    through this reference points at the exact retained bytes of that
    publication; when those bytes cannot be produced, the support stays
    visibly unresolved rather than being re-bound to a newer state.
    """

    model_config = ConfigDict(extra="forbid")
    corpus_id: str
    publication_id: str
    publication_version: int | None = Field(default=None, ge=1)
    record_id: str
    record_revision: int | None = Field(default=None, ge=1)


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
    # Why this relation was recorded (cELF remediation R23): the declared
    # marker grammar's default for a plain citation marker. The existence of
    # a marker records the generator's intent, never validation — whether the
    # evidence actually supports the claim is a separate resolver and human
    # question.
    relation_basis: str | None = None
    citation: dict[str, Any] | None = None
    # An immutable publication-row reference, when the bound evidence was
    # taken from a retained publication row. It complements the mutable
    # revision pin; neither side substitutes for the other.
    publication_reference: PublicationRowReference | None = None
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
            # The locator contract decides which coordinate system the span
            # speaks: audio seconds stay seconds (fractions and all), character
            # offsets stay characters, and a historical generic pair that no
            # marker resolves is surfaced for review instead of being consumed
            # as a position (R08).
            spans.append(
                EvidenceSpan(
                    source_document_id=str(
                        source_span.get("source_document_id") or source_document_id
                    ),
                    source_unit_ids=evidence_ids,
                    **locator_fields(source_span),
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
        record_revision=declared_record_revision_or_none(record, operation="recording the reviewer decision"),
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


def persist_claim_provenance_group(
    claims: Sequence[GeneratedClaim],
    bindings: Sequence[SupportBinding],
) -> None:
    """Persist generated claims and their support bindings atomically (cELF remediation R23).

    A claim and the bindings that attach to it are one scholarly fact: a
    claim row without its bindings — or a binding whose claim row never
    committed — misrepresents what the generation asserted. The whole group
    therefore writes in a single database transaction. If any write fails,
    the transaction rolls back and no partial claim or binding row survives;
    the caller sees the failure and can report it without reconstructing
    half-persisted provenance.
    """
    claim_rows = [claim.model_dump(mode="json") for claim in claims]
    binding_rows = [binding.model_dump(mode="json") for binding in bindings]
    if not claim_rows and not binding_rows:
        return
    system_store.put_claim_provenance_group(claim_rows, binding_rows)


def _record_document(record: dict[str, Any]) -> str:
    """The source document a Record resolves to, through the shared policy."""
    return str(resolve_evidence_source(record).get("source_document_id") or "")


def _spans_confirm(binding: SupportBinding, record: dict[str, Any]) -> bool:
    """Whether the Record's source spans confirm every span the binding carries.

    Two rules apply (cELF remediation R08/R21). A bound unit must still be a
    source unit of the Record, and a bound locator must agree with the
    coordinate system of the source span it names: a binding that claims a
    different axis than the Record carries — or claims coordinates for a
    span whose historical offsets are ambiguous — cannot be confirmed. A
    span whose own document contradicts the binding's source pin is a
    conflict, never a silent relabelling: it stays visible instead of
    validating a copied parent identity.
    """
    spans = [span.model_dump(mode="json") for span in binding.source_spans]
    if not spans:
        return True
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
        return False
    record_kinds: dict[str, set[str | None]] = {}
    for item in record.get("source_spans") or []:
        if not isinstance(item, dict):
            continue
        kind = classify_span(item)
        ids = {
            str(item.get(key) or "").strip()
            for key in ("source_unit_id", "block_id")
            if str(item.get(key) or "").strip()
        }
        ids.update(
            str(value).strip()
            for value in item.get("source_unit_ids") or []
            if str(value).strip()
        )
        for unit in ids:
            record_kinds.setdefault(unit, set()).add(kind)
    for span in spans:
        span_document = str(span.get("source_document_id") or "").strip()
        if binding.source_document_id and span_document and span_document != binding.source_document_id:
            return False
        span_kind = declared_locator_kind(span)
        if span_kind is None:
            # An identity-only locator claims no coordinate system.
            continue
        for unit in span.get("source_unit_ids") or []:
            kinds = record_kinds.get(str(unit))
            if not kinds:
                continue
            if None in kinds or AMBIGUOUS in kinds or span_kind not in kinds:
                return False
    return True


def resolve_support_binding(
    binding: SupportBinding,
    resolver: Callable[[str], dict[str, Any] | None],
) -> SupportBinding:
    """Re-resolve a support binding against current canonical corpus state.

    The resolver answers exactly what this function checks, and nothing more:
    whether the bound Record still exists, whether the pinned revision is the
    current one, whether the Record still resolves to the pinned source
    document, and whether the bound spans still agree with the Record's
    source spans under the locator contract. A missing record, a revision
    mismatch, a source mismatch or a span conflict is represented as
    stale/unresolved rather than silently reused.

    This resolver does not check quoted wording: quotation verification is a
    separate, explicit result (see ``verify_claim_quotations``, cELF
    remediation R25) so that "the locator resolves" and "the words match"
    stay distinct questions. The single-source rule (cELF remediation R21,
    D12/EVID-001) applies on both sides: a binding that names no source
    document cannot establish the one source evidence must resolve to, so it
    stays unresolved; a Record that resolves to no source document cannot
    confirm a source pin. An absent revision pin stays distinct from an
    explicit first revision and is never substituted.
    """
    record = resolver(binding.record_id)
    if not record:
        return binding.model_copy(update={"validation_status": "stale"})
    raw_revision = record.get("record_revision")
    try:
        current_revision = int(raw_revision) if raw_revision is not None else None
    except (TypeError, ValueError):
        current_revision = None
    if binding.record_revision is None:
        # An absent pin cannot prove which revision was bound. It stays
        # unresolved rather than silently matching a substituted revision.
        return binding.model_copy(update={"validation_status": "unresolved"})
    if current_revision is None or current_revision != binding.record_revision:
        # A record without a revision cannot confirm the pin, and a different
        # revision means the cited state is no longer current.
        return binding.model_copy(update={"validation_status": "stale"})
    if binding.source_document_id is None:
        # Without a source pin the binding cannot establish which source
        # document the evidence belongs to. Matching a document is not a
        # unique authorized match, so it stays unresolved (R21).
        return binding.model_copy(update={"validation_status": "unresolved"})
    if _record_document(record) != binding.source_document_id:
        # The Record resolves to a different source document (or to none):
        # the pinned source is not confirmed.
        return binding.model_copy(update={"validation_status": "stale"})
    if not _spans_confirm(binding, record):
        return binding.model_copy(update={"validation_status": "stale"})
    return binding.model_copy(update={"validation_status": "validated"})


def resolve_support_binding_candidates(
    binding: SupportBinding,
    candidates: Sequence[dict[str, Any] | None],
) -> SupportBinding:
    """Resolve a binding against a candidate set under the unique-match rule.

    One Record key can name more than one Record when legacy or foreign data
    reuses an identifier under two source documents. Only a unique candidate
    that satisfies the binding's identity may validate; two conflicting
    candidates under one key stay visibly unresolved rather than the first
    match winning silently (R01/R21).
    """
    matching = [
        candidate
        for candidate in candidates
        if isinstance(candidate, dict)
        and str(candidate.get("record_id") or "") == str(binding.record_id)
    ]
    if binding.source_document_id:
        narrowed = [
            candidate
            for candidate in matching
            if _record_document(candidate) == binding.source_document_id
        ]
    else:
        narrowed = matching
    if len(narrowed) > 1:
        return binding.model_copy(update={"validation_status": "unresolved"})
    if not narrowed:
        return binding.model_copy(update={"validation_status": "stale"})
    return resolve_support_binding(binding, lambda _requested: narrowed[0])


def resolve_historical_support_binding(
    binding: SupportBinding,
    reference_reader: Callable[[PublicationRowReference], dict[str, Any] | None],
) -> SupportBinding:
    """Resolve historical support to the exact retained bytes of one publication row.

    The reference reader is the caller's access to a retained publication: it
    must return exactly the row the immutable reference names — verified
    intact against the publication's retained manifest digests — or ``None``.
    This resolver never falls back to current state: a binding without an
    immutable reference, a reference that disagrees with the binding's own
    pin, or a row that cannot be produced all stay visibly unresolved
    (cELF remediation R02: resolve to the exact retained bytes or label it
    unresolved; a current lookup must never silently substitute a revision).
    """
    reference = binding.publication_reference
    if reference is None:
        return binding.model_copy(update={"validation_status": "unresolved"})
    if str(reference.record_id) != str(binding.record_id):
        return binding.model_copy(update={"validation_status": "unresolved"})
    if (
        binding.record_revision is not None
        and reference.record_revision is not None
        and binding.record_revision != reference.record_revision
    ):
        # The mutable pin and the immutable reference name different states.
        # Neither is reinterpreted; the disagreement stays visible.
        return binding.model_copy(update={"validation_status": "unresolved"})
    try:
        row = reference_reader(reference)
    except Exception:  # noqa: BLE001 - an unresolvable reference stays unresolved, never substituted
        row = None
    if not isinstance(row, dict):
        return binding.model_copy(update={"validation_status": "unresolved"})
    if str(row.get("record_id") or "") != str(reference.record_id):
        return binding.model_copy(update={"validation_status": "unresolved"})
    row_revision = row.get("record_revision")
    try:
        row_revision_value = int(row_revision) if row_revision is not None else None
    except (TypeError, ValueError):
        row_revision_value = None
    if reference.record_revision is not None and row_revision_value != reference.record_revision:
        # The retained row is not the row the reference names: the exact
        # bytes were not produced.
        return binding.model_copy(update={"validation_status": "unresolved"})
    if binding.source_document_id and _record_document(row) != binding.source_document_id:
        return binding.model_copy(update={"validation_status": "stale"})
    if not _spans_confirm(binding, row):
        return binding.model_copy(update={"validation_status": "stale"})
    return binding.model_copy(update={"validation_status": "validated"})


class QuotationSegmentCheck(BaseModel):
    """One quoted segment of a claim, checked against the bound source address.

    Ranges name positions in the claim text (``claim_start``/``claim_end``)
    and in the source text the binding resolves to
    (``source_start``/``source_end``); a segment whose source region could
    not be located carries ``None`` source ranges rather than an invented
    position.
    """

    model_config = ConfigDict(extra="forbid")
    claim_start: int = Field(ge=0)
    claim_end: int = Field(ge=0)
    source_start: int | None = Field(default=None, ge=0)
    source_end: int | None = Field(default=None, ge=0)
    result: Literal["matched", "failed", "indeterminate"]
    reason: str | None = None


class QuotationVerification(BaseModel):
    """The explicit quotation result for one claim binding (cELF remediation R25).

    ``status`` is one of:

    * ``unchecked`` — no comparison ran (the claim quotes nothing, or the
      source text was not available); the ``reason`` discloses why. An
      unchecked quotation is never presented as verified.
    * ``matched`` — every quoted segment was found in the bound source text
      under the declared normalization policy. Only a matched, eligible
      check may be shown as verified.
    * ``failed`` — the comparison ran and at least one quoted segment did
      not match (reversed wording, dropped negation, altered punctuation).
      A failure is never promoted and blocks silent support.
    * ``indeterminate`` — the check could not run to completion: the source
      text region is not locatable, or the Record declares its text is a
      translation, so exact verification against the original wording is
      impossible. Disclosed, never silently treated as a match.

    ``source_revision`` names the Record revision the check ran against (an
    absent revision stays absent); a changed revision triggers re-resolution
    and a fresh check.
    """

    model_config = ConfigDict(extra="forbid")
    status: Literal["unchecked", "matched", "failed", "indeterminate"]
    normalization_policy: str = QUOTATION_NORMALIZATION_POLICY
    source_revision: int | None = Field(default=None, ge=1)
    reason: str | None = None
    segments: list[QuotationSegmentCheck] = Field(default_factory=list)
    checked_at: str | None = None


# Quoted segments use paired quotation marks: curly double quotes, French
# guillemets, or straight double quotes. Single quotes are nested-quotation
# territory and are never treated as a quotation boundary.
_QUOTED_SEGMENT_PATTERNS = (
    re.compile(r"“[^”]{2,}”"),
    re.compile(r"«[^»]{2,}»"),
    re.compile(r'"[^"]{2,}"'),
)

# Translation methods whose declared text is not the author's original wording.
_TRANSLATED_METHODS = frozenset({"human_translation", "machine_translation", "translated"})


def _normalize_quotation_text(value: str) -> str:
    """The declared normalization policy: NFC plus whitespace folding, nothing else.

    Whitespace runs fold to a single space (the authorized normalization);
    case, punctuation, negation and wording are preserved exactly, so a
    reversed sentence or a dropped "not" stays a mismatch.
    """
    return unicodedata.normalize("NFC", " ".join(str(value or "").split()))


def _span_character_regions(
    binding: SupportBinding,
    text: str,
) -> list[tuple[int, int]] | None:
    """Character regions of the binding's spans within the record text.

    Returns ``None`` when the text region cannot be located: a span with no
    character offsets (a time span, an identity-only span with ambiguous
    offsets, or a span whose historical offsets never resolved) does not give
    a locatable region in the record text, and the contract never invents one.
    A binding with no spans at all cites the Record as a whole: the region is
    the full text.
    """
    if not binding.source_spans:
        return [(0, len(text))]
    regions: list[tuple[int, int]] = []
    for span in binding.source_spans:
        start, end = span.character_start, span.character_end
        if start is None or end is None or start < 0 or end <= start or end > len(text):
            return None
        regions.append((start, end))
    return regions


def verify_claim_quotations(
    claim_text: str,
    binding: SupportBinding,
    record: dict[str, Any] | None,
) -> QuotationVerification:
    """Check every quoted segment of ``claim_text`` against the bound source.

    The check is independent of locator resolution: the locator may resolve
    while the quoted wording fails (reversed wording at the same valid
    address), and a locator that does not resolve leaves the wording
    indeterminate. Results are explicit (R25):

    * The claim quotes nothing -> ``unchecked`` (``no_quotations``).
    * No record state is available to compare against -> ``unchecked``
      (``no_source_text``): the absent-check path is disclosed, never
      presented as a match.
    * The Record declares its text is a translation -> ``indeterminate``
      (``translation_declared``): the bound wording cannot verify the
      original.
    * The bound span's text region is not locatable -> ``indeterminate``
      (``span_text_not_locatable``).
    * Otherwise every quoted segment is compared under the declared
      normalization policy: found -> ``matched``, not found -> ``failed``.
      One failed segment makes the whole check ``failed``; a known failure
      is never promoted.
    """
    raw_revision = (record or {}).get("record_revision")
    try:
        source_revision = int(raw_revision) if raw_revision is not None else None
    except (TypeError, ValueError):
        source_revision = None

    quoted = [
        (match.start(), match.end(), match.group(0))
        for pattern in _QUOTED_SEGMENT_PATTERNS
        for match in pattern.finditer(str(claim_text or ""))
    ]
    quoted.sort(key=lambda item: item[0])
    if not quoted:
        return QuotationVerification(
            status="unchecked",
            source_revision=source_revision,
            reason="no_quotations",
            checked_at=_now(),
        )
    if not isinstance(record, dict):
        return QuotationVerification(
            status="unchecked",
            source_revision=None,
            reason="no_source_text",
            checked_at=_now(),
        )
    text = str(record.get("text") or "")
    if not text.strip():
        return QuotationVerification(
            status="unchecked",
            source_revision=source_revision,
            reason="no_source_text",
            checked_at=_now(),
        )

    from .corpus.corpus_models import translation_disclosure

    disclosure = translation_disclosure(record)
    if str(disclosure.get("method") or "") in _TRANSLATED_METHODS:
        return QuotationVerification(
            status="indeterminate",
            source_revision=source_revision,
            reason="translation_declared",
            checked_at=_now(),
        )

    regions = _span_character_regions(binding, text)
    if regions is None:
        return QuotationVerification(
            status="indeterminate",
            source_revision=source_revision,
            reason="span_text_not_locatable",
            checked_at=_now(),
        )
    region_texts = [
        (start, end, _normalize_quotation_text(text[start:end]))
        for start, end in regions
    ]
    joined_text = _normalize_quotation_text(" ".join(value for _, _, value in region_texts))

    segments: list[QuotationSegmentCheck] = []
    failed = False
    indeterminate = False
    for claim_start, claim_end, raw_quote in quoted:
        content = _normalize_quotation_text(raw_quote.strip("“”«»\"").strip())
        if not content:
            indeterminate = True
            segments.append(QuotationSegmentCheck(
                claim_start=claim_start,
                claim_end=claim_end,
                result="indeterminate",
                reason="empty_quote",
            ))
            continue
        # Prefer the exact region that contains the quote, so the reported
        # source ranges name the span the wording was actually found in; a
        # quote crossing a region boundary is checked against the joined
        # regions and reports the joined range.
        hit = next(
            ((start, end) for start, end, value in region_texts if content in value),
            None,
        )
        if hit is not None:
            segments.append(QuotationSegmentCheck(
                claim_start=claim_start,
                claim_end=claim_end,
                source_start=hit[0],
                source_end=hit[1],
                result="matched",
            ))
            continue
        if content in joined_text:
            segments.append(QuotationSegmentCheck(
                claim_start=claim_start,
                claim_end=claim_end,
                source_start=regions[0][0],
                source_end=regions[-1][1],
                result="matched",
            ))
            continue
        failed = True
        segments.append(QuotationSegmentCheck(
            claim_start=claim_start,
            claim_end=claim_end,
            source_start=regions[0][0],
            source_end=regions[-1][1],
            result="failed",
            reason="quoted_wording_not_found_at_bound_source",
        ))
    if failed:
        status: Literal["unchecked", "matched", "failed", "indeterminate"] = "failed"
    elif indeterminate:
        status = "indeterminate"
    else:
        status = "matched"
    return QuotationVerification(
        status=status,
        source_revision=source_revision,
        checked_at=_now(),
        segments=segments,
    )


def semantic_identity(value: Any) -> str:
    """Stable digest for projection de-duplication, never an authority key."""
    return hashlib.sha256(
        repr(copy.deepcopy(value)).encode("utf-8", errors="replace")
    ).hexdigest()
