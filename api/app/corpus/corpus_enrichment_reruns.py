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

"""Metadata enrichment reruns: retry, multi-pass rerun, and per-record enrichment worker.

Started as background operations against a build already past segmentation, these
methods orchestrate retrying, rerunning, and merging metadata enrichment passes across
records. Moved verbatim out of PdfCorpusBuildManager as a mixin (see
corpus_review_actions.py's module docstring for why a mixin, not free functions, is
the right tool when a cluster calls a dozen-plus other self.* members).
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

from ..concurrency import PROVIDER_CONCURRENCY_CEILING, bounded_as_completed
from ..config import settings
from ..enrichment_cycles import (
    CONFIDENCE_FIELDS,
    MAX_PASSES,
    resolve_conflict,
    same_value,
)
from ..enrichment_ledger import RECORD_RUN
from ..field_assertions import (
    create_model_assertion,
    current_assertion_by_name,
    migrate_record_assertions,
    project_record_assertions,
    reopen_assertion,
    reset_fields_for_evaluation,
    store_assertion,
)
from ..metadata.metadata_schema import MetadataSchema, default_schema
from ..operation_events import note_record_metadata
from ..record_revision import declared_record_revision
from .corpus_enrichment_feedback import enrichment_informational_event
from .corpus_enrichment_helpers import (
    _RECORD_SOURCE_KEYS,
    _enrichment_pass_indices,
    _merge_enrichment_snapshot,
    _prepend_metadata_priority,
    _record_source_matches,
)
from .corpus_llm_helpers import _validate_execution_budget
from .corpus_metadata import MANIFEST_INHERITED_FIELDS
from .corpus_record_quality import iso_now
from .corpus_record_restructure import record_source_unit_ids
from .corpus_review_actions import _metadata_enrichment_active
from .corpus_review_state import _sync_record_metadata_state
from .corpus_reviewer_helpers import _metadata_issue_type_for_field

# Keys the rerun commit must never merge whole: assertion containers are merged
# field-by-field, and the status/evidence maps are re-materialized from
# assertions by project_record_assertions.
_RERUN_MERGE_PRESERVED_KEYS = frozenset({
    "field_assertions", "current_field_assertions",
    "metadata_field_status", "metadata_evidence", "record_id",
})

# Operational maps keyed by metadata family. A rerun's reset and its own
# family's execution touch only the selected family's entries, while a
# concurrent rerun of a different family touches its own. Comparing one of
# these maps whole would read the other family's committed change as "the live
# row moved this map" and drop the rerun's own entries — a successful family
# would keep its previous failed status and ledger entry (external review F1
# follow-up). These maps are reconciled entry-by-entry instead, the same
# discipline the field assertions already use.
_RERUN_FAMILY_KEYED_MAPS = frozenset({
    "metadata_stage_status", "metadata_stage_results", "metadata_execution_ledger",
})

# The provider consumed the record's text and authoritative source bindings,
# not the revision bookkeeping: a concurrent revision bump alone does not make
# the result stale — the three-way merge preserves whatever else moved. A
# change to any key below means the result describes a state that no longer
# exists. Two classes of key are excluded from the raw comparison:
# - record_revision: the applied result moves it itself (see the merge).
# - source_extracted_text: a deterministic projection of the authoritative
#   source state. Concurrent writers materialize it on ordinary rows (text-edit
#   provenance, manifest patching) without any documentary move, and a
#   snapshot taken before such a write would otherwise read a key-presence
#   difference as staleness.
# source_unit_ids is excluded from the raw comparison for the same
# key-presence reason, but it is not unconsumed: the family prompts and the
# evidence check bind the record's effective source-unit ids — the canonical
# source_unit_ids-or-source_block_ids fallback. It is therefore compared
# through that fallback instead: materializing the projection onto a row that
# only carried block ids yields equivalent ids and passes, while a true
# re-anchor moves the effective ids and defers. A real documentary move —
# re-extraction, restructuring — moves the remaining authoritative keys below
# (text, spans, block ids, asset and document ids), which are still compared
# in full.
_RERUN_STALENESS_KEYS = tuple(
    key for key in _RECORD_SOURCE_KEYS
    if key not in {"record_revision", "source_extracted_text", "source_unit_ids"}
)


def _rerun_result_stale(current: dict[str, Any], pristine: dict[str, Any]) -> bool:
    """Whether the record's consumed documentary state moved since the snapshot."""
    missing = object()
    if record_source_unit_ids(current) != record_source_unit_ids(pristine):
        return True
    return any(current.get(key, missing) != pristine.get(key, missing) for key in _RERUN_STALENESS_KEYS)


def _merge_family_keyed_map(
    merged: dict[str, Any],
    enriched: dict[str, Any],
    baseline: dict[str, Any],
    key: str,
    missing: Any,
) -> None:
    """Reconcile one family-keyed operational map in place, entry by entry.

    The rerun's own entries for ``key`` apply where the live row (``merged``)
    still agrees with the snapshot; an entry a concurrent writer moved belongs
    to that writer. A side that is not a mapping — a row that never carried
    the map, or a value the rerun removed — falls back to the whole-value
    rule the other keys use.
    """
    candidate = enriched.get(key, missing)
    base = baseline.get(key, missing)
    live = merged.get(key, missing)
    if not (isinstance(candidate, dict) and isinstance(base, dict) and isinstance(live, dict)):
        if candidate == base:
            return  # the rerun did not change this key
        if live == base:
            if key in enriched:
                merged[key] = candidate
            else:
                merged.pop(key, None)
        return
    for entry in set(candidate) | set(base):
        if candidate.get(entry, missing) == base.get(entry, missing):
            continue  # the rerun did not change this entry
        if live.get(entry, missing) != base.get(entry, missing):
            continue  # a concurrent writer moved this entry; theirs stands
        if entry in candidate:
            live[entry] = candidate[entry]
        else:
            live.pop(entry, None)


