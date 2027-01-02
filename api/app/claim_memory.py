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

"""Validated-claim memory: reviewer-validated generated claims as retrievable precedent.

SQLite (generated claims + support bindings) is authoritative. A claim enters this
memory only when a human sets its ``validation_status`` to ``validated`` and at least
one usable support binding identifies a Record. The Chroma collection is a rebuildable
projection: the claim text is the embedded document; its
metadata is the reviewer-validated support (relation, cited Record IDs/revisions) and
a snapshot of the cited Record's *current, checked* attribution assertions.

Before validation, indexing, display as current or reuse, every binding is
re-resolved against the authorized source state that is available (cELF remediation
R22): the caller's audited Record map first, then an optional ``record_resolver``.
A resolver outcome never overwrites a human decision — the decision row keeps
every historical judgment in ``validation_history`` — and a binding whose
authoritative state contradicts it (stale pin, withdrawn target, foreign source)
or whose quotation check failed never gains current eligibility. Bindings that
cannot be checked against any authoritative state stay visibly ``unverified``
rather than masquerading as current.

Retrieval is advisory. Hits are joined back to authoritative rows (a claim that is no
longer validated, or no longer visible to the caller, is dropped) and are shown as
"similar validated claims". They never create support bindings, citations or values.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from .field_assertions import current_assertions, migrate_record_assertions
from .metadata.metadata_exemplar_retrieval import (
    ChromaMetadataExemplarIndex,
    _bounded_query_text,
    _distance_similarity,
)
from .provenance_memory import (
    SupportBinding,
    resolve_support_binding,
    verify_claim_quotations,
)

COLLECTION_NAME = "derridai_validated_claims"
# 3: re-resolved support currency and quotation status ride the projection (R22/R25).
PROJECTION_VERSION = 3
DEFAULT_LIMIT = 5
DEFAULT_MIN_SIMILARITY = 0.55
# Bounds the snapshot so a wide schema cannot bloat projection metadata.
SNAPSHOT_FIELD_LIMIT = 24
VALIDATION_STATUSES = {"unvalidated", "validated", "rejected", "unresolved"}
# Stored binding statuses that remain unusable even without authoritative state
# to re-resolve against: a binding already judged stale/unresolved/rejected is
# never silently re-admitted by the absence of a check.
_SKIPPED_STORED_STATUSES = {"stale", "rejected", "unresolved"}


def semantic_snapshot(record: dict[str, Any] | None) -> dict[str, Any]:
    """Reviewed, present field values of a cited Record, keyed by field name.

    The snapshot is schema-agnostic: it does not know which fields matter for
    attribution. Only human-reviewed values are kept, because an unreviewed model
    value is not a fact about the Record that a later comparison may rely on.
    """
    if not isinstance(record, dict):
        return {}
    row = json.loads(json.dumps(record))
    migrate_record_assertions(row)
    out: dict[str, Any] = {}
    for assertion in current_assertions(row):
        name = str(assertion.field_name or assertion.field_id or "")
        if not name or assertion.value_status != "present" or assertion.authority_status == "unreviewed":
            continue
        out[name] = {
            "value": assertion.value,
            "authority": assertion.authority_status,
            "field_id": assertion.field_id,
        }
        if len(out) >= SNAPSHOT_FIELD_LIMIT:
            break
    return out


def _authority_record(
    binding: dict[str, Any],
    records: dict[str, dict[str, Any]] | None,
    record_resolver: Callable[[str], dict[str, Any] | None] | None,
) -> tuple[bool, dict[str, Any] | None]:
    """The authoritative Record state a binding can be re-resolved against.

    Returns ``(available, record)``. The caller's audited Record map wins;
    then the resolver seam (a server-owned authorized reader, when the caller
    supplies one). The two ways to get no Record are deliberately distinct:

    * ``available=False`` — no authoritative state was consulted at all (no
      map entry and no resolver, or the reader errored). An honest unknown:
      the binding is not contradicted, it simply could not be checked.
    * ``available=True, record=None`` — an authoritative reader answered that
      the Record does not exist. That is a withdrawal (cELF remediation D18):
      support bound to it is contradicted, not merely unchecked.
    """
    record_id = str(binding.get("record_id") or "")
    if records and record_id in records:
        record = records[record_id]
        if isinstance(record, dict):
            return True, record
    if record_resolver is not None:
        try:
            resolved = record_resolver(record_id)
        except Exception:  # noqa: BLE001 - an unavailable reader is an honest unknown
            return False, None
        if isinstance(resolved, dict):
            return True, resolved
        return True, None
    return False, None


def _resolve_against(model: SupportBinding, record: dict[str, Any]) -> SupportBinding:
    """Resolve a binding against an already-fetched authoritative Record.

    The Record comes from authorized state (the caller's audited map or the
    resolver seam); the resolver only compares identities, revisions and
    spans against it.
    """

    def _fetch(_requested: str) -> dict[str, Any]:
        return record

    return resolve_support_binding(model, _fetch)


def _support_outcomes(
    claim: dict[str, Any],
    bindings: list[dict[str, Any]],
    records: dict[str, dict[str, Any]] | None,
    record_resolver: Callable[[str], dict[str, Any] | None] | None,
) -> list[dict[str, Any]]:
    """Re-resolve every structurally usable binding and check its quotations.

    One outcome per binding (cELF remediation R22/R25), keeping the four
    questions distinct:

    * ``currency`` — whether the binding re-resolves against the current
      authorized state: ``current`` (resolved validated), ``stale``
      (contradicted — including a withdrawn Record), ``unresolved``
      (cannot establish — e.g. an absent pin), ``unverified`` (no
      authoritative state was consulted), or ``rejected``.
    * ``quotation_status`` — whether the quoted words match the bound source:
      ``matched``, ``failed``, ``indeterminate`` or ``unchecked``.
    * ``included`` — whether the binding appears in a memory entry's support
      list. A binding the human rejected, or one too malformed to describe,
      never is; a stored stale/rejected/unresolved judgment is never silently
      re-admitted merely because no check ran. Contradicted or unchecked
      bindings stay visible with their label instead of vanishing without a
      trace: eligibility is carried by the currency and quotation labels, not
      by erasure.

    Resolver status never touches the claim's human decision: it labels
    support here, and the decision row stays auditable on its own.
    """
    claim_id = str(claim.get("claim_id") or "")
    claim_text = str(claim.get("claim_text") or "").strip()
    outcomes: list[dict[str, Any]] = []
    for binding in bindings:
        if str(binding.get("claim_id") or "") != claim_id:
            continue
        record_id = str(binding.get("record_id") or "").strip()
        relation = str(binding.get("relation") or "").strip()
        if not record_id or not relation:
            continue
        stored = str(binding.get("validation_status") or "unvalidated")
        base = {"binding": binding, "record": None, "quotation": None}
        if stored == "rejected":
            outcomes.append({**base, "included": False, "currency": "rejected",
                             "quotation_status": "unchecked", "quotation_reason": None})
            continue
        available, record = _authority_record(binding, records, record_resolver)
        if not available:
            if stored in _SKIPPED_STORED_STATUSES:
                outcomes.append({**base, "included": False, "currency": stored,
                                 "quotation_status": "unchecked",
                                 "quotation_reason": "no_authoritative_state"})
                continue
            outcomes.append({**base, "included": True, "currency": "unverified",
                             "quotation_status": "unchecked",
                             "quotation_reason": "no_authoritative_state"})
            continue
        if record is None:
            # An authoritative reader answered that the Record no longer
            # exists: a withdrawal (cELF remediation D18). The binding is
            # contradicted, not merely unchecked — but it stays visible as
            # stale support rather than disappearing without a trace.
            outcomes.append({**base, "included": True, "currency": "stale",
                             "quotation_status": "unchecked",
                             "quotation_reason": "withdrawn_record"})
            continue
        try:
            model = SupportBinding.model_validate(binding)
            resolved = _resolve_against(model, record)
            quotation = verify_claim_quotations(claim_text, model, record)
        except Exception:  # noqa: BLE001 - malformed provenance stays visible, never validated
            outcomes.append({**base, "included": False, "currency": "unresolved",
                             "quotation_status": "unchecked",
                             "quotation_reason": "malformed_binding"})
            continue
        currency = {"validated": "current"}.get(resolved.validation_status, resolved.validation_status)
        outcomes.append({
            **base,
            "record": record,
            "included": True,
            "currency": currency,
            "quotation_status": quotation.status,
            "quotation_reason": quotation.reason,
            "quotation": quotation,
        })
    return outcomes


def derive_entry(
    claim: dict[str, Any],
    bindings: list[dict[str, Any]],
    records: dict[str, dict[str, Any]] | None = None,
    record_resolver: Callable[[str], dict[str, Any] | None] | None = None,
) -> dict[str, Any] | None:
    """Canonical memory entry for one validated claim, or None if it is not eligible.

    Support items carry their re-resolved ``currency`` and ``quotation_status``
    so no consumer can present stale or unmatched support as current (R22/R25).
    Validated-claim memory is provenance memory, not a bag of approved prose:
    a legacy or malformed claim with no usable evidence binding must never
    become retrievable precedent merely because its ``validation_status`` says
    "validated".
    """
    if str(claim.get("validation_status") or "") != "validated":
        return None
    claim_id = str(claim.get("claim_id") or "").strip()
    text = str(claim.get("claim_text") or "").strip()
    if not claim_id or not text:
        return None
    support = []
    for outcome in _support_outcomes(claim, bindings, records, record_resolver):
        if not outcome["included"]:
            continue
        binding = outcome["binding"]
        record = outcome["record"]
        citation = binding.get("citation") if isinstance(binding.get("citation"), dict) else {}
        support.append({
            "record_id": str(binding.get("record_id") or "").strip(),
            "record_revision": binding.get("record_revision"),
            "relation": str(binding.get("relation") or "").strip(),
            "source_document_id": binding.get("source_document_id"),
            # Citations were rendered by deterministic code when the claim was bound.
            "citation": {key: citation.get(key) for key in ("inline", "full") if citation.get(key)},
            # The four questions stay distinct in the data (R22/R25): currency
            # (does the binding re-resolve), quotation (do the words match),
            # the reviewer decision (on the claim row), and eligibility
            # (derived here, never stored as truth).
            "currency": outcome["currency"],
            "quotation_status": outcome["quotation_status"],
            "quotation_reason": outcome.get("quotation_reason"),
            "semantic": semantic_snapshot(record) if outcome["currency"] == "current" else {},
        })
    # Validated-claim memory is provenance memory, not a bag of approved prose.
    # A legacy or malformed claim with no usable evidence binding must never become
    # retrievable precedent merely because its validation_status says "validated".
    if not support:
        return None
    return {
        "claim_id": claim_id,
        "claim_text": text,
        "owner": claim.get("owner"),
        "run_id": claim.get("run_id"),
        "validated_by": claim.get("validated_by"),
        "validated_at": claim.get("validated_at"),
        "support": support,
    }


def _projection(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "claim_id": entry["claim_id"],
        "owner": str(entry.get("owner") or ""),
        "run_id": str(entry.get("run_id") or ""),
        "validated_by": str(entry.get("validated_by") or ""),
        "validated_at": str(entry.get("validated_at") or ""),
        "support_json": json.dumps(entry["support"], ensure_ascii=False, sort_keys=True),
        "claim_text": entry["claim_text"],
    }


class ClaimMemoryIndex(ChromaMetadataExemplarIndex):
    """Derived vector projection of validated claims (owner-scoped)."""

    SYSTEM_KIND = "validated_claims"
    SCHEMA_KEY = "derridai_claim_memory_schema"
    SCHEMA_VERSION = PROJECTION_VERSION
    DESCRIPTION = "Derived memory of reviewer-validated generated claims."
    TEXT_FIELD = "claim_text"
    FILTER_FIELDS = ["owner", "run_id"]

    def __init__(self, store: Any | None = None) -> None:
        super().__init__(store, collection_name=COLLECTION_NAME)

    def upsert(self, entry: dict[str, Any]) -> None:
        self._ensure()
        self.store.upsert_many(
            self.collection_name, [_projection(entry)], document_field="claim_text", id_field="claim_id"
        )

    def remove(self, claim_id: str) -> None:
        self._ensure().delete(ids=[str(claim_id)])

    def rebuild(self, system_store: Any) -> int:
        """Recreate the projection from authoritative validated claims."""
        collection = self._ensure()
        existing = [str(value) for value in (collection.get(include=[]).get("ids") or [])]
        if existing:
            collection.delete(ids=existing)
        entries = []
        for claim in system_store.list_generated_claims(validation_status="validated", limit=1000):
            entry = derive_entry(claim, system_store.list_claim_support_bindings(str(claim.get("claim_id") or "")))
            if entry is not None:
                entries.append(_projection(entry))
        if entries:
            self.store.upsert_many(self.collection_name, entries, document_field="claim_text", id_field="claim_id")
        return len(entries)

    def ensure_current(self, system_store: Any) -> None:
        """Rebuild when the projection was (re)created empty, e.g. after an embedding change."""
        if int(self._ensure().count()) == 0 and system_store.list_generated_claims(validation_status="validated", limit=1):
            self.rebuild(system_store)

    def similar(
        self,
        claim_text: str,
        *,
        owner: str | None,
        exclude_claim_id: str = "",
        limit: int = DEFAULT_LIMIT,
        min_similarity: float = DEFAULT_MIN_SIMILARITY,
    ) -> list[dict[str, Any]]:
        """Raw projection hits (id, similarity, metadata); callers must re-join to authority."""
        text = _bounded_query_text(str(claim_text or ""))
        if not text.strip():
            return []
        collection = self._ensure()
        count = int(collection.count())
        if not count:
            return []
        provider, model = self.store._embedding_spec(collection)
        vector = self.store.embeddings.embed_query(text, provider=provider, model=model)
        payload = collection.query(
            query_embeddings=[vector],
            n_results=min(count, max(1, int(limit)) + 1),
            where={"owner": str(owner)} if owner is not None else None,
            include=["metadatas", "distances"],
        )
        ids = (payload.get("ids") or [[]])[0]
        distances = (payload.get("distances") or [[]])[0]
        metadatas = (payload.get("metadatas") or [[]])[0]
        hits = []
        for index, claim_id in enumerate(ids):
            similarity = _distance_similarity(distances[index] if index < len(distances) else None)
            if str(claim_id) == exclude_claim_id or similarity < min_similarity:
                continue
            hits.append({"claim_id": str(claim_id), "similarity": round(similarity, 4), "metadata": metadatas[index] if index < len(metadatas) else {}})
        return hits[: int(limit)]


def similar_validated_claims(
    index: ClaimMemoryIndex,
    system_store: Any,
    claim: dict[str, Any],
    *,
    owner: str | None,
    limit: int = DEFAULT_LIMIT,
    min_similarity: float = DEFAULT_MIN_SIMILARITY,
) -> dict[str, Any]:
    """Advisory precedents for ``claim``, re-joined to authoritative validated rows."""
    started = time.monotonic()
    claim_id = str(claim.get("claim_id") or "")
    hits = index.similar(
        str(claim.get("claim_text") or ""), owner=owner, exclude_claim_id=claim_id,
        limit=limit, min_similarity=min_similarity,
    )
    items = []
    for hit in hits:
        authority = system_store.get_generated_claim(hit["claim_id"], owner=owner)
        if not authority or str(authority.get("validation_status") or "") != "validated":
            continue  # stale projection row: never surfaced
        bindings = system_store.list_claim_support_bindings(hit["claim_id"], owner=owner)
        entry = derive_entry(authority, bindings)
        if entry is None:
            continue
        stored = {}
        try:
            stored = {str(item.get("record_id")): item.get("semantic") for item in json.loads(hit["metadata"].get("support_json") or "[]")}
        except (TypeError, ValueError):
            pass
        for item in entry["support"]:
            item["semantic"] = stored.get(str(item.get("record_id"))) or {}
        items.append({**entry, "similarity": hit["similarity"], "advisory": True})
    return {"items": items, "elapsed_ms": int((time.monotonic() - started) * 1000)}


def apply_claim_validation(
    system_store: Any,
    claim: dict[str, Any],
    *,
    status: str,
    actor: str,
    owner: str | None,
    record: dict[str, Any] | None = None,
    record_resolver: Callable[[str], dict[str, Any] | None] | None = None,
    index_factory: Callable[[], ClaimMemoryIndex],
) -> dict[str, Any]:
    """Record a human audit decision on a generated claim, then update the projection.

    A claim cannot be validated without at least one usable support binding,
    and validation re-resolves every binding against the authorized source
    state that is available before the decision is written (cELF remediation
    R22): a claim whose support is contradicted by current state — a stale
    pin, a withdrawn target, a foreign source — or whose quotations all
    failed their check, gains no current eligibility and no index write. A
    resolver outcome never overwrites the human decision: bindings that
    cannot be checked stay visibly unverified, the decision row keeps every
    historical judgment in ``validation_history``, and a refused attempt
    leaves the prior judgment untouched and auditable.

    ``validated`` adds the claim to validated-claim memory; any other status
    removes it. A projection failure is reported in the result and never
    undoes or hides the audit decision.
    """
    if status not in VALIDATION_STATUSES:
        raise ValueError("status must be unvalidated, validated, rejected, or unresolved")
    # Capture the judgment being replaced BEFORE it is overwritten: an
    # auditor must still see what a reviewer decided before this decision
    # (R22: historical judgments are kept, never overwritten in place).
    previous_status = str(claim.get("validation_status") or "")
    previous_actor = claim.get("validated_by")
    previous_decided_at = claim.get("validated_at")
    claim = {
        **claim,
        "validation_status": status,
        "validated_by": None if status == "unvalidated" else actor,
        "validated_at": None if status == "unvalidated" else datetime.now(UTC).isoformat(),
    }
    records = {str(record["record_id"]): record} if isinstance(record, dict) and record.get("record_id") else {}
    bindings = system_store.list_claim_support_bindings(str(claim["claim_id"]), owner=owner)

    if status == "validated":
        outcomes = _support_outcomes(claim, bindings, records, record_resolver)
        usable = [outcome for outcome in outcomes if outcome["currency"] != "rejected"]
        if not usable:
            raise ValueError(
                "A claim requires at least one usable support binding before it can be validated."
            )
        eligible = [
            outcome for outcome in usable
            if outcome["currency"] == "current" and outcome["quotation_status"] != "failed"
        ]
        if not eligible:
            contradicted = all(
                outcome["currency"] == "stale" or outcome["quotation_status"] == "failed"
                for outcome in usable
            )
            if contradicted:
                raise ValueError(
                    "A claim cannot be validated while every support binding is contradicted "
                    "by the current source state or its quotation check failed. Re-resolve "
                    "the evidence or reopen the claim."
                )
            # Otherwise the bindings exist but none is currently resolvable
            # (no authoritative state, or pins that cannot establish currency).
            # The human decision is recorded; support stays labelled not-current
            # rather than silently gaining eligibility.

    entry = derive_entry(claim, bindings, records, record_resolver)

    # Preserve the judgment being replaced, separately from the new one: an
    # auditor must still see what a reviewer decided before this decision
    # (R22: historical judgments are kept, never overwritten in place).
    history = [
        dict(item) for item in claim.get("validation_history") or [] if isinstance(item, dict)
    ]
    if (
        previous_status
        and previous_status != status
        and previous_status != "unvalidated"
        and not any(
            item.get("status") == previous_status
            and item.get("decided_at") == previous_decided_at
            for item in history
        )
    ):
        history.append({
            "status": previous_status,
            "actor": previous_actor,
            "decided_at": previous_decided_at,
        })
    history.append({
        "status": status,
        "actor": None if status == "unvalidated" else actor,
        "decided_at": None if status == "unvalidated" else claim.get("validated_at"),
    })
    claim["validation_history"] = history[-100:]

    # The audit row is canonical and is committed before touching the rebuildable
    # vector projection. Projection failures therefore never erase a valid decision.
    system_store.put_generated_claim(claim)
    projection = {"status": "removed" if entry is None else "indexed", "error": ""}
    try:
        index = index_factory()
        if entry is not None:
            index.upsert(entry)
        else:
            index.remove(str(claim["claim_id"]))
    except Exception as exc:  # noqa: BLE001 - the projection is derived; surface, do not fail
        projection = {"status": "failed", "error": str(exc)[:300]}
    return {"claim": claim, "projection": projection}


def _revision_warning_facts(
    bound_revision: Any, record: dict[str, Any]
) -> tuple[str | None, str | None, int | None]:
    """Whether the cited Record's current revision contradicts the bound pin.

    Returns ``(warning, kind, current_revision)``. ``kind`` is ``"moved"`` when
    the Record was revised after validation, ``"undeclared"`` when it declares
    no current revision, and ``None`` when there is no warning. The structured
    pair lets consumers (the Record Review UI) render the warning in their own
    locale instead of quoting this English prose; ``current_revision`` is the
    parsed current value the prose names, or ``None`` when undeclared.

    Record Review shows validated claims next to the Record they cite. A
    claim bound to an earlier revision must say so here as explicitly as the
    resolver status does, and a Record that declares no current revision is
    a visible failure (D26), never a silent pass. A binding that recorded no
    pin at all gets no revision warning: its currency is the resolver's
    separate ``unresolved`` question, and this note must not blur the two.
    """
    try:
        bound = int(bound_revision) if bound_revision is not None else None
    except (TypeError, ValueError):
        bound = None
    if bound is None:
        return None, None, None
    raw_current = record.get("record_revision")
    try:
        current = int(raw_current) if raw_current is not None else None
    except (TypeError, ValueError):
        current = None
    if current is None:
        return (
            f"The cited Record declares no current revision; the pinned "
            f"revision {bound} cannot be confirmed current.",
            "undeclared",
            None,
        )
    if current != bound:
        return (
            f"The cited Record was revised after this claim was validated "
            f"(pinned revision {bound}, current revision {current}).",
            "moved",
            current,
        )
    return None, None, None


def _revision_warning(bound_revision: Any, record: dict[str, Any]) -> str | None:
    """The English prose half of :func:`_revision_warning_facts`."""
    return _revision_warning_facts(bound_revision, record)[0]


def validated_claims_citing(system_store: Any, record: dict[str, Any], *, limit: int = 50) -> list[dict[str, Any]]:
    """Reviewer-validated Research claims whose support cites ``record``.

    A cross-reference for Record Review, not metadata memory: each binding is
    re-resolved against the record as it is now, so support bound to an earlier
    revision is shown as stale rather than silently applied to the current text.
    The quotation check runs alongside the re-resolution (R22/R25), keeping the
    two questions distinct in the display: whether the locator resolves
    (``binding_status``) and whether the quoted words match the bound source
    (``quotation_status``). The revision warning (R29) states the revision
    contradiction itself wherever related claims are shown. None of these
    labels overwrite the reviewer decision.
    """
    record_id = str(record.get("record_id") or "")
    if not record_id:
        return []
    resolver_record = dict(record)
    if not resolver_record.get("source_document_id") and resolver_record.get("source_asset_id"):
        resolver_record["source_document_id"] = resolver_record["source_asset_id"]
    out: list[dict[str, Any]] = []
    for raw in system_store.list_claim_support_bindings_for_record(record_id, owner=None, limit=200):
        claim = system_store.get_generated_claim(str(raw.get("claim_id") or ""))
        if not claim or str(claim.get("validation_status") or "") != "validated":
            continue
        quotation_status = "unchecked"
        try:
            model = SupportBinding.model_validate(raw)
            binding = resolve_support_binding(model, lambda _requested: resolver_record)
            status = binding.validation_status
            quotation = verify_claim_quotations(
                str(claim.get("claim_text") or ""), model, resolver_record
            )
            quotation_status = quotation.status
        except Exception:  # noqa: BLE001 - malformed history stays visible as unresolved
            status = "unresolved"
        citation = raw.get("citation") if isinstance(raw.get("citation"), dict) else {}
        revision_warning, revision_warning_kind, current_record_revision = _revision_warning_facts(
            raw.get("record_revision"), resolver_record
        )
        out.append({
            "claim_id": claim.get("claim_id"),
            "claim_text": claim.get("claim_text"),
            "run_id": claim.get("run_id"),
            "validated_by": claim.get("validated_by"),
            "validated_at": claim.get("validated_at"),
            "relation": raw.get("relation"),
            "record_revision": raw.get("record_revision"),
            "citation": {key: citation.get(key) for key in ("inline", "full") if citation.get(key)},
            "binding_status": "current" if status == "validated" else status,
            "quotation_status": quotation_status,
            "revision_warning": revision_warning,
            "revision_warning_kind": revision_warning_kind,
            "current_record_revision": current_record_revision,
        })
        if len(out) >= limit:
            break
    return out
