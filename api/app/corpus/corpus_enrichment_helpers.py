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

"""Pure enrichment/editorial helpers: semantic atoms, family states, human touch, snapshot merge.

Deterministic record-level and build-level bookkeeping for the metadata-enrichment
pipeline, independent of repository state or an active LLM session. Moved verbatim
out of PdfCorpusBuildManager (extracted during the 0.70 decomposition).
"""

from __future__ import annotations

import json
import re
from typing import Any

from ..field_assertions import (
    current_assertion_by_name,
    current_assertions,
    migrate_record_assertions,
    project_record_assertions,
    store_assertion,
)
from ..record_revision import declared_record_revision
from .corpus_metadata import MANIFEST_INHERITED_FIELDS
from .corpus_record_quality import iso_now
from .corpus_review_state import _effective_disposition


def _semantic_atoms(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Reconstruct stable semantic atoms from noisy PDF layout blocks.

    PyMuPDF blocks are provenance units, not reliable discourse units. Many
    PDFs emit one block per visual line. We conservatively join adjacent tiny
    body blocks on the same physical page while preserving the last original
    block ID as the transition anchor and retaining every source block ID.
    """
    atoms: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []

    def flush() -> None:
        nonlocal pending
        if not pending:
            return
        last = pending[-1]
        text_parts = [str(item.get("text") or "").strip() for item in pending if str(item.get("text") or "").strip()]
        atom = dict(last)
        atom["text"] = " ".join(text_parts)
        atom["source_block_ids"] = [str(item.get("block_id") or "") for item in pending]
        atom["atom_first_block_id"] = str(pending[0].get("block_id") or "")
        atom["atom_last_block_id"] = str(last.get("block_id") or "")
        # Keep the last real source block ID so a boundary remains directly
        # applicable to deterministic record construction.
        atom["block_id"] = str(last.get("block_id") or "")
        atoms.append(atom)
        pending = []

    for block in blocks:
        text = str(block.get("text") or "").strip()
        if not text:
            continue
        block_type = str(block.get("type") or "body")
        if block_type not in {"body", "paragraph", "text"}:
            flush()
            atom = dict(block)
            atom["source_block_ids"] = [str(block.get("block_id") or "")]
            atom["atom_first_block_id"] = atom["atom_last_block_id"] = str(block.get("block_id") or "")
            atoms.append(atom)
            continue
        if not pending:
            pending = [block]
            continue
        prev = pending[-1]
        same_page = int(prev.get("page") or 0) == int(block.get("page") or 0)
        same_layout = (
            str(prev.get("document_thread") or "") == str(block.get("document_thread") or "")
            and str(prev.get("layout_region_id") or "") == str(block.get("layout_region_id") or "")
            and str(prev.get("layout_flow") or "") == str(block.get("layout_flow") or "")
        )
        pending_chars = sum(len(str(item.get("text") or "")) for item in pending)
        prev_text = str(prev.get("text") or "").rstrip()
        # Join line-like fragments, but stop at likely paragraph endings,
        # headings, quotations, list starts, a thread change, or a healthy paragraph size.
        likely_continuation = (
            same_page
            and same_layout
            and pending_chars < 1400
            and (len(prev_text) < 180 or not re.search(r'[.!?][”"\']?$', prev_text))
            and not re.match(r'^\s*(?:[-•*]|\d+[.)])\s+', text)
            and not (len(text) < 90 and text.isupper())
        )
        if likely_continuation:
            pending.append(block)
        else:
            flush()
            pending = [block]
    flush()
    return atoms


def _metadata_family_states(rows: list[dict[str, Any]]) -> list[str]:
    metadata_families = ("discourse", "quotation", "indexing")
    states: list[str] = []
    for row in rows:
        row_status = row.get("metadata_stage_status") if isinstance(row.get("metadata_stage_status"), dict) else {}
        enrichment_state = str(row.get("metadata_enrichment_state") or "").strip().casefold()
        for family in metadata_families:
            # Family telemetry describes execution, not whether scholarly metadata
            # is already schema-complete from deterministic or inherited values.
            fallback = "complete" if enrichment_state == "complete" else "queued"
            states.append(str(row_status.get(family) or fallback))
    return states


def _mark_human_touch(record: dict[str, Any], fields: list[str] | set[str] | tuple[str, ...]) -> None:
    touched = [str(value) for value in (record.get("human_touched_fields") or []) if str(value)]
    for field in fields:
        field_name = str(field)
        if field_name and field_name not in touched:
            touched.append(field_name)
    record["human_touched_fields"] = touched
    record["human_touched_at"] = iso_now()
    record["human_touched_revision"] = declared_record_revision(record, operation="the human-review edit") + 1
    activity = dict(record.get("activity") or {})
    activity["human_review_count"] = int(activity.get("human_review_count") or 0) + 1
    activity["last_human_reviewed_at"] = record["human_touched_at"]
    record["activity"] = activity


def _editorial_tokens(value: str) -> set[str]:
    stop = {"the", "and", "for", "that", "this", "with", "from", "into", "dans", "les", "des", "une", "pour", "que", "qui", "sur", "est", "pas", "aux"}
    return {
        token for token in re.findall(r"[\wÀ-ÖØ-öø-ÿ]{3,}", str(value or "").casefold(), flags=re.UNICODE)
        if token not in stop
    }


def _merge_enrichment_snapshot(live: dict[str, Any], worker: dict[str, Any], allowed_fields: set[str] | None = None) -> dict[str, Any]:
    """Merge automatic enrichment without overwriting human-owned assertions."""
    migrate_record_assertions(live)
    migrate_record_assertions(worker)
    merged = json.loads(json.dumps(live))
    touched_markers = set(str(v) for v in (live.get("human_touched_fields") or []))
    record_frozen_by_review = "__review__" in touched_markers
    # A text edit invalidates stale worker snapshots via _record_source_matches, but
    # it must not permanently freeze automatic enrichment. A fresh worker that was
    # started from the reviewed text may merge normally; human-owned assertions are
    # still protected field-by-field below. Completing record review remains the
    # explicit whole-record freeze.
    automatic_merge_blocked = record_frozen_by_review and not live.get("metadata_requeue_requested")
    merge_fields = (
        set(allowed_fields)
        if allowed_fields is not None
        else {
            str(assertion.field_name)
            for source in (live, worker)
            for assertion in current_assertions(source)
            if assertion.field_name
        }
    )
    for field in merge_fields:
        if field in MANIFEST_INHERITED_FIELDS:
            continue
        live_assertion = current_assertion_by_name(live, field)
        if live_assertion is not None and live_assertion.authority_status in {"human_confirmed", "human_override"}:
            continue
        if automatic_merge_blocked:
            continue
        worker_assertion = current_assertion_by_name(worker, field)
        if worker_assertion is not None:
            store_assertion(merged, worker_assertion)
        elif field in worker:
            merged[field] = worker[field]
    project_record_assertions(merged)
    for key in (
        "metadata_stage_status", "metadata_execution_ledger", "metadata_incomplete_fields",
        "metadata_review_fields", "metadata_needs_attention", "metadata_attention_reasons",
        "metadata_complete", "metadata_enrichment_state", "metadata_enrichment_finished",
        "semantic_classification_confidence", "attribution_confidence", "editorial_memory_used",
        "metadata_precedents_cache", "text_touchup_proposal",
    ):
        if key in worker:
            merged[key] = worker[key]
    if automatic_merge_blocked:
        status = merged.setdefault("metadata_stage_status", {})
        ledger = merged.setdefault("metadata_execution_ledger", {})
        reason = "Human completed record review before automatic enrichment settled."
        if not live.get("metadata_requeue_requested"):
            for family in ("discourse", "quotation", "indexing"):
                status[family] = "skipped"
                ledger[family] = {"state": "skipped", "finished_at": iso_now(), "error": reason}
        else:
            merged["metadata_enrichment_state"] = "queued"
            merged["metadata_complete"] = False
            merged["metadata_enrichment_finished"] = False
    return merged


_RECORD_SOURCE_KEYS = (
    "record_id", "record_revision", "text", "source_document_id", "source_asset_id",
    "source_spans", "source_block_ids", "source_unit_ids", "source_extracted_text",
)


def _record_source_matches(left: dict[str, Any], right: dict[str, Any]) -> bool:
    missing = object()
    return all(left.get(key, missing) == right.get(key, missing) for key in _RECORD_SOURCE_KEYS)


def _merge_preparation_snapshot(
    base: dict[str, Any], live: dict[str, Any], worker: dict[str, Any],
    allowed_fields: set[str],
) -> dict[str, Any]:
    """Apply preparation deltas only to unchanged documentary and field state."""
    missing = object()
    if not _record_source_matches(worker, base):
        raise ValueError("Preparation cannot change authoritative text, revision, or source bindings.")
    if not _record_source_matches(live, base):
        return json.loads(json.dumps(live))
    frozen = {"__text__", "__review__"} & set(live.get("human_touched_fields") or [])
    if frozen - set(base.get("human_touched_fields") or []):
        return json.loads(json.dumps(live))
    merged = json.loads(json.dumps(live))
    base = json.loads(json.dumps(base))
    live = json.loads(json.dumps(live))
    worker = json.loads(json.dumps(worker))
    migrate_record_assertions(base)
    migrate_record_assertions(live)
    migrate_record_assertions(worker)
    protected = {
        *_RECORD_SOURCE_KEYS, *allowed_fields, "queue_state_version",
        "field_assertions", "current_field_assertions",
        "metadata_field_status", "metadata_evidence",
        "human_touched_at", "human_touched_fields", "metadata_decisions",
        "review_disposition", "accepted", "rejected", "reviewed_at", "reviewed_by",
    }
    for key in set(base) | set(worker):
        if key in protected or worker.get(key, missing) == base.get(key, missing) or live.get(key, missing) != base.get(key, missing):
            continue
        if key in worker:
            merged[key] = json.loads(json.dumps(worker[key]))
        else:
            merged.pop(key, None)
    for field in allowed_fields:
        if frozen:
            continue
        baseline = [item.model_dump(mode="json") for item in current_assertions(base) if item.field_name == field]
        current = [item.model_dump(mode="json") for item in current_assertions(live) if item.field_name == field]
        proposals = [item for item in current_assertions(worker) if item.field_name == field]
        if current != baseline or any(item["authority_status"] in {"human_confirmed", "human_override"} for item in current):
            continue
        proposed_ids = {item.field_id for item in proposals}
        for item in baseline:
            if item["field_id"] not in proposed_ids:
                merged["current_field_assertions"].pop(item["field_id"], None)
        for assertion in proposals:
            if assertion.model_dump(mode="json") not in baseline:
                store_assertion(merged, assertion)
    project_record_assertions(merged)
    return merged


def _initial_enrichment_operation(build_id: str, records: list[dict[str, Any]], *, started_at: str | None = None) -> dict[str, Any]:
    """Describe the book-scale first pass so the review workspace can start another immediately."""
    total = len(records)
    return {
        "operation_id": f"metadata-enrichment-initial-{str(build_id)[:12]}",
        "kind": "metadata_enrichment",
        "state": "completed",
        "started_at": started_at,
        "finished_at": iso_now(),
        "records_total": total,
        "records_processed": total,
        "passes_requested": 1,
        "passes_completed": 1,
        "current_pass": 1,
        "converged": False,
        "pass_results": [{"pass": 1, "records_processed": total}],
    }


def _enrichment_pass_indices(records: list[dict[str, Any]], scope: str, record_ids: list[str] | None = None) -> list[int]:
    """Records a pass should visit. Evaluated per pass: reviewers keep working between passes."""
    indices = []
    selected = {str(value) for value in (record_ids or []) if str(value)}
    for index, record in enumerate(records):
        if selected and str(record.get("record_id") or "") not in selected:
            continue
        disposition = _effective_disposition(record)
        if disposition == "rejected" or (scope == "accepted" and disposition != "accepted") or (scope == "pending" and disposition != "pending"):
            continue
        indices.append(index)
    return indices


def _prepend_metadata_priority(build: dict[str, Any], record_id: str) -> None:
    """Put a changed record ahead of ordinary enrichment work."""
    if not record_id:
        return
    priority = [
        str(value)
        for value in build.get("metadata_priority_record_ids") or []
        if str(value) != record_id
    ]
    build["metadata_priority_record_ids"] = [record_id, *priority][-100:]