def _merge_rerun_result(
    live: dict[str, Any],
    enriched: dict[str, Any],
    pristine: dict[str, Any],
    families: list[str],
    schema: MetadataSchema,
) -> dict[str, Any]:
    """Apply a human rerun's result to the live row without clobbering concurrent edits.

    The rerun's provider call ran against ``pristine``, a copy of the row taken
    before the call. The live row may have moved since — a writer that does not
    take the manager lock can still reach the repository — so the rerun result
    applies only where the live row still agrees with the snapshot:

    - Selected family fields merge through the assertion machinery (assertions
      are authoritative, projections follow); a concurrent human ownership
      always wins, and a concurrent change to the field keeps the live value.
    - The family-keyed operational maps (stage status, stage results, execution
      ledger) reconcile entry by entry: the rerun's own family entries apply
      where the live row has not moved that entry, so a concurrent rerun of a
      different family cannot drop them.
    - Every other key the rerun changed applies whole when the live row has not
      touched it, and is kept as the live row has it when anything changed it.
    - Keys the rerun did not change are never touched.

    With no concurrent edits the result equals the enriched snapshot itself.
    """
    missing = object()
    merged = json.loads(json.dumps(live))
    migrate_record_assertions(merged)
    migrate_record_assertions(enriched)
    baseline = json.loads(json.dumps(pristine))
    migrate_record_assertions(baseline)
    family_fields = {
        name for family in families for name in schema.family_fields().get(family, set())
    } - set(MANIFEST_INHERITED_FIELDS)
    for field in family_fields:
        live_assertion = current_assertion_by_name(merged, field)
        if live_assertion is not None and live_assertion.authority_status in {"human_confirmed", "human_override"}:
            continue  # a human owns this field; the rerun result never displaces it
        if (
            live_assertion != current_assertion_by_name(baseline, field)
            or merged.get(field, missing) != baseline.get(field, missing)
        ):
            continue  # the field moved since the snapshot; whoever moved it owns it now
        enriched_assertion = current_assertion_by_name(enriched, field)
        if enriched_assertion is not None:
            store_assertion(merged, enriched_assertion)
        elif field in enriched:
            merged[field] = enriched[field]
        else:
            merged.pop(field, None)  # the rerun reset the field and nothing refilled it
    for key in set(enriched) | set(baseline):
        if key in _RERUN_MERGE_PRESERVED_KEYS or key in family_fields:
            continue
        if key in _RERUN_FAMILY_KEYED_MAPS:
            _merge_family_keyed_map(merged, enriched, baseline, key, missing)
            continue
        if enriched.get(key, missing) == baseline.get(key, missing):
            continue  # the rerun did not change this key
        if merged.get(key, missing) == baseline.get(key, missing):
            if key in enriched:
                merged[key] = enriched[key]
            else:
                merged.pop(key, None)
    project_record_assertions(merged)
    return merged


class EnrichmentRerunsMixin:
    """Mixin members declared here exist on PdfCorpusBuildManager, not on this mixin itself.

    See corpus_review_actions.py's identical block for the full explanation, including why
    everything below is wrapped in `if TYPE_CHECKING:` (an unguarded stub method is a real,
    empty method at runtime and can silently shadow another mixin's real implementation
    depending on base-class order). Attributes typed Any (repo, _lock, _executor,
    _global_learning, _provider_epoch, _cancel) would otherwise need their real classes
    imported from corpus_builder.py, which is circular.
    """

    if TYPE_CHECKING:
        repo: Any
        _lock: Any
        _executor: ThreadPoolExecutor
        _global_learning: Any
        _ledger: Any
        _provider_epoch: dict[str, int]
        _cancel: set[str]

        def active_enrichment_runs(self) -> int: ...
        def _cancelled(self, build_id: str) -> bool: ...
        def _update(self, build_id: str, **changes: Any) -> dict[str, Any]: ...
        def _fold_telemetry_buffer(self, build_id: str, build: dict[str, Any]) -> bool: ...
        def _close_stage_cache(self, build_id: str) -> None: ...
        def _rewrite_and_validate(self, build_id: str, records: list[dict[str, Any]], *, persist_records: bool = True) -> dict[str, Any]: ...
        def _reconcile_and_validate(self, build_id: str) -> dict[str, Any]: ...
        def _bounded_review_delta(self, build_id: str, mutate: Callable[[list[dict[str, Any]]], None]) -> dict[str, Any]: ...
        def _allowed_fields(self, build_id: str) -> set[str]: ...
        def _refresh_workflow_fields(self, build: dict[str, Any]) -> dict[str, Any]: ...
        def _schema_for(self, build_id: str) -> MetadataSchema: ...
        def _schema_of_build(self, build: dict[str, Any]) -> MetadataSchema: ...
        def _profile_of_build(self, build: dict[str, Any]) -> dict[str, Any]: ...
        def _latest_runtime_request(self, build_id: str, fallback: dict[str, Any]) -> dict[str, Any]: ...
        def _effective_metadata_concurrency(self, build_id: str, request: dict[str, Any], *, epoch_at_start: int | None = None) -> int: ...
        def _editorial_memory(self, build_id: str, current_record: dict[str, Any] | None = None, *, exclude_record_id: str = "", use_global: bool = True, use_progressive: bool = True, field_filter: set[str] | None = None) -> dict[str, Any]: ...
        def _enrich_record(
            self,
            record: dict[str, Any],
            manifest: dict[str, Any],
            request: dict[str, Any],
            *,
            previous_text: str = "",
            next_text: str = "",
            build_id: str = "",
            stage_callback: Callable[[dict[str, Any], str, str, str | None], None] | None = None,
            family_executor: Any = None,
        ) -> dict[str, Any]: ...


    def retry_incomplete_metadata(self, build_id: str, request: dict[str, Any]) -> dict[str, Any]:
        """Retry only automatically-retryable metadata issues.

        This is deliberately separate from ``resume``: a metadata retry never
        re-enters document analysis, segmentation, or topology construction.
        """
        build = self.repo.get_build(build_id)
        if build.get("status") in {"queued", "running"}:
            return build
        records = self.repo.load_records(build_id)
        retryable_types = {"not_run", "llm_failed", "evidence_failed", "invalid_value", "unresolved"}
        target_indices: list[int] = []
        target_fields: dict[str, list[str]] = {}
        for index, record in enumerate(records):
            incomplete = [str(value) for value in record.get("metadata_incomplete_fields") or []]
            retry_fields = [
                field
                for field in incomplete
                if _metadata_issue_type_for_field(record, field) in retryable_types
            ]
            if retry_fields:
                target_indices.append(index)
                target_fields[str(record.get("record_id") or index)] = retry_fields
        if not target_indices:
            raise ValueError("No automatically retryable metadata fields remain. Review the human-resolution queue instead.")
        _validate_execution_budget(request)
        public_request = {k: v for k, v in request.items() if k not in {"api_key", "_review_provider"}}
        build["provider"] = request.get("provider") or build.get("provider") or "ollama"
        build["model"] = request.get("model") or build.get("model")
        build["request"] = {**(build.get("request") or {}), **public_request}
        operation_id = f"metadata-retry-{uuid.uuid4().hex[:10]}"
        operation = {
            "operation_id": operation_id, "kind": "metadata_retry", "state": "queued",
            "started_at": iso_now(), "finished_at": None,
            "records_total": len(target_indices), "records_processed": 0,
            "fields_total": sum(len(fields) for fields in target_fields.values()),
            "fields_resolved": 0, "fields_remaining": sum(len(fields) for fields in target_fields.values()),
            "provider_profile_id": public_request.get("provider_profile_id"),
            "provider": build.get("provider"), "model": build.get("model"),
            "target_fields": target_fields,
        }
        build["metadata_operation"] = operation
        self.repo.save_build(build)
        self._update(build_id, status="running", stage="metadata_retry", progress=max(0.96, float(build.get("progress") or 0.0)), error=None, resumable=False, metadata_operation=operation)
        self._executor.submit(self._retry_metadata_worker, build_id, request, operation_id, target_indices, target_fields)
        return self.repo.get_build(build_id)


    def _retry_metadata_worker(self, build_id: str, request: dict[str, Any], operation_id: str, target_indices: list[int], target_fields: dict[str, list[str]]) -> None:
        request = {**request, "_capacity_priority": "foreground"}
        try:
            build = self.repo.get_build(build_id)
            records = self.repo.load_records(build_id)
            # Queued ordinals may have moved or retired before this worker starts.
            target_indices = [
                index for index, record in enumerate(records)
                if str(record.get("record_id") or "") in target_fields
            ]
            manifest = build.get("manifest") or {}
            total = max(1, len(target_indices))
            # Pin the epoch: the operation's own request governs this worker's
            # concurrency until a provider switch moves it live. The HTTP router
            # injects the build's stored concurrency when a client omits it; if
            # an override still arrives without one, the persisted build request
            # supplies the value instead of it silently dropping to a single slot.
            with self._lock:
                epoch_at_start = self._provider_epoch.get(build_id, 0)

            def live_metadata_concurrency() -> int:
                return self._effective_metadata_concurrency(build_id, request, epoch_at_start=epoch_at_start)

            operation = dict(build.get("metadata_operation") or {})
            operation["state"] = "running"
            self._update(build_id, metadata_operation=operation)
            # Ceilings are the hard concurrency cap, not the pass-start limit:
            # threads spawn lazily, so the live thread count tracks the live
            # window below, which is re-read from the runtime request on every
            # refill. See _schedule_build_enrichment for the full rationale.
            with (
                ThreadPoolExecutor(
                    max_workers=PROVIDER_CONCURRENCY_CEILING,
                    thread_name_prefix="pdf-corpus-meta-retry",
                ) as pool,
                ThreadPoolExecutor(
                    max_workers=PROVIDER_CONCURRENCY_CEILING,
                    thread_name_prefix="pdf-corpus-family-retry",
                ) as family_pool,
            ):
                def submit_record(index: int):
                    record = dict(records[index])
                    previous_text = str(records[index - 1].get("text") or "") if index > 0 else ""
                    next_text = str(records[index + 1].get("text") or "") if index + 1 < len(records) else ""
                    return pool.submit(
                        self._enrich_record,
                        record,
                        manifest,
                        request,
                        previous_text=previous_text,
                        next_text=next_text,
                        build_id=build_id,
                        family_executor=family_pool,
                    )
                processed = 0
                resolved = 0
                for index, future in bounded_as_completed(
                    target_indices, submit_record, max_pending=live_metadata_concurrency,
                    cancelled=lambda: self._cancelled(build_id),
                ):
                    before = list(records[index].get("metadata_incomplete_fields") or [])
                    try:
                        updated = future.result()
                    except Exception as exc:
                        updated = dict(records[index])
                        schema = self._schema_for(build_id)
                        reset_fields_for_evaluation(
                            updated,
                            target_fields.get(str(updated.get("record_id") or index), []),
                            schema=schema,
                            discard_history=False,
                            method="metadata_retry_failed",
                            reason=f"Metadata retry failed: {exc}",
                        )
                        updated["metadata_needs_attention"] = True
                        updated["metadata_attention_reasons"] = [f"Metadata retry failed: {exc}"]
                    record_id = str(records[index]["record_id"])
                    baseline = records[index]
                    allowed = self._allowed_fields(build_id)

                    def merge_retry(
                        rows: list[dict[str, Any]], baseline: dict[str, Any] = baseline,
                        updated: dict[str, Any] = updated, allowed: set[str] = allowed,
                    ) -> None:
                        if rows and _record_source_matches(rows[0], baseline):
                            rows[0] = _merge_enrichment_snapshot(rows[0], updated, allowed)

                    current = self.repo.reconcile_records(build_id, merge_retry, record_ids=[record_id])
                    after = set(current[0].get("metadata_incomplete_fields") or []) if current else set(before)
                    resolved += sum(1 for field in before if field not in after)
                    processed += 1
                    if current:
                        records[index] = current[0]
                        note_record_metadata(build_id, record_id, "record_completed")
                    op = dict(self.repo.get_build(build_id).get("metadata_operation") or {})
                    op.update({
                        "state": "running", "records_processed": processed,
                        "fields_resolved": resolved,
                        "fields_remaining": max(0, int(op.get("fields_total") or 0) - resolved),
                    })
                    self._update(build_id, status="running", stage="metadata_retry", progress=min(0.979, 0.96 + 0.019 * (processed / total)), metadata_operation=op)
                if self._cancelled(build_id):
                    raise InterruptedError("Metadata retry cancelled")
            self._reconcile_and_validate(build_id)
            # Terminal whole-file write: hold the repository lock under the
            # manager lock so a repository-only Record checkpoint cannot commit
            # between this re-read and the save and then be reverted.
            with self._lock, self.repo._lock:
                if self._cancelled(build_id):
                    raise InterruptedError("Metadata retry cancelled")
                final_build = self.repo.get_build(build_id)
                # This is the retry run's terminal write: land any pre-terminal
                # buffered telemetry in it (plan §7 W1 build-end trigger). The
                # writer's own mutations below are newer and win on overlap.
                self._fold_telemetry_buffer(build_id, final_build)
                records = self.repo.get_records(build_id, list(target_fields))
                target_remaining = 0
                for record in records:
                    if record is None:
                        continue
                    rid = str(record.get("record_id") or "")
                    incomplete_now = set(str(value) for value in record.get("metadata_incomplete_fields") or [])
                    target_remaining += sum(1 for field in target_fields[rid] if field in incomplete_now)
                unresolved_after = int((final_build.get("metadata_issue_summary") or {}).get("fields_unresolved") or 0)
                op = dict(final_build.get("metadata_operation") or {})
                op.update({
                    "state": "completed", "finished_at": iso_now(),
                    "records_processed": len(target_indices),
                    "fields_remaining": target_remaining,
                    "fields_resolved": max(0, int(op.get("fields_total") or 0) - target_remaining),
                    "unresolved_fields_after": unresolved_after,
                })
                final_build["metadata_operation"] = op
                self._refresh_workflow_fields(final_build)
                self.repo.save_build(final_build)
        except Exception as exc:
            # The failed terminal write is a whole-file read-modify-write. It
            # takes the same manager-then-repository critical section as the
            # successful terminal so a concurrent Record checkpoint cannot be
            # reverted by this stale-snapshot path.
            with self._lock, self.repo._lock:
                build = self.repo.get_build(build_id)
                # Terminal write for the failed retry run: land pre-terminal buffered
                # telemetry (plan §7 W1 build-end trigger); the writer's own
                # mutations below are newer and win on overlap.
                self._fold_telemetry_buffer(build_id, build)
                op = dict(build.get("metadata_operation") or {})
                op.update({"state": "failed", "finished_at": iso_now(), "error": str(exc)})
                build["metadata_operation"] = op
                build["status"] = "awaiting_review"
                build["stage"] = "review"
                build["error"] = None
                warnings = list(build.get("warnings") or [])
                warnings.append(f"Metadata retry failed: {exc}")
                build["warnings"] = warnings[-200:]
                self._refresh_workflow_fields(build)
                self.repo.save_build(build)
        finally:
            # The retry run's stage-cache participation ends here (§4.9):
            # flush its access ledger, fold its counters into the build's
            # cumulative block, and release the client so the registry holds
            # only in-flight builds (external review F9). The close never
            # raises; a failed terminal write above still gets its release.
            self._close_stage_cache(build_id)


    def rerun_metadata_enrichment(self, build_id: str, request: dict[str, Any]) -> dict[str, Any]:
        """Start one enrichment pass, or a chain of up to ``passes`` passes.

        The build stays open for review while passes run. A chain ends early once a
        pass changes nothing, because a further pass could only repeat itself.
        """
        build = self.repo.get_build(build_id)
        if build.get("status") in {"queued", "running"}:
            raise ValueError("Wait for the active corpus operation to finish before starting metadata enrichment.")
        _validate_execution_budget(request)
        limit = max(1, int(settings.enrichment_max_concurrent_runs))
        working = self.active_enrichment_runs()
        if working >= limit:
            raise ValueError(f"{working} metadata enrichment run(s) are already working (the limit is {limit}). Wait for one to finish.")
        scope = str(request.get("scope") or "all")
        groups = self._schema_of_build(build).family_fields()
        families = [str(v) for v in request.get("families") or [] if str(v) in groups] or list(groups)
        passes = max(1, min(MAX_PASSES, int(request.get("passes") or 1)))
        record_ids = [str(value) for value in request.get("record_ids") or [] if str(value)]
        if scope == "selected" and not record_ids:
            raise ValueError("Select at least one record for selected-record enrichment.")
        indices = _enrichment_pass_indices(self.repo.load_records(build_id), scope, record_ids)
        if not indices:
            raise ValueError("No records match the selected metadata enrichment scope.")
        public_request = {k: v for k, v in request.items() if k not in {"api_key", "_review_provider"}}
        operation_id = f"metadata-enrichment-{uuid.uuid4().hex[:10]}"
        run = {
            "operation_id": operation_id, "kind": "metadata_enrichment_rerun", "state": "queued",
            "started_at": iso_now(), "finished_at": None,
            "records_total": len(indices), "records_processed": 0, "records_unchanged": 0, "records_enriched": 0,
            "records_disputed": 0, "records_reopened": 0, "records_skipped": 0, "fields_replaced": 0, "fields_kept": 0,
            "provider_profile_id": public_request.get("provider_profile_id"),
            "provider": request.get("provider") or build.get("provider"), "model": request.get("model") or build.get("model"),
            "families": families, "scope": scope,
            "passes_requested": passes, "passes_completed": 0, "current_pass": 0, "converged": False, "pass_results": [],
            "record_ids": record_ids, "active_tasks": [], "current_record_id": None, "current_task": None,
        }
        for key in ("recheck_rate", "iaa_rate"):
            if request.get(key) is not None:
                build["experiment"] = {**(build.get("experiment") or {}), key: float(request[key])}
        runs = list(build.get("metadata_enrichment_runs") or []) + [run.copy()]
        build["metadata_enrichment_runs"] = runs[-30:]
        build["metadata_operation"] = run.copy()
        self.repo.save_build(build)
        self._update(build_id, status="running", stage="metadata_enrichment_rerun", error=None, resumable=False, metadata_operation=run)
        # The operation id tags every ledger event this run writes, so runs never blur together.
        self._executor.submit(self._metadata_enrichment_rerun_worker, build_id, {**request, "run_id": operation_id}, operation_id, scope, families, passes)
        return self.repo.get_build(build_id)


    def _share_generalizable_learning(self, build_id: str) -> None:
        """Offer this build's reviewer-confirmed conventions to the cross-build store."""
        build = self.repo.get_build(build_id)
        if build.get("editorial_memory_reset_at"):
            return
        local = {field: value for field, value in self._editorial_memory(build_id).get("conventions", {}).items() if value.get("scope") != "global"}
        self._global_learning.observe(build_id, local)


    def _merge_enrichment_candidate(
        self, live: dict[str, Any], candidate: dict[str, Any], families: list[str], run_id: str, request: dict[str, Any], profile: dict[str, Any],
        schema: MetadataSchema | None = None, pass_number: int = 1,
    ) -> dict[str, Any]:
        """Fold one pass's candidate into the live record. Human-owned assertions are never touched."""
        active_schema = schema or default_schema()
        groups = active_schema.family_fields()
        # Provider/test candidates are often shallow copies of the live record.
        # Canonical migration mutates nested assertion maps, so isolate the
        # candidate before migration to prevent it from changing live state
        # before conflict resolution has made a decision.
        candidate = json.loads(json.dumps(candidate))
        candidate_values = {
            field: json.loads(json.dumps(candidate.get(field)))
            for family in families
            for field in groups[family]
            if field in candidate
        }
        candidate_status_snapshot = json.loads(
            json.dumps(
                candidate.get("metadata_field_status")
                if isinstance(candidate.get("metadata_field_status"), dict)
                else {}
            )
        )
        migrate_record_assertions(live, active_schema)
        migrate_record_assertions(candidate, active_schema)

        def candidate_id(field: str, value: Any, source: str, model: str = "", pass_no: int | None = None) -> str:
            payload = json.dumps(
                {"field": field, "value": value, "source": source, "model": model, "run_id": run_id, "pass": pass_no},
                ensure_ascii=False, sort_keys=True, default=str,
            )
            return "cand-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
        live_status = live.setdefault("metadata_field_status", {})
        cand_status = candidate.get("metadata_field_status") if isinstance(candidate.get("metadata_field_status"), dict) else {}
        added: list[str] = []
        replaced: list[dict[str, Any]] = []
        kept: list[str] = []
        disputes: list[dict[str, Any]] = []
        history_disputes: list[dict[str, Any]] = []
        informational: list[dict[str, Any]] = []
        known = {(d.get("field"), json.dumps(d.get("proposed"), sort_keys=True, default=str)) for d in live.get("metadata_disputes") or [] if isinstance(d, dict)}
        model_name = str(request.get("model") or "")

        for family in families:
            for field in groups[family]:
                new = candidate_values.get(field, candidate.get(field))
                old = live.get(field)
                old_assertion = current_assertion_by_name(live, field)
                new_assertion = current_assertion_by_name(candidate, field)
                old_info = live_status.get(field) if isinstance(live_status.get(field), dict) else {}
                snapshot_info = candidate_status_snapshot.get(field)
                new_info = (
                    snapshot_info
                    if isinstance(snapshot_info, dict)
                    else (cand_status.get(field) if isinstance(cand_status.get(field), dict) else {})
                )
                # Some provider/test candidates are shallow derivatives of the live
                # record: their top-level proposal and compatibility status are new,
                # but the copied canonical assertion still describes the old value.
                # Normalize that mismatch into a fresh model assertion before
                # conflict resolution so canonical state follows the proposal.
                if new not in (None, "", []) and (
                    new_assertion is None or not same_value(new_assertion.value, new)
                ):
                    evidence_map = (
                        candidate.get("metadata_evidence")
                        if isinstance(candidate.get("metadata_evidence"), dict)
                        else {}
                    )
                    evidence_item = evidence_map.get(field) if isinstance(evidence_map.get(field), dict) else None
                    new_assertion = create_model_assertion(
                        candidate,
                        field,
                        new,
                        schema=active_schema,
                        confidence=(
                            float(new_info["confidence"])
                            if isinstance(new_info.get("confidence"), (int, float))
                            and not isinstance(new_info.get("confidence"), bool)
                            else None
                        ),
                        method=str(new_info.get("method") or "llm"),
                        reason=str(new_info.get("reason") or ""),
                        evidence=[dict(evidence_item)] if evidence_item else [],
                        model=str(new_info.get("model") or request.get("model") or "") or None,
                        run_id=str(new_info.get("run_id") or run_id or "") or None,
                    )
                if new in (None, "", []):
                    continue
                if old_assertion is not None and old_assertion.authority_status in {"human_confirmed", "human_override"}:
                    informational.append(enrichment_informational_event(
                        "agreement" if same_value(old, new) else "protected_suggestion",
                        field,
                        run_id=run_id,
                        pass_number=pass_number,
                        model=model_name,
                        authoritative=old,
                        proposed=new,
                        confidence=new_info.get("confidence"),
                        reason=(
                            "The model agreed with the human-owned value."
                            if same_value(old, new)
                            else "The model proposed a different value, but the human-owned value remains authoritative."
                        ),
                    ))
                    continue
                if old in (None, "", []):
                    if new_assertion is not None:
                        store_assertion(live, new_assertion)
                    else:
                        live[field] = new
                    added.append(field)
                    continue
                if field in CONFIDENCE_FIELDS:
                    continue
                if same_value(old, new):
                    informational.append(enrichment_informational_event(
                        "agreement",
                        field,
                        run_id=run_id,
                        pass_number=pass_number,
                        model=model_name,
                        authoritative=old,
                        proposed=new,
                        confidence=new_info.get("confidence"),
                        reason="The model found no new supported value.",
                    ))
                    if new_assertion is not None:
                        store_assertion(live, new_assertion, select=False)
                    continue
                if (field, json.dumps(new, sort_keys=True, default=str)) in known:
                    informational.append(enrichment_informational_event(
                        "duplicate",
                        field,
                        run_id=run_id,
                        pass_number=pass_number,
                        model=model_name,
                        authoritative=old,
                        proposed=new,
                        confidence=new_info.get("confidence"),
                        reason="The model repeated an existing unresolved candidate.",
                    ))
                    continue
                # PR #83 permits a valid LLM proposal to occupy the record while
                # remaining pending human review. PR #81's generic resolver treats
                # an unresolved existing value as replaceable; doing that here would
                # discard the first unverified proposal. When both values are
                # pending LLM proposals, retain both for reviewer adjudication.
                both_pending_llm = (
                    old_info.get("verification_status") == "pending_review"
                    and new_info.get("verification_status") == "pending_review"
                    and (old_info.get("value_source") == "llm" or old_info.get("method") == "llm")
                    and (new_info.get("value_source") == "llm" or new_info.get("method") == "llm")
                )
                decision = "keep_both" if both_pending_llm else resolve_conflict(old_info, new_info)
                if decision == "replace":
                    replaced.append({"field": field, "previous": old, "value": new, "confidence": new_info.get("confidence")})
                    if new_assertion is not None:
                        store_assertion(live, new_assertion)
                    else:
                        live[field] = new
                elif decision == "keep_existing":
                    kept.append(field)
                else:
                    known.add((field, json.dumps(new, sort_keys=True, default=str)))
                    existing_source = (
                        "llm"
                        if (
                            old_info.get("verification_status") == "pending_review"
                            and (old_info.get("value_source") == "llm" or old_info.get("method") == "llm")
                        )
                        else "current"
                    )
                    existing_model = str(old_info.get("model") or "")
                    existing_pass = old_info.get("pass") if isinstance(old_info.get("pass"), int) else None
                    existing_candidate = {
                        "candidate_id": candidate_id(field, old, existing_source, existing_model, existing_pass),
                        "value": old, "source": existing_source, "model": existing_model or None,
                        "run_id": old_info.get("run_id"), "pass": existing_pass,
                        "created_at": old_info.get("updated_at") or old_info.get("created_at"),
                    }
                    if (
                        isinstance(old_info.get("confidence"), (int, float))
                        and not isinstance(old_info.get("confidence"), bool)
                    ):
                        existing_candidate["confidence"] = old_info.get("confidence")
                    if old_info.get("verification_status"):
                        existing_candidate["verification_status"] = old_info.get("verification_status")

                    # A local, not model_name: the informational events above
                    # report the run's request model, and reassigning the shared
                    # name here would leak this candidate's model into later
                    # fields' agreement/duplicate events.
                    candidate_model = str(request.get("model") or new_info.get("model") or "")
                    candidate_entry = {
                        "candidate_id": candidate_id(field, new, "llm", candidate_model, pass_number),
                        "value": new, "source": "llm", "model": candidate_model or None,
                        "run_id": run_id, "pass": pass_number, "created_at": iso_now(),
                    }
                    if isinstance(new_info.get("confidence"), (int, float)):
                        candidate_entry["confidence"] = new_info.get("confidence")
                    if new_info.get("verification_status"):
                        candidate_entry["verification_status"] = new_info.get("verification_status")

                    prior_dispute = next(
                        (item for item in live.get("metadata_disputes") or []
                         if isinstance(item, dict) and item.get("field") == field and not item.get("resolved_at")),
                        None,
                    )
                    if prior_dispute is not None:
                        fallback_existing = dict(existing_candidate)
                        fallback_existing["value"] = prior_dispute.get("existing")
                        candidates = list(prior_dispute.get("candidates") or [fallback_existing])
                        if not any(same_value(item.get("value"), new) for item in candidates if isinstance(item, dict)):
                            candidates.append(candidate_entry)
                            prior_dispute["candidates"] = candidates[-12:]
                            prior_dispute["proposed"] = new
                            prior_dispute["run_id"] = run_id
                            prior_dispute["pass"] = pass_number
                            prior_dispute["updated_at"] = iso_now()
                            history_disputes.append(json.loads(json.dumps(prior_dispute)))
                    else:
                        dispute = {
                            "field": field, "existing": old, "proposed": new,
                            "candidates": [existing_candidate, candidate_entry],
                            "confidence": new_info.get("confidence"), "reason": new_info.get("reason"),
                            "run_id": run_id, "pass": pass_number, "created_at": iso_now(),
                        }
                        disputes.append(dispute)
                        history_disputes.append(json.loads(json.dumps(dispute)))
                    if new_assertion is not None:
                        store_assertion(live, new_assertion, select=False)
                    if old_assertion is not None:
                        reopen_assertion(
                            live,
                            old_assertion,
                            reason="A later metadata enrichment pass proposed a different value and neither was confident enough to decide.",
                            legacy_metadata={"reason_code": "llm_disagreement"},
                        )
        project_record_assertions(live)
        live["metadata_disputes"] = (list(live.get("metadata_disputes") or []) + disputes)[-100:]
        outcome = "enriched" if added or replaced else "disputed" if history_disputes else "unchanged"
        history = list(live.get("metadata_enrichment_history") or [])
        history.append({
            "run_id": run_id, "pass": pass_number, "at": iso_now(), "state": "complete", "outcome": outcome, "added_fields": added,
            "replaced": replaced, "kept_existing": kept, "disputes": history_disputes,
            "informational": informational,
            "provider_profile_id": request.get("provider_profile_id"), "model": request.get("model"),
        })
        live["metadata_enrichment_history"] = history[-30:]
        activity = dict(live.get("activity") or {})
        activity["llm_review_count"] = int(activity.get("llm_review_count") or 0) + 1
        activity["enrichment_pass_count"] = int(activity.get("enrichment_pass_count") or 0) + 1
        activity["last_llm_reviewed_at"] = iso_now()
        activity["last_enrichment_at"] = activity["last_llm_reviewed_at"]
        activity["last_enrichment_provider"] = request.get("provider")
        activity["last_enrichment_model"] = request.get("model")
        live["activity"] = activity
        if added or replaced or history_disputes:
            live["review_disposition"] = "pending"
            live["accepted"] = False
            live["rejected"] = False
            live["needs_review"] = True
            live["review_reason"] = "Metadata enrichment added, replaced, or disputed metadata; review the highlighted changes."
            _sync_record_metadata_state(live, profile)
        return {"outcome": outcome, "added": len(added), "replaced": len(replaced), "kept": len(kept), "disputed": len(history_disputes)}


    def _run_enrichment_pass(
        self, build_id: str, request: dict[str, Any], run_id: str, scope: str, families: list[str],
        on_progress: Callable[[dict[str, int], int], None], pass_number: int = 1,
    ) -> dict[str, int]:
        """Run one pass over the records currently in scope, merging results into live state."""
        request = {**request, "_capacity_priority": "foreground"}
        build = self.repo.get_build(build_id)
        manifest = build.get("manifest") or {}
        profile = self._profile_of_build(build)
        snapshot = self.repo.load_records(build_id)
        indices = _enrichment_pass_indices(snapshot, scope, [str(value) for value in request.get("record_ids") or []])
        priority = [str(value) for value in build.get("metadata_priority_record_ids") or []]
        priority_indices = [index for value in priority for index, row in enumerate(snapshot) if str(row.get("record_id") or "") == value and index in indices]
        indices = priority_indices + [index for index in indices if index not in priority_indices]
        totals: Counter[str] = Counter()
        pass_schema = self._schema_for(build_id)
        with self._lock:
            epoch_at_start = self._provider_epoch.get(build_id, 0)
        # A concurrency omitted from the operation request keeps the build's
        # configured limit for this pass — scheduler window, pools, ledger, and
        # record-level requests — instead of silently dropping to one slot. A
        # provider switch after this point overrides the value live.
        if request.get("max_concurrent_requests") in (None, ""):
            request = {
                **request,
                "max_concurrent_requests": self._effective_metadata_concurrency(
                    build_id, request, epoch_at_start=epoch_at_start,
                ),
            }
        provider_keys = ("provider", "model", "base_url", "api_key", "generation", "max_concurrent_requests", "provider_profile_id", "review_provider_profile_id", "_review_provider")

        def effective_request() -> dict[str, Any]:
            """This run's request, with the provider the reviewer switched to since it started, if they did.

            A switch applies to records not yet started; requests already in flight finish on the old model.
            The switched-to concurrency travels with it, so record-level family workers
            follow a mid-pass limit change instead of waiting for the next run.
            Each event in the ledger names the model that actually answered, so the metrics show both.
            """
            with self._lock:
                if self._provider_epoch.get(build_id, 0) == epoch_at_start:
                    return request
                live = self._latest_runtime_request(build_id, request)
            return {**request, **{key: live[key] for key in provider_keys if key in live}}

        def live_metadata_concurrency() -> int:
            return self._effective_metadata_concurrency(build_id, request, epoch_at_start=epoch_at_start)

        def operation_stage_callback(record: dict[str, Any], task_name: str, state: str, _error: str | None) -> None:
            self._update_enrichment_operation_task(
                build_id,
                run_id,
                str(record.get("record_id") or ""),
                task_name,
                state,
            )

        def candidate_for(
            index: int,
        ) -> tuple[dict[str, Any] | None, dict[str, Any], float, Exception | None]:
            record_started = time.perf_counter()
            candidate = json.loads(json.dumps(snapshot[index]))
            reset_fields = {
                field
                for family in families
                for field in pass_schema.family_fields()[family]
            }
            reset_fields_for_evaluation(
                candidate,
                reset_fields,
                schema=pass_schema,
                discard_history=True,
                method="metadata_rerun_worker",
            )
            for family in families:
                candidate.setdefault("metadata_stage_status", {}).pop(family, None)
                candidate.setdefault("metadata_execution_ledger", {}).pop(family, None)
            neighbors = {
                "previous_text": str(snapshot[index - 1].get("text") or "") if index > 0 else "",
                "next_text": str(snapshot[index + 1].get("text") or "") if index + 1 < len(snapshot) else "",
            }
            request_used = {**effective_request(), "families": families, "_interactive_provider_override": True}
            try:
                enriched = self._enrich_record(
                    candidate,
                    manifest,
                    request_used,
                    build_id=build_id,
                    previous_text=neighbors["previous_text"],
                    next_text=neighbors["next_text"],
                    stage_callback=operation_stage_callback,
                    family_executor=family_pool,
                )
                return enriched, request_used, record_started, None
            except Exception as exc:
                return None, request_used, record_started, exc

        # Ceilings are the hard concurrency cap, not the pass-start limit; the
        # live window below is the admission control. See
        # _schedule_build_enrichment for the full rationale.
        with (
            ThreadPoolExecutor(
                max_workers=PROVIDER_CONCURRENCY_CEILING,
                thread_name_prefix="pdf-corpus-meta-enrich",
            ) as pool,
            ThreadPoolExecutor(
                max_workers=PROVIDER_CONCURRENCY_CEILING,
                thread_name_prefix="pdf-corpus-family-enrich",
            ) as family_pool,
        ):
            submitted: dict[int, float] = {}

            def submit_candidate(index: int):
                submitted[index] = time.perf_counter()
                return pool.submit(candidate_for, index)

            for index, future in bounded_as_completed(
                indices, submit_candidate, max_pending=live_metadata_concurrency,
                cancelled=lambda: self._cancelled(build_id),
            ):
                if self._cancelled(build_id):
                    break
                submitted_at = submitted.pop(index)
                record_id = str(snapshot[index].get("record_id") or "")
                try:
                    candidate, request_used, record_started, candidate_error = future.result()
                except Exception as exc:
                    candidate = None
                    request_used = request
                    record_started = submitted_at
                    candidate_error = exc
                failure: dict[str, Any] = {}
                if candidate_error is not None:
                    failure = {
                        "run_id": run_id,
                        "at": iso_now(),
                        "state": "failed",
                        "error": str(candidate_error),
                    }
                # Merge into the live copy, never the snapshot: the reviewer may have
                # edited this or any other record while the model was thinking.
                result: dict[str, Any]
                with self._lock:
                    was_accepted = False
                    result = {"outcome": "skipped"}

                    def merge_candidate(
                        rows: list[dict[str, Any]], baseline: dict[str, Any] = snapshot[index],
                        candidate: dict[str, Any] | None = candidate,
                        failure: dict[str, Any] = failure, request_used: dict[str, Any] = request_used,
                    ) -> None:
                        nonlocal result, was_accepted
                        if not rows:
                            return
                        live = rows[0]
                        if not _record_source_matches(live, baseline):
                            return
                        if candidate is None:
                            live["metadata_enrichment_history"] = (list(live.get("metadata_enrichment_history") or []) + [failure])[-30:]
                            result = {"outcome": "failed"}
                            return
                        was_accepted = str(live.get("review_disposition") or "pending") == "accepted"
                        result = self._merge_enrichment_candidate(live, candidate, families, run_id, request_used, profile, schema=pass_schema, pass_number=pass_number)
                    current = self.repo.reconcile_records(build_id, merge_candidate, record_ids=[record_id])
                    if not current:
                        continue
                    if was_accepted and result["outcome"] != "unchanged":
                        totals["records_reopened"] += 1
                # The event promises that an immediate read sees the merged result.
                note_record_metadata(build_id, record_id, "record_completed")
                self._ledger.append(
                    RECORD_RUN,
                    model=str(request_used.get("model") or ""),
                    field="__record__",
                    build_id=build_id,
                    record_id=record_id,
                    run_id=run_id,
                    elapsed_ms=max(
                        0,
                        int((time.perf_counter() - record_started) * 1000),
                    ),
                    outcome=result.get("outcome"),
                    pass_number=pass_number,
                    families=list(families),
                    provider=str(request_used.get("provider") or ""),
                    provider_profile_id=request_used.get("provider_profile_id"),
                    max_concurrent_requests=live_metadata_concurrency(),
                )
                totals["records_processed"] += 1
                for key, name in (("added", "fields_added"), ("replaced", "fields_replaced"), ("kept", "fields_kept"), ("disputed", "fields_disputed")):
                    totals[name] += result.get(key, 0)
                totals[f"records_{result['outcome']}"] += 1
                on_progress(dict(totals), len(indices))
        return dict(totals)


    def _update_enrichment_operation_task(
        self, build_id: str, operation_id: str, record_id: str, task_name: str, state: str,
    ) -> None:
        """Expose the active rerun family without changing the aggregate counters."""
        with self._lock:
            build = self.repo.get_build(build_id)
            operation = dict(build.get("metadata_operation") or {})
            if operation.get("operation_id") != operation_id:
                return
            active = [
                item for item in operation.get("active_tasks") or []
                if isinstance(item, dict)
                and not (str(item.get("record_id") or "") == record_id and str(item.get("task") or "") == task_name)
            ]
            if state == "running":
                active.append({
                    "record_id": record_id,
                    "task": task_name,
                    "state": state,
                    "started_at": iso_now(),
                })
            operation["active_tasks"] = active[:32]
            current = active[0] if active else {}
            operation["current_record_id"] = current.get("record_id")
            operation["current_task"] = current.get("task")
            self._update(build_id, metadata_operation=operation)


    def _metadata_enrichment_rerun_worker(self, build_id: str, request: dict[str, Any], operation_id: str, scope: str, families: list[str], passes: int) -> None:
        op = dict(self.repo.get_build(build_id).get("metadata_operation") or {})
        try:
            counter_keys = ("records_processed", "records_enriched", "records_disputed", "records_unchanged", "records_skipped", "records_reopened", "fields_replaced", "fields_kept")
            for pass_number in range(1, passes + 1):
                if self._cancelled(build_id):
                    op["state"] = "cancelled"
                    break
                # Each pass starts from what reviewers and earlier passes settled,
                # and the editorial memory it reads reflects both.
                self._share_generalizable_learning(build_id)
                before = {key: int(op.get(key) or 0) for key in counter_keys}

                def on_progress(totals: dict[str, int], pass_total: int, pass_number: int = pass_number, before: dict[str, int] = before) -> None:
                    op.update({key: before[key] + totals.get(key, 0) for key in counter_keys})
                    live_operation = self.repo.get_build(build_id).get("metadata_operation")
                    if isinstance(live_operation, dict):
                        for key in ("active_tasks", "current_record_id", "current_task"):
                            op[key] = live_operation.get(key)
                    op.update({"state": "running", "current_pass": pass_number, "records_total": max(int(op.get("records_total") or 0), pass_total)})
                    fraction = ((pass_number - 1) + totals.get("records_processed", 0) / max(1, pass_total)) / passes
                    self._update(build_id, metadata_operation=dict(op), progress=min(0.995, 0.78 + 0.20 * fraction))

                op.update({"state": "running", "current_pass": pass_number})
                totals = self._run_enrichment_pass(build_id, request, operation_id, scope, families, on_progress, pass_number=pass_number)
                changed = totals.get("fields_added", 0) + totals.get("fields_replaced", 0) + totals.get("fields_disputed", 0)
                op["passes_completed"] = pass_number
                op["pass_results"] = list(op.get("pass_results") or []) + [{"pass": pass_number, "changed_fields": changed, **totals}]
                self._update(build_id, metadata_operation=dict(op))
                if self._cancelled(build_id):
                    op["state"] = "cancelled"
                    break
                if changed == 0:
                    # A pass that changes nothing has converged; more would repeat it.
                    op["converged"] = True
                    break
            self._share_generalizable_learning(build_id)
            self._reconcile_and_validate(build_id)
            # Terminal whole-file write: hold the repository lock under the
            # manager lock so a repository-only Record checkpoint cannot commit
            # between this re-read and the save and then be reverted.
            with self._lock, self.repo._lock:
                final = self.repo.get_build(build_id)
                # Terminal write for the rerun chain: land pre-terminal buffered
                # telemetry (plan §7 W1 build-end trigger); the writer's own
                # mutations below are newer and win on overlap.
                self._fold_telemetry_buffer(build_id, final)
                op.update({
                    "state": "cancelled" if op.get("state") == "cancelled" or self._cancelled(build_id) else "completed",
                    "finished_at": iso_now(),
                })
                final["metadata_operation"] = op
                final["metadata_enrichment_runs"] = [({**r, **op} if r.get("operation_id") == operation_id else r) for r in final.get("metadata_enrichment_runs") or []]
                final.update({"status": "awaiting_review", "stage": "review", "progress": 1.0, "cancel_requested": False})
                self._cancel.discard(build_id)
                self._refresh_workflow_fields(final)
                self.repo.save_build(final)
        except Exception as exc:
            # The failed terminal write is a whole-file read-modify-write. It
            # takes the same manager-then-repository critical section as the
            # successful terminal so a concurrent Record checkpoint cannot be
            # reverted by this stale-snapshot path.
            with self._lock, self.repo._lock:
                build = self.repo.get_build(build_id)
                # Terminal write for the failed rerun chain: land pre-terminal
                # buffered telemetry (plan §7 W1 build-end trigger); the writer's
                # own mutations below are newer and win on overlap.
                self._fold_telemetry_buffer(build_id, build)
                op.update({"state": "failed", "finished_at": iso_now(), "error": str(exc)})
                build.update({"metadata_operation": op, "status": "awaiting_review", "stage": "review", "cancel_requested": False})
                self._cancel.discard(build_id)
                self.repo.save_build(build)
        finally:
            # The rerun chain's stage-cache participation ends here (§4.9):
            # flush its access ledger, fold its counters into the build's
            # cumulative block, and release the client so the registry holds
            # only in-flight builds (external review F9). The close never
            # raises; a failed terminal write above still gets its release.
            self._close_stage_cache(build_id)


    def _defer_rerun_to_active_work(
        self, build_id: str, record_id: str, feedback_source: dict[str, Any],
    ) -> dict[str, Any]:
        """Record a rerun request as priority plus feedback for the pass machinery.

        The record row is deliberately untouched: active or pending enrichment
        owns the fresh evaluation, and the durable marker survives until a pass
        consumes it. The caller holds the manager lock.

        The build document is re-read under the manager-then-repository critical
        section rather than saving the caller's snapshot: a repository-only
        writer — the reconcile checkpoint advances ``records_projection`` under
        the repository lock alone, which the manager lock does not exclude —
        can land between the caller's read and this save, and a blind save of
        the caller's copy would revert that newer projection state. Only the
        priority and feedback changes are applied to the latest copy, the same
        merge discipline the terminal writes use.
        """
        with self._lock, self.repo._lock:
            build = self.repo.get_build(build_id)
            _prepend_metadata_priority(build, record_id)
            feedback = list(build.get("metadata_review_feedback") or [])
            feedback.append({
                "record_id": record_id,
                "at": iso_now(),
                "source": "human_requeue",
                "human_decisions": list(feedback_source.get("metadata_decisions") or [])[-20:],
                "metadata": {
                    key: feedback_source.get(key)
                    for fields in self._schema_for(build_id).family_fields().values()
                    for key in fields
                    if key in feedback_source
                },
            })
            build["metadata_review_feedback"] = feedback[-100:]
            self.repo.save_build(build)
        return build

    def rerun_metadata(self, build_id: str, record_id: str, request: dict[str, Any]) -> dict[str, Any]:
        # The snapshot section keeps the manager lock — the read/modify/write
        # discipline _serialize_record_mutation exists for — but the provider
        # call below must NOT run under it: family workers are separate threads
        # that take the same manager lock briefly at task start and at publish,
        # so a lock held across the wait deadlocks them (external review F1;
        # the pattern predates PR #640). Releasing it for the provider section
        # costs nothing in safety: the commit's optimistic reconciliation
        # re-reads the latest rows and build under the lock, merging concurrent
        # writers' edits or deferring a result computed for changed state.
        with self._lock:
            build = self.repo.get_build(build_id)
            records = self.repo.load_records(build_id)
            target = next((record for record in records if record.get("record_id") == record_id), None)
            if target is None:
                raise KeyError(record_id)
            metadata_operation = build.get("metadata_operation")
            # The system-wide activity definition governs: a rerun that ran inline
            # during the main pass, a retry pass, or a record-level handoff would
            # replace the row from a pre-provider snapshot while lock-free tail
            # writers and stale worker completions were still in flight. The
            # priority marker is deliberately NOT a trigger: it outlives the work
            # it announced, so key-existence would defer every later rerun forever;
            # actual activity is what defers.
            metadata_active = _metadata_enrichment_active(build, target) or (
                str(build.get("stage") or "").startswith("metadata_enrichment")
                or (
                    build.get("status") == "running"
                    and isinstance(metadata_operation, dict)
                    and metadata_operation.get("state") == "running"
                )
            )
            if metadata_active:
                return self._defer_rerun_to_active_work(build_id, record_id, target)
            requested_families = request.get("families")
            rerun_groups = self._schema_for(build_id).family_fields()
            families = [str(value) for value in requested_families or [] if str(value) in rerun_groups]
            if not families:
                families = list(rerun_groups)
            # The provider call below runs against this snapshot. Keep the
            # pre-rerun state so the commit can apply the rerun's result only where
            # the live row still agrees with it (see _merge_rerun_result), and so a
            # text/source change during the call defers instead of applying a
            # result computed for the older state.
            pristine = json.loads(json.dumps(target))
            # Clear only non-authoritative fields in the selected families. Human,
            # inherited, and deterministic assertions survive reruns.
            schema = self._schema_for(build_id)
            migrate_record_assertions(target, schema)
            fields_to_reset: set[str] = set()
            for family in families:
                for key in rerun_groups[family]:
                    assertion = current_assertion_by_name(target, key)
                    if assertion is not None and (
                        assertion.authority_status in {"human_confirmed", "human_override"}
                        or assertion.derivation_method in {"inherited", "deterministic"}
                    ):
                        continue
                    fields_to_reset.add(key)
                target.setdefault("metadata_stage_status", {}).pop(family, None)
                target.setdefault("metadata_stage_results", {}).pop(family, None)
                target.setdefault("metadata_execution_ledger", {}).pop(family, None)
            reset_fields_for_evaluation(
                target,
                fields_to_reset,
                schema=schema,
                discard_history=False,
                method="human_requeue",
                reason="Reviewer requested a fresh metadata evaluation.",
            )
            rerun_request = dict(request)
            rerun_request["families"] = families
            rerun_request["_interactive_provider_override"] = True
            rerun_request["_capacity_priority"] = "foreground"
            index = records.index(target)
        # The enrichment (a provider call) runs before the reconcile: the
        # callback merges the enriched snapshot into the CURRENT row, applying
        # only the rerun's own delta, so only that record is committed. It runs
        # WITHOUT the manager lock so concurrent family workers can take it and
        # unrelated manager operations can proceed while the provider waits.
        # The rerun's stage-cache participation ends here too (§4.9): whatever
        # the outcome — applied, deferred, or raised — the client this call may
        # have re-registered after the build's earlier close is folded and
        # released (external review F9). The pre-provider defer path above did
        # not touch the cache and stays outside this boundary.
        try:
            self._enrich_record(
                target,
                build.get("manifest") or {},
                rerun_request,
                previous_text=str(records[index - 1].get("text") or "") if index > 0 else "",
                next_text=str(records[index + 1].get("text") or "") if index + 1 < len(records) else "",
                build_id=build_id,
            )

            stale_source = False
            applied: dict[str, Any] = {}

            def apply_rerun(rows: list[dict[str, Any]]) -> None:
                nonlocal stale_source
                # The optimistic reconciliation may retry this callback against
                # freshly loaded rows when a concurrent writer fails its
                # current-state check. Attempt-local state resets on every
                # invocation so only the attempt that actually commits decides
                # the response and the priority queue.
                stale_source = False
                applied.clear()
                row = next((candidate for candidate in rows if candidate.get("record_id") == record_id), None)
                if row is None:
                    raise KeyError(record_id)
                if _rerun_result_stale(row, pristine):
                    # The record's documentary identity or text changed while the
                    # provider call was in flight: this result describes the older
                    # state and must not be applied. Defer below instead.
                    stale_source = True
                    return
                merged = _merge_rerun_result(row, target, pristine, families, schema)
                if merged != row:
                    # Content moved, so the revision moves with it: any worker
                    # snapshot taken earlier now fails the source-match guard
                    # instead of merging stale state over this result.
                    merged["record_revision"] = declared_record_revision(row, operation="merging the rerun result into the record") + 1
                row.clear()
                row.update(merged)
                applied.clear()
                applied.update(row)

            self._bounded_review_delta(build_id, apply_rerun)
            if stale_source:
                return self._defer_rerun_to_active_work(build_id, record_id, pristine)
            note_record_metadata(build_id, record_id, "record_completed")
            return applied or target
        finally:
            self._close_stage_cache(build_id)
