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

"""Build lifecycle and provider session management: create/resume, second opinions, recheck, autonomous runs.

Starting, resuming, and switching the LLM provider profile of a build; second-opinion
and recheck workflows for blind review; transport-error retry with backoff; and
autonomous (unattended) run start/settle. Moved verbatim out of PdfCorpusBuildManager
as a mixin (see corpus_review_actions.py's module docstring for why a mixin, not free
functions, is the right tool for a cluster that calls a dozen-plus other self.*
members).

`create` and `preview_schema_group` were NOT moved here despite being part of the same
originally-planned cluster: both reference CORPUS_PROFILES/PROFILE_VERSION (`create`)
or build_group_prompt/response_model_for/SchemaNotFound in a way still entangled with
corpus_builder.py's own module-level constants -- left in place for the same
circular-import reason documented during the 0.70 decomposition for validate_records/
_refresh_workflow_fields.
"""

from __future__ import annotations

import json
import time
import urllib.request
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from .. import experiment
from ..autonomous import Policy as AutonomousPolicy
from ..autonomous import may_accept, settle_record
from ..concurrency import provider_limit
from ..config import settings
from ..enrichment_ledger import RECHECK, RECHECK_SEAL
from ..error_severity import severity as error_severity
from ..field_assertions import (
    create_unresolved_assertion,
    project_record_assertions,
    reset_fields_for_evaluation,
)
from ..models import PdfCorpusRecordSizing
from ..operation_events import note_corpus_generation_progress, note_model_activity
from ..record_revision import declared_record_revision
from ..reviewer_context import current_reviewer
from .corpus_llm_helpers import (
    _is_transport_error,
    _validate_execution_budget,
)
from .corpus_record_quality import iso_now
from .corpus_review_actions import _serialize_record_mutation
from .corpus_review_state import _sync_record_metadata_state
from .corpus_reviewer_helpers import _human_touched
from .stage_cache import invalidate_stage_cache_state


def _same_label(a: Any, b: Any) -> bool:
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


# The LLM trace journal (llm_trace.jsonl) records one start event and one completion event
# per model call; the reader joins them by (epoch, call_id). The join key needs the epoch
# because call_id is "{build_id}:{sequence}" and the sequence restarts at every API
# restart, so ids from different processes can collide inside one build's journal. The
# epoch is generated once per process; events from a dead process' epoch are never joined
# with a live process' calls, and an incomplete start from an older epoch reads as
# "interrupted" rather than silently adopting a later completion.
PROCESS_EPOCH = uuid.uuid4().hex

# Diagnostic retention caps (plan §7 W3). The entry cap keeps the historical 250-call
# horizon; the byte cap bounds prompt-heavy journals. Both are enforced at append time by
# compacting only when over cap. Compaction evicts down to a lower watermark (three
# quarters of the cap) rather than to the cap itself, so one rewrite buys a quarter-cap of
# further appends before the next rewrite binds: without that gap, every append past the
# cap would rewrite the whole journal — bounded, but per-event, which is exactly the
# write amplification this increment removes. The byte default derives from the I0
# baseline measurement of trace entry volumes (plan §14); calls are kilobyte-scale but
# prompt-embedding entries carry rendered source text.
LLM_TRACE_CALL_CAP = 250
LLM_TRACE_BYTE_CAP = 16 * 1024 * 1024
LLM_TRACE_KEEP_WATERMARK_FRACTION = 3 / 4


def _join_trace_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Join journal events into the legacy per-call entry shape the diagnostics UI consumes.

    Starts and completions pair within their own (epoch, call_id). An orphan completion
    (no start in the same epoch) is ignored. A start without a completion reads as
    "running" when its epoch is this process and "interrupted" otherwise — a call that
    died with its process must stay visibly unfinished rather than look completed.
    """
    calls: list[dict[str, Any]] = []
    index: dict[tuple[str, str], dict[str, Any]] = {}
    for event in events:
        kind = event.get("kind")
        key = (str(event.get("epoch") or ""), str(event.get("call_id") or ""))
        if kind == "start":
            call = {"start": event, "completion": None}
            calls.append(call)
            index[key] = call
        elif kind in ("complete", "failed"):
            call = index.get(key)
            if call is not None and call["completion"] is None:
                call["completion"] = event
    joined: list[dict[str, Any]] = []
    for call in calls:
        start = call["start"]
        entry = {name: value for name, value in start.items() if name not in ("kind", "epoch")}
        completion = call["completion"]
        if completion is not None:
            for name in ("raw_response", "validated_response", "finished_at"):
                if completion.get(name) is not None:
                    entry[name] = completion[name]
            entry["error"] = completion.get("error")
            entry["status"] = "failed" if completion.get("error") else "complete"
        else:
            entry["status"] = "running" if str(start.get("epoch") or "") == PROCESS_EPOCH else "interrupted"
        joined.append(entry)
    return joined


def _select_trace_events_to_keep(
    events: list[dict[str, Any]],
    *,
    current_epoch: str,
    keep_call_watermark: int,
    keep_byte_watermark: int,
) -> list[dict[str, Any]]:
    """Choose journal events to survive a compaction, newest completed calls first.

    Triggering happens at the caps (the caller decides); this function evicts down to
    the lower watermarks, so one compaction buys roughly a quarter-cap of appends
    before the next one binds. Without the watermark gap, every append past the cap
    would rewrite the whole journal — bounded, but not rare, which defeats the
    purpose.

    Keeps: the newest completed calls down to the watermarks, and every incomplete
    start from the current process epoch (in-flight calls are bounded and must never
    be evicted mid-call). Drops: completed calls beyond the watermarks (oldest
    first), and incomplete starts from older epochs (their processes are gone; they
    read as "interrupted" only until this compaction). Returns the kept events in
    original order.
    """
    calls: list[dict[str, Any]] = []
    index: dict[tuple[str, str], dict[str, Any]] = {}
    for event in events:
        kind = event.get("kind")
        key = (str(event.get("epoch") or ""), str(event.get("call_id") or ""))
        if kind == "start":
            call = {"start": event, "completion": None}
            calls.append(call)
            index[key] = call
        elif kind in ("complete", "failed"):
            call = index.get(key)
            if call is not None and call["completion"] is None:
                call["completion"] = event

    def event_bytes(call: dict[str, Any]) -> int:
        return len(
            json.dumps(call["start"], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            + (
                json.dumps(call["completion"], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                if call["completion"] is not None
                else b""
            )
        )

    completed = [call for call in calls if call["completion"] is not None]
    running_current = [
        call
        for call in calls
        if call["completion"] is None and str(call["start"].get("epoch") or "") == current_epoch
    ]
    # Start from the newest completed calls and walk backwards until a watermark binds.
    kept_completed: list[dict[str, Any]] = []
    retained_bytes = sum(event_bytes(call) for call in running_current)
    for call in reversed(completed):
        size = event_bytes(call)
        if len(kept_completed) >= keep_call_watermark or (
            retained_bytes + size > keep_byte_watermark and kept_completed
        ):
            break
        kept_completed.append(call)
        retained_bytes += size
    keep_ids = {id(call) for call in kept_completed} | {id(call) for call in running_current}
    keep: list[dict[str, Any]] = []
    for call in calls:
        if id(call) not in keep_ids:
            continue
        keep.append(call["start"])
        if call["completion"] is not None:
            keep.append(call["completion"])
    return keep


class BuildLifecycleMixin:
    """Mixin members declared here exist on PdfCorpusBuildManager, not on this mixin itself.

    See corpus_review_actions.py's identical block for the full explanation of why these
    stubs exist. The method stubs are wrapped in `if TYPE_CHECKING:` deliberately: a bare
    `def name(self): ...` at class-body level (not guarded) would be a real, empty method
    at runtime, and since Python's MRO resolves left-to-right across
    PdfCorpusBuildManager's base classes, a stub here for a name whose REAL implementation
    lives in a mixin listed LATER in `class PdfCorpusBuildManager(BuildLifecycleMixin,
    ReviewActionsMixin, EnrichmentRerunsMixin):` would silently shadow it -- exactly what
    happened to `rerun_metadata_enrichment` (real implementation in EnrichmentRerunsMixin)
    the first time this file was written without the guard: calling it silently no-opped
    instead of running, breaking 7 tests with no import error or type error to catch it.
    `TYPE_CHECKING` is always False at runtime, so these defs never execute and never
    become real attributes; mypy still evaluates them (it treats TYPE_CHECKING as True)
    and gets the same signatures as before. Bare attribute annotations (`repo: Any`, with
    no `=` assignment) do not have this problem -- they never create a runtime attribute
    either way -- but are kept inside the same guard for consistency.
    """

    if TYPE_CHECKING:
        repo: Any
        _lock: Any
        _cache_lock: Any
        _executor: Any
        _ledger: Any
        _cancel: set[str]
        _runtime_requests: dict[str, dict[str, Any]]
        _llm_inflight: dict[str, dict[int, dict[str, Any]]]
        _llm_call_sequence: int
        _llm_trace_stats: dict[str, dict[str, Any]]
        _telemetry_buffers: dict[str, dict[str, Any]]
        _telemetry_flush_warning_builds: set[str]
        _stage_cache_clients: dict[str, Any]
        _write_state_generation: int
        _loaded_models_cache: tuple[float, str, set[str]]
        _provider_epoch: dict[str, int]
        _schemas: Any

        def _cancelled(self, build_id: str) -> bool: ...
        def invalidate_fingerprint_memos(self) -> None: ...
        def _update(self, build_id: str, **changes: Any) -> dict[str, Any]: ...
        def _increment_metric(self, build_id: str, key: str, amount: int = 1) -> None: ...
        def _validate_record_states(self, build: dict[str, Any], records: list[dict[str, Any]]) -> None: ...
        def _profile_for(self, build_id: str) -> dict[str, Any]: ...
        def _schema_for(self, build_id: str) -> Any: ...
        def _run(self, build_id: str, request: dict[str, Any], resume: bool = False) -> None: ...
        def _close_stage_cache(self, build_id: str) -> None: ...
        def publish(self, build_id: str, *, require_acceptance: bool = True, accept_unreviewed: bool = False) -> dict[str, Any]: ...
        def rerun_metadata_enrichment(self, build_id: str, request: dict[str, Any]) -> dict[str, Any]: ...
        def _chat_json(
            self,
            request: dict[str, Any],
            prompt: str,
            *,
            response_model: type[BaseModel],
            max_tokens: int = 4096,
            schema_name: str = "derridai_corpus",
            attempts: int = 2,
            build_id: str = "",
        ) -> dict[str, Any]: ...


    def reset_in_memory_state(self) -> None:
        """Drop live cancel/runtime maps after the corpus tree has been deleted."""
        with self._lock:
            self._cancel.clear()
            self._runtime_requests.clear()
            self._llm_trace_stats.clear()
            # Buffered telemetry describes builds whose files are gone.
            self._telemetry_buffers.clear()
            # The per-build stage-cache clients and flush-failure markers
            # describe the deleted tree just as the buffers do (F07), and the
            # write-state generation moves forward (F19) so anything still
            # stamped against the dying tree is refused rather than landing on
            # rebuilt state.
            self._telemetry_flush_warning_builds.clear()
            self._stage_cache_clients.clear()
            self._write_state_generation += 1

    def invalidate_corpus_write_state(self) -> None:
        """Forget write counters, fingerprint memos, and trace counters after an external tree replacement.

        An administrative restore replaces the corpus tree on disk under this
        long-lived repository. The in-memory per-Record write counters and
        pass-learning fingerprint memos then describe content that no longer
        exists, and keeping them could let pre-restore derivations be reused
        for restored Records. The per-build LLM trace journal counters are
        in-memory derivations of the journal file the same way: a restore
        replaces that file, so the counters are cleared too (the nuke path
        already clears them via reset_in_memory_state). Buffered build.json
        telemetry is derived state the same way once more: a flush landing
        after the restore would apply pre-restore values to restored builds,
        so the buffers are cleared as well. The per-build stage-cache clients
        are the same class of disposable derived state as the buffers (F07):
        a client keeps the policy, counters, and access ledger of the tree it
        was created against, so a same-ID restored build could otherwise
        inherit stale state — the clients and their flush-failure markers are
        dropped too. The write-state generation moves forward under the same
        lock (F19): buffers stamped against the dying tree are then refused by
        the flush's generation check instead of landing on the restored tree,
        and post-hook creations get the fresh generation. The Corpus Builder
        stage cache is disposable derived state once more: a restore or
        destructive reset replaces its store file under the live process, so
        the in-memory access ledgers are cleared too — clearing only ever
        means a colder cache and a forced reseed, never lost scholarship.
        Call this immediately AFTER replacing the tree (seal BEFORE it with
        ``seal_corpus_write_state``); clearing the state only ever forces
        recomputation, a reseed from disk, or a dropped (disposable)
        telemetry delta.
        """
        self.repo.invalidate_record_write_tokens()
        self.invalidate_fingerprint_memos()
        with self._lock:
            self._llm_trace_stats.clear()
            self._telemetry_buffers.clear()
            self._telemetry_flush_warning_builds.clear()
            self._stage_cache_clients.clear()
            self._write_state_generation += 1
        invalidate_stage_cache_state()

    def seal_corpus_write_state(self) -> None:
        """Seal the write state BEFORE replacing the corpus tree (F07, F19).

        The administrative restore and the destructive reset replace the tree
        on disk under the live process. Calling this seal immediately BEFORE
        the replacement blocks on the manager lock, so an in-flight telemetry
        flush finishes against the still-present old tree first. It then drops
        the derived state that could describe the dying tree — buffered
        telemetry, flush-failure markers, and per-build stage-cache clients —
        and moves the write-state generation forward, so anything still
        stamped against the old tree (e.g. a buffer a worker created just
        before the seal) is refused by the flush's generation check instead of
        landing on the replacement. The store-side access ledgers are dropped
        through ``invalidate_stage_cache_state()`` rather than flushed:
        flushing would write timestamps against a tree that is about to be
        replaced.

        Call ``invalidate_corpus_write_state()`` AFTER the replacement
        completes (or ``reset_in_memory_state()`` where the tree is deleted).
        Generation bumps are idempotent for callers that run both hooks.
        """
        with self._lock:
            self._telemetry_buffers.clear()
            self._telemetry_flush_warning_builds.clear()
            self._stage_cache_clients.clear()
            self._write_state_generation += 1
        invalidate_stage_cache_state()


    def _mark_interrupted(self) -> None:
        listing = self.repo.list_builds(offset=0, limit=10000)
        for build in listing["items"]:
            changed = False
            operation = build.get("metadata_operation")
            if isinstance(operation, dict) and operation.get("state") in {"queued", "running", "cancelling"}:
                operation.update({
                    "state": "failed", "finished_at": iso_now(),
                    "error": "Metadata execution was interrupted by an API restart. Retry or resume to continue from saved checkpoints.",
                })
                changed = True
            if build.get("status") in {"queued", "running"}:
                build["interrupted_stage"] = build.get("stage")
                build["status"] = "interrupted"
                build["stage"] = "interrupted"
                build["resumable"] = True
                build["error"] = "Build execution was interrupted by an API restart. Completed checkpoints were preserved; resume to continue."
                build["finished_at"] = iso_now()
                changed = True
            if changed:
                self.repo.save_build(build)


    def _latest_runtime_request(self, build_id: str, fallback: dict[str, Any]) -> dict[str, Any]:
        if not build_id:
            return dict(fallback)
        with self._lock:
            current = self._runtime_requests.get(build_id)
            resolved = dict(current) if isinstance(current, dict) and current else dict(fallback)
            if "_capacity_priority" in fallback:
                resolved["_capacity_priority"] = fallback["_capacity_priority"]
            return resolved

    def _effective_metadata_concurrency(
        self, build_id: str, request: dict[str, Any], *, epoch_at_start: int | None = None,
    ) -> int:
        """The provider concurrency that metadata admissions should use right now.

        A provider switch carries the new limit into the runtime request, so a
        plain read follows a mid-pass switch: the scheduler window, pool
        ceilings, and reported metric can track the new limit live while
        in-flight requests finish on the old provider.

        Retry and rerun workers pin the epoch they started under. Until a
        switch moves that epoch, the operation's own request governs; when it
        omits ``max_concurrent_requests``, the persisted build request supplies
        the value instead of silently dropping to one slot. Once the epoch
        moves, the switched-to limit governs subsequent admissions.
        """
        with self._lock:
            if epoch_at_start is not None and self._provider_epoch.get(build_id, 0) == epoch_at_start:
                value: object = request.get("max_concurrent_requests")
                if value in (None, ""):
                    stored = self.repo.get_build(build_id).get("request")
                    value = stored.get("max_concurrent_requests") if isinstance(stored, dict) else None
                return provider_limit(value)
            return provider_limit(self._latest_runtime_request(build_id, request).get("max_concurrent_requests"))

    def _interactive_llm_request(self, build_id: str, override: dict[str, Any] | None = None) -> dict[str, Any]:
        """Resolve a user-triggered LLM call without replacing it with build runtime state.

        Build workers intentionally follow the latest build-level provider switch. Interactive
        actions are different: the provider/model selected in the dialog is authoritative for
        that invocation. Build policy/budgets are inherited only for keys the action did not
        provide.
        """
        build = self.repo.get_build(build_id) if build_id else {}
        base = self._latest_runtime_request(build_id, dict(build.get("request") or {})) if build_id else {}
        chosen = {k: v for k, v in dict(override or {}).items() if v is not None}
        if not chosen:
            return dict(base)
        merged = dict(base)
        merged.update(chosen)
        return merged


    def switch_provider_profile(self, build_id: str, request: dict[str, Any]) -> dict[str, Any]:
        """Change the provider used by metadata tasks scheduled after this point.

        In-flight requests are intentionally not interrupted. The execution ledger
        records the actual provider/model for every family, so mixed-model builds
        remain auditable. Resolved credentials are kept only in memory.

        Concurrency travels with the switch: the router resolves an omitted value
        to the switched-to profile's cap (clamping an explicit value to it), and
        the effective value is merged into the runtime request and recorded in the
        public build request like the other provider keys. When no server profile
        is resolved and the client omits it, the build keeps its current value.
        A running scheduler picks the merged value up live: its pending window and
        reported metadata_concurrency metric follow the switch without restarting
        the build (see _effective_metadata_concurrency).
        """
        # The provider switch is a read-modify-write of build.json. Reading the
        # build outside the lock and writing it back after could clobber a
        # concurrent write (or be clobbered by one), so the read, the validation,
        # and the merge all happen under the same manager+repository double lock
        # as _update.
        with self._lock, self.repo._lock:
            build = self.repo.get_build(build_id)
            if build.get("status") == "published":
                raise ValueError("Published builds are immutable; create a new build instead.")
            profile_id = str(request.get("provider_profile_id") or "").strip()
            if not profile_id:
                raise ValueError("Choose an LLM provider profile.")
            prior = dict(self._runtime_requests.get(build_id) or {})
            # Preserve corpus-build policy/budgets while replacing only provider
            # configuration and optional escalation provider.
            merged = dict(prior) if prior else dict(build.get("request") or {})
            for key in ("provider", "model", "base_url", "api_key", "generation", "max_concurrent_requests", "provider_profile_id", "review_provider_profile_id", "_review_provider"):
                if key in request:
                    merged[key] = request[key]
                elif key in {"review_provider_profile_id", "_review_provider"} and key in merged and key not in request:
                    merged.pop(key, None)
            self._runtime_requests[build_id] = merged
            self._provider_epoch[build_id] = self._provider_epoch.get(build_id, 0) + 1
            public = dict(build.get("request") or {})
            for key in ("provider", "model", "base_url", "generation", "max_concurrent_requests", "provider_profile_id", "review_provider_profile_id"):
                if key in merged:
                    public[key] = merged[key]
                elif key in {"review_provider_profile_id"} and key in public:
                    public.pop(key, None)
            public.pop("api_key", None)
            public.pop("_review_provider", None)
            build["request"] = public
            build["provider"] = merged.get("provider") or build.get("provider")
            build["model"] = merged.get("model") or build.get("model")
            history = list(build.get("provider_profile_history") or [])
            history.append({
                "at": iso_now(), "provider_profile_id": profile_id,
                "provider": build.get("provider"), "model": build.get("model"),
                "metadata_completed": int(build.get("metadata_completed") or 0),
                "note": "Applies to newly scheduled metadata tasks; in-flight requests continue unchanged.",
            })
            build["provider_profile_history"] = history[-50:]
            self.repo.save_build(build)
        return build


    def resume(
        self, build_id: str, request: dict[str, Any], *,
        resolve_provider: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            return self._resume_locked(build_id, request, resolve_provider=resolve_provider)

    def _resume_locked(
        self, build_id: str, overrides: dict[str, Any], *,
        resolve_provider: Callable[[dict[str, Any]], dict[str, Any]] | None,
    ) -> dict[str, Any]:
        build = self.repo.get_build(build_id)
        if build.get("status") in {"queued", "running"}:
            # Resume is intentionally idempotent while work is active. Stale
            # clients can safely repeat the action without creating a second
            # worker or surfacing an HTTP 422 for an operation already underway.
            return build
        if build.get("status") in {"published"}:
            raise ValueError("Published builds are immutable; create a new build instead.")
        operation = (
            dict(build.get("metadata_operation") or {})
            if isinstance(build.get("metadata_operation"), dict)
            else {}
        )
        if operation.get("state") in {"queued", "running", "cancelling"}:
            # A build that is no longer active cannot still have a live metadata
            # operation. Older failure paths could leave this child state stuck
            # as "running", which made an otherwise resumable failed build
            # impossible to restart. Close that orphaned operation in place and
            # let the normal checkpoint-aware resume path continue.
            if build.get("status") in {"failed", "interrupted", "cancelled", "blocked"}:
                operation.update(
                    {
                        "state": "failed",
                        "finished_at": iso_now(),
                        "error": (
                            operation.get("error")
                            or "The parent build stopped before this metadata operation settled; resume will continue from saved checkpoints."
                        ),
                    }
                )
                build["metadata_operation"] = operation
                self.repo.save_build(build)
            else:
                raise ValueError("Wait for the active metadata operation to finish before resuming.")
        request = dict(build.get("request") or {})
        for key, value in overrides.items():
            if value is None:
                continue
            if key in {"stage_limits", "stage_timeouts", "record_sizing", "generation"} and isinstance(value, dict):
                request[key] = {**(request.get(key) or {}), **value}
            else:
                request[key] = value
        if resolve_provider is not None:
            request = resolve_provider(request)
        if "record_sizing" in overrides:
            PdfCorpusRecordSizing.model_validate(request.get("record_sizing") or {})
        _validate_execution_budget(request)

        # A resume is also the supported way to recover a blocked build with a
        # better model, larger context, or different stage budgets. Persist the
        # new public execution contract so Operations and provenance describe the
        # run that actually completed, while keeping secrets out of build.json.
        public_request = {k: v for k, v in request.items() if k not in {"api_key", "_review_provider", "review_provider"}}
        attempts = list(build.get("resume_history") or [])
        attempts.append({
            "at": iso_now(), "previous_status": build.get("status"),
            "previous_stage": build.get("interrupted_stage") or build.get("stage"),
            "provider": request.get("provider") or build.get("provider"), "model": request.get("model") or build.get("model"),
        })
        build["resume_history"] = attempts[-50:]
        build["provider"] = request.get("provider") or build.get("provider") or "ollama"
        build["model"] = request.get("model") or build.get("model")
        build["request"] = public_request
        build["status"] = "queued"
        build["stage"] = "resuming"
        build["error"] = None
        build["resumable"] = True
        build["finished_at"] = None
        build["cancel_requested"] = False
        build["pause_requested"] = False
        build["paused"] = False
        build["metadata_settle_requested"] = False
        build["operation_hidden"] = False
        with self._lock:
            self._cancel.discard(build_id)

        # If the previous attempt reached a topology guard (for example, a long
        # book returned valid-but-empty boundary arrays), successful-window caches
        # are not useful: retry the segmentation topology with the new settings.
        unresolved = list(build.get("segmentation_unresolved_regions") or [])
        build["retrying_segmentation"] = bool(build.get("segmentation_blocked"))
        if any(str(item.get("kind") or "").startswith("topology_guard") for item in unresolved if isinstance(item, dict)):
            self.repo.save_checkpoint(build_id, "segmentation_state", {})
            self.repo.save_checkpoint(build_id, "reconciliation_state", {})
            self.repo.save_checkpoint(build_id, "boundaries_partial", [])
        self.repo.save_build(build)
        with self._lock:
            self._runtime_requests[build_id] = dict(request)
        try:
            self._executor.submit(self._run, build_id, request, True)
        except Exception as exc:
            self._update(
                build_id, status="failed", stage="failed", finished_at=iso_now(),
                error=f"Unable to resume build execution: {exc}", resumable=True,
            )
            self._runtime_requests.pop(build_id, None)
            raise
        return build


    def confirm_manifest(self, build_id: str, request: dict[str, Any]) -> dict[str, Any]:
        """Confirm the document-level contract and continue into segmentation.

        Book-level bibliographic/page structure is deliberately reviewed before it
        can influence hundreds of records. Confirmation records the exact manifest
        revision and then resumes from the persisted manifest checkpoint.
        """
        build = self.repo.get_build(build_id)
        if build.get("status") in {"queued", "running"}:
            raise ValueError("Wait for the document-analysis stage to finish before confirming its manifest.")
        if build.get("status") == "published":
            raise ValueError("Published builds are immutable.")
        manifest = build.get("manifest")
        if not isinstance(manifest, dict) or not manifest:
            manifest = self.repo.load_checkpoint(build_id, "manifest")
        if not isinstance(manifest, dict) or not manifest:
            raise ValueError("This build does not yet have a document manifest to confirm.")
        build["manifest_confirmed_at"] = iso_now()
        build["manifest_confirmed_revision"] = int(build.get("manifest_revision") or 1)
        build["status"] = "awaiting_manifest_review"
        build["stage"] = "document_review"
        self.repo.save_build(build)
        return self.resume(build_id, request)


    def _request_second_opinion(self, build_id: str, record: dict[str, Any], field: str, value: Any) -> None:
        """Mark some decisions to be labelled again by a different reviewer, who will not see this answer."""
        reviewer = current_reviewer.get()
        if not reviewer or value in (None, "", []) or not experiment.needs_second_opinion(str(record.get("record_id") or ""), field, self._experiment_rate(build_id, "iaa_rate")):
            return
        # A later edit by the first reviewer replaces the answer, so an earlier second opinion no longer compares like with like.
        record.setdefault("second_opinion", {})[field] = {"first_reviewer": reviewer}


    def pending_second_opinions(self, build_id: str) -> list[dict[str, Any]]:
        """Fields the current reviewer is asked to label without seeing the first reviewer's answer."""
        me = current_reviewer.get()
        if not me:
            return []
        out = []
        for record in self.repo.load_records(build_id):
            for field, item in (record.get("second_opinion") or {}).items():
                if isinstance(item, dict) and not item.get("done") and item.get("first_reviewer") and item["first_reviewer"] != me:
                    out.append({"record_id": record.get("record_id"), "field": field, "text": record.get("text"), "page_start": record.get("page_start"), "page_end": record.get("page_end")})
        return out


    @_serialize_record_mutation
    def submit_second_opinion(self, build_id: str, record_id: str, field: str, value: Any) -> dict[str, Any]:
        me = current_reviewer.get()
        records = self.repo.load_records(build_id)
        record = next((r for r in records if r.get("record_id") == record_id), None)
        if record is None:
            raise KeyError(record_id)
        item = (record.get("second_opinion") or {}).get(field)
        if not isinstance(item, dict) or item.get("done") or not me or item.get("first_reviewer") == me:
            raise ValueError("There is no second opinion for you to give on this field.")
        agreed = self._log_second_opinion(build_id, record, field, value, item)
        # A single-record answer writes a single record: the delta path keeps the
        # rest of the store (and the JSONL projection) untouched (plan W4).
        self.repo.update_record(build_id, record)
        return {"record_id": record_id, "field": field, "agreed": agreed}


    def _log_second_opinion(self, build_id: str, record: dict[str, Any], field: str, value: Any, item: dict[str, Any]) -> bool:
        first = record.get(field)
        agreed = _same_label(first, value)
        self._ledger.append(
            "second_label", model="", field=field, build_id=build_id, record_id=str(record.get("record_id") or ""), value=first, new_value=value,
            agreed=agreed, first_reviewer=item["first_reviewer"], severity=None if agreed else error_severity(first, value),
        )
        item["done"] = True
        item["agreed"] = agreed
        return agreed


    def _experiment_rate(self, build_id: str, key: str) -> float:
        build = self.repo.get_build(build_id)
        for source in (build.get("experiment"), build.get("request")):
            if isinstance(source, dict) and source.get(key):
                return float(source[key])
        return 0.0


    def _recheck_rate(self, build_id: str) -> float:
        return self._experiment_rate(build_id, "recheck_rate")


    def _schedule_recheck(self, build_id: str, record: dict[str, Any], field: str, value: Any) -> None:
        """Pick some of a reviewer's decisions to be asked again later, blind."""
        if value in (None, "", []) or not experiment.is_recheck(str(record.get("record_id") or ""), field, self._recheck_rate(build_id)):
            return
        build = self.repo.get_build(build_id)
        due = int(build.get("human_decision_count") or 0) + experiment.RECHECK_SPACING
        record.setdefault("recheck_scheduled", {})[field] = {"due": due, "reviewer": current_reviewer.get()}


    def _reopen_due_rechecks(self, build_id: str, records: list[dict[str, Any]], just_decided: dict[str, Any], profile: dict[str, Any]) -> None:
        """Count this decision, then reopen, blind, any earlier decision whose turn has come."""
        # The decision count is a read-modify-write; take the same double lock as
        # _update so a concurrent decision or telemetry write cannot lose this
        # increment or be overwritten by it. The rest of this method touches
        # records and the ledger, not build.json, so it stays outside the lock.
        with self._lock, self.repo._lock:
            build = self.repo.get_build(build_id)
            count = int(build.get("human_decision_count") or 0) + 1
            build["human_decision_count"] = count
            self.repo.save_build(build)
        for record in records:
            scheduled = record.get("recheck_scheduled")
            if record is just_decided or not isinstance(scheduled, dict):
                continue
            for field, item in list(scheduled.items()):
                if not isinstance(item, dict) or int(item.get("due") or 0) > count:
                    continue
                self._ledger.append(RECHECK_SEAL, model="", field=field, build_id=build_id, record_id=str(record.get("record_id") or ""), value=record.get(field), reviewer=str(item.get("reviewer") or ""))
                for entry in record.get("metadata_decisions") or []:
                    if isinstance(entry, dict) and entry.get("field") == field:
                        entry["value"] = None  # the earlier answer must not travel with the record
                        entry["sealed"] = True
                schema = self._schema_for(build_id)
                reset_fields_for_evaluation(
                    record,
                    [field],
                    schema=schema,
                    discard_history=True,
                    method="human_recheck",
                    reason="",
                )
                create_unresolved_assertion(
                    record,
                    field,
                    schema=schema,
                    derivation_method="other",
                    evaluation_status="not_evaluated",
                    method="human_recheck",
                    reason="",
                    legacy_metadata={
                        "recheck": True,
                        "reason_code": "recheck",
                        "auto_populated": False,
                    },
                )
                project_record_assertions(record)
                del scheduled[field]
                record["accepted"] = False
                record["needs_review"] = True
                _sync_record_metadata_state(record, profile)


    def _score_recheck(self, build_id: str, record: dict[str, Any], field: str, value: Any, prior_status: dict[str, Any]) -> bool:
        """If this decision answers a re-check, log whether it matches the first answer and reveal that answer."""
        if not prior_status.get("recheck"):
            return False
        record_id = str(record.get("record_id") or "")
        first = self._ledger.sealed_value(build_id, record_id, field, RECHECK_SEAL)
        agreed = first == value
        first_reviewer = self._ledger.sealed_value(build_id, record_id, field, RECHECK_SEAL, column="reviewer")
        # Self-consistency only means something when the same person answers both times.
        self._ledger.append(RECHECK, model="", field=field, build_id=build_id, record_id=record_id, value=first, new_value=value, agreed=agreed, first_reviewer=first_reviewer or "", same_reviewer=(first_reviewer or "") == current_reviewer.get(), severity=None if agreed else error_severity(first, value))
        record.setdefault("recheck_results", {})[field] = {"first": first, "second": value, "agreed": agreed}
        return True


    _TRANSPORT_PAUSES = (3.0, 8.0, 15.0)


    def _with_transport_retry(self, build_id: str, call: Callable[..., str], **kwargs: Any) -> str:
        """Run a model call, retrying with a growing pause when the connection itself fails.

        Restarting Ollama, or a model load being abandoned by whoever asked for it, drops every request waiting on
        it. Trying at once meets the same closed door, so wait a few seconds; a build should not fall back to a
        degraded result because a server was busy starting.
        """
        pauses = self._TRANSPORT_PAUSES
        for attempt in range(len(pauses) + 1):
            try:
                return call(**kwargs)
            except Exception as exc:  # noqa: BLE001 - classified below; anything else is re-raised untouched
                if attempt >= len(pauses) or not _is_transport_error(exc):
                    raise
                if build_id:
                    self._increment_metric(build_id, "transport_retries")
                deadline = time.monotonic() + pauses[attempt]
                while time.monotonic() < deadline:
                    if build_id and self._cancelled(build_id):
                        raise InterruptedError("Corpus build cancelled") from exc
                    time.sleep(0.25)
        raise RuntimeError("unreachable")  # pragma: no cover


    def _llm_trace_start(
        self,
        build_id: str,
        *,
        call_id: str,
        schema_name: str,
        role: str,
        attempt: int,
        provider: str,
        model: str,
        prompt: str,
        response_schema: dict[str, Any],
        generation: Any,
        max_tokens: int,
    ) -> None:
        """Persist the exact rendered prompt for an administrator-inspectable model call.

        Credentials and connection details are deliberately excluded. The trace is
        build-local provenance, not canonical scholarly evidence.

        The journal is append-only: one start event per call, one completion event when
        the call ends, joined by (epoch, call_id) at read time. No whole-file rewrite
        happens per event; compaction runs only when the retention caps bind.
        """
        if not build_id or not call_id:
            return
        # Preserve the legacy validation: a trace for a build that no longer exists must
        # fail loudly here rather than recreate an orphan journal directory.
        self.repo.get_build(build_id)
        generation_payload = (
            generation.model_dump(mode="json")
            if hasattr(generation, "model_dump")
            else {}
        )
        event = {
            "epoch": PROCESS_EPOCH,
            "call_id": call_id,
            "kind": "start",
            "schema_name": schema_name,
            "role": role,
            "attempt": attempt,
            "provider": provider,
            "model": model,
            "prompt": prompt,
            "response_schema": response_schema,
            "generation": generation_payload,
            "max_tokens": max_tokens,
            "started_at": iso_now(),
        }
        with self._lock:
            appended = self.repo.append_llm_trace_event(build_id, event)
            self._note_trace_append(build_id, appended, started=True)

    def _note_trace_append(self, build_id: str, appended_bytes: int, *, started: bool) -> None:
        """Track journal size in memory so appends stay O(1) and caps bind without reads.

        The per-build counters initialize lazily on first use in this process: one
        journal read seeds the event count, start count, and byte size, so a resumed
        build's retained history counts toward the caps instead of restarting the
        count at zero. After that, appends are pure arithmetic until a cap binds.
        """
        stats = self._llm_trace_stats.get(build_id)
        if stats is None:
            # Seed from the journal. The read happens after the current event was
            # appended, so the seed already includes it and the increment below is
            # skipped on this path — otherwise the very first append would be
            # double-counted and the cap would bind one event late.
            events = self.repo.read_llm_trace_journal(build_id)
            journal_path = self.repo.llm_trace_journal_path(build_id)
            stats = {
                "events": len(events),
                "bytes": journal_path.stat().st_size if journal_path.exists() else 0,
                "starts": sum(1 for event in events if event.get("kind") == "start"),
            }
            self._llm_trace_stats[build_id] = stats
        else:
            stats["events"] += 1
            stats["bytes"] += appended_bytes
            if started:
                stats["starts"] += 1
        if stats["starts"] > LLM_TRACE_CALL_CAP or stats["bytes"] > LLM_TRACE_BYTE_CAP:
            self._compact_trace_journal(build_id)

    def _compact_trace_journal(self, build_id: str) -> None:
        """Rewrite the journal when a cap binds: bounded, rare, and never per event.

        Runs under the manager lock (the caller holds it). Keeps the newest completed
        calls down to the watermark (three quarters of the cap) and every in-flight
        start of this process; drops older completed calls first and incomplete starts
        from dead processes. The watermark gap means the next cap binding is roughly a
        quarter-cap of appends away, so compaction stays rare even for builds that
        outgrow the caps.
        """
        events = self.repo.read_llm_trace_journal(build_id)
        watermark_calls = max(1, int(LLM_TRACE_CALL_CAP * LLM_TRACE_KEEP_WATERMARK_FRACTION))
        watermark_bytes = max(1024, int(LLM_TRACE_BYTE_CAP * LLM_TRACE_KEEP_WATERMARK_FRACTION))
        keep = _select_trace_events_to_keep(
            events,
            current_epoch=PROCESS_EPOCH,
            keep_call_watermark=watermark_calls,
            keep_byte_watermark=watermark_bytes,
        )
        if len(keep) == len(events):
            return
        self.repo.compact_llm_trace_journal(build_id, keep)
        stats = self._llm_trace_stats.get(build_id)
        if stats is not None:
            stats["events"] = len(keep)
            # Reset the start count to what the compacted journal actually holds.
            # Leaving it at the pre-compaction value would re-trigger compaction on
            # every following append — one rewrite per event, the very amplification
            # this journal exists to avoid.
            stats["starts"] = sum(1 for event in keep if event.get("kind") == "start")
            stats["bytes"] = sum(
                len(json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1
                for event in keep
            )

    def _llm_trace_finish(
        self,
        build_id: str,
        call_id: str,
        *,
        raw_response: str | None = None,
        validated_response: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        if not build_id or not call_id:
            return
        # Same legacy validation as the start side: never write a journal for a build
        # that no longer exists.
        self.repo.get_build(build_id)
        event = {
            "epoch": PROCESS_EPOCH,
            "call_id": call_id,
            "kind": "failed" if error else "complete",
            "raw_response": raw_response,
            "validated_response": validated_response,
            "error": error,
            "finished_at": iso_now(),
        }
        with self._lock:
            appended = self.repo.append_llm_trace_event(build_id, event)
            self._note_trace_append(build_id, appended, started=False)

    def llm_trace(self, build_id: str) -> dict[str, Any]:
        """Return build-local prompt/output provenance for the administrator UI.

        Dual-read: a legacy `.json` checkpoint (written before the journal) stays readable,
        and a build that straddles the change shows its legacy entries first, then the
        journal's joined calls. The response shape is unchanged.
        """
        self.repo.get_build(build_id)
        items: list[dict[str, Any]] = []
        legacy = self.repo.load_checkpoint(build_id, "llm_trace", [])
        if isinstance(legacy, list):
            items.extend(entry for entry in legacy if isinstance(entry, dict))
        if self.repo.llm_trace_journal_exists(build_id):
            items.extend(_join_trace_events(self.repo.read_llm_trace_journal(build_id)))
        return {"items": items, "total": len(items)}


    def _note_llm_call_start(self, build_id: str, task: str, provider: str, model: str, base_url: str) -> int:
        token = time.monotonic_ns()
        if build_id:
            with self._lock:
                self._llm_call_sequence += 1
                sequence = self._llm_call_sequence
                token = sequence
                self._llm_inflight.setdefault(build_id, {})[token] = {
                    "since": time.monotonic(),
                    "started_token": sequence,
                    "task": task,
                    "provider": provider,
                    "model": model,
                    "base_url": base_url,
                    "draft": "",
                    "draft_seq": 0,
                    "draft_gap": False,
                }
                calls = list(self._llm_inflight[build_id].values())
            note_model_activity(build_id, calls)
        return token


    def _note_llm_call_delta(self, build_id: str, token: int, piece: str) -> None:
        """Retain a bounded live draft for authenticated inspection and emit text-free progress."""
        if not build_id or not piece:
            return
        call_id = f"{build_id}:{token}"
        seq = 0
        chars = 0
        gap = False
        with self._lock:
            calls = self._llm_inflight.get(build_id)
            call = calls.get(token) if calls else None
            if call is None:
                return
            current = str(call.get("draft") or "")
            room = max(0, 64_000 - len(current))
            addition = piece if len(piece) <= room else piece[:room]
            call["draft"] = current + addition
            call["draft_gap"] = bool(call.get("draft_gap")) or len(addition) < len(piece)
            call["draft_seq"] = int(call.get("draft_seq") or 0) + 1
            seq = int(call["draft_seq"])
            chars = len(str(call.get("draft") or ""))
            gap = bool(call.get("draft_gap"))
        note_corpus_generation_progress(
            build_id,
            call_id,
            seq=seq,
            chars=chars,
            gap=gap,
        )


    def llm_live_output(self, build_id: str) -> dict[str, Any]:
        """Current unvalidated drafts for the administrator Model activity inspector.

        This is intentionally a REST-only read. The ordinary model-activity and
        WebSocket summaries remain text-free so source-derived model output never
        leaks through the global operations/realtime plane.
        """
        self.repo.get_build(build_id)
        with self._lock:
            calls = [
                {
                    "call_id": f"{build_id}:{token}",
                    "task": call.get("task"),
                    "provider": call.get("provider"),
                    "model": call.get("model"),
                    "seq": int(call.get("draft_seq") or 0),
                    "text": str(call.get("draft") or ""),
                    "gap": bool(call.get("draft_gap")),
                }
                for token, call in (self._llm_inflight.get(build_id) or {}).items()
            ]
        return {"items": calls, "total": len(calls)}

    def _note_llm_call_end(self, build_id: str, token: int) -> None:
        if build_id:
            final_progress: tuple[int, int, bool] | None = None
            with self._lock:
                calls = self._llm_inflight.get(build_id)
                if calls is not None:
                    call = calls.get(token)
                    if call is not None:
                        final_progress = (
                            int(call.get("draft_seq") or 0) + 1,
                            len(str(call.get("draft") or "")),
                            bool(call.get("draft_gap")),
                        )
                    calls.pop(token, None)
                    if not calls:
                        self._llm_inflight.pop(build_id, None)
                remaining = list((self._llm_inflight.get(build_id) or {}).values())
            if final_progress is not None:
                seq, chars, gap = final_progress
                note_corpus_generation_progress(
                    build_id,
                    f"{build_id}:{token}",
                    seq=seq,
                    chars=chars,
                    gap=gap,
                    final=True,
                )
            note_model_activity(build_id, remaining)


    def _ollama_loaded_models(self, base_url: str) -> set[str] | None:
        """Names Ollama has in memory right now (its /api/ps), cached for a few seconds. None if it cannot be asked."""
        now = time.monotonic()
        with self._cache_lock:
            snapshot = self._loaded_models_cache
            cached_at, cached_url, cached = snapshot
            if cached_url == base_url and now - cached_at < 3.0:
                return set(cached)
        try:
            with urllib.request.urlopen(base_url.rstrip("/") + "/api/ps", timeout=1.5) as response:  # noqa: S310 - the operator's configured Ollama URL
                names = {str(m.get("name") or m.get("model") or "") for m in json.loads(response.read()).get("models", []) if isinstance(m, dict)}
        except Exception:  # noqa: BLE001 - the status line is a courtesy; never let it break a build read
            return None
        with self._cache_lock:
            if self._loaded_models_cache is snapshot:
                self._loaded_models_cache = (now, base_url, set(names))
        return names


    def llm_activity(self, build_id: str) -> dict[str, Any] | None:
        """What the build is waiting on, for the status line: the oldest model call in flight and whether the model is loaded."""
        with self._lock:
            calls = list(self._llm_inflight.get(build_id, {}).values())
        if not calls:
            return None
        oldest = min(calls, key=lambda call: call["started_token"])
        state = "working"
        if oldest["provider"] == "ollama":
            loaded = self._ollama_loaded_models(str(oldest["base_url"] or settings.ollama_base_url))
            if loaded is None:
                state = "unknown"
            elif not any(oldest["model"] == name or name.startswith(oldest["model"] + ":") for name in loaded):
                state = "loading_model"
        return {
            "state": state, "task": oldest["task"], "model": oldest["model"], "provider": oldest["provider"],
            "seconds": round(time.monotonic() - oldest["since"], 1), "calls_in_flight": len(calls),
        }


    def start_autonomous(self, build_id: str, request: dict[str, Any]) -> dict[str, Any]:
        """Run hands-free mode on an existing build, in the background."""
        build = self.repo.get_build(build_id)
        if build.get("status") in {"queued", "running"}:
            raise ValueError("Wait for the active corpus operation to finish before running hands-free mode.")
        if build.get("status") == "published":
            raise ValueError("Published builds are immutable.")
        self._update(build_id, status="running", stage="autonomous", error=None, autonomous_report=None, resumable=False)

        def work() -> None:
            try:
                self.run_autonomous(build_id, request)
            except InterruptedError as exc:
                self._update(build_id, status="cancelled", stage="cancelled", finished_at=iso_now(), error=str(exc), resumable=True)
            except Exception as exc:  # noqa: BLE001 - reported on the build, like any other stage failure
                self._update(build_id, status="failed", stage="failed", finished_at=iso_now(), error=str(exc), resumable=True)
            finally:
                self._close_stage_cache(build_id)

        self._executor.submit(work)
        return self.repo.get_build(build_id)


    def run_autonomous(self, build_id: str, request: dict[str, Any]) -> dict[str, Any]:
        """Run the shared autonomous decision policy after canonical build stages.

        This is also the compatibility entry point for the old post-build action.
        It never changes assertion authority or treats policy admission as human review.
        """
        policy = AutonomousPolicy.from_request({"autonomous": {**(request.get("autonomous") or {}), "enabled": True}})
        self._update(build_id, stage="autonomous_settlement", autonomous_policy=policy.public())
        notes: list[str] = []
        passes_run = 0
        if policy.passes and request.get("model"):
            try:
                self.rerun_metadata_enrichment(build_id, {**request, "passes": policy.passes})
                passes_run = policy.passes
                while True:  # the passes run on another worker; wait for them, honouring cancellation
                    if self._cancelled(build_id):
                        raise InterruptedError("Corpus build cancelled")
                    current = self.repo.get_build(build_id)
                    if not (current.get("status") in {"queued", "running"} and current.get("stage") == "metadata_enrichment_rerun"):
                        break
                    time.sleep(2.0)
            except ValueError as exc:
                notes.append(f"Extra enrichment passes were skipped: {exc}")
        report = self._autonomous_settle(build_id, policy)
        report.update({"passes_run": passes_run, "notes": notes, "policy": policy.public(), "ran_at": iso_now()})
        if policy.publish:
            try:
                if report["left_for_review"] == 0:
                    self.publish(build_id)
                    report["published"] = True
                else:
                    report["published"] = False
                    notes.append("Not published: some records still need a person.")
            except ValueError as exc:
                report["published"] = False
                notes.append(f"Not published: {exc}")
        self._update(build_id, autonomous_report=report)
        return report


    @_serialize_record_mutation
    def _autonomous_settle(self, build_id: str, policy: AutonomousPolicy) -> dict[str, Any]:
        """Settle eligible Records as bounded deltas, validating against committed rows.

        Settlement used to rewrite the whole record store from a snapshot taken
        before the loop. It now routes through the delta reconcile path (plan W4):
        the callback receives the current database rows — not a stale snapshot —
        settles the eligible subset, and then runs the document-wide validation
        against the full row list, because the build aggregates are derived from
        every Record. Validation inside the callback is what keeps the settlement
        summary and the publication-time recomputation from disagreeing: untouched
        Records that validation syncs are committed too (the diff is computed
        against the captured rows), and the build summary is saved only after the
        Records commit, so a failing summary save never hides committed Records.
        A concurrent external commit retries the pass against fresh rows.
        """
        profile = self._profile_for(build_id)
        filled_total = accepted = decision_total = record_count = 0
        exceptions: list[dict[str, Any]] = []
        base: dict[str, Any] = {}
        build: dict[str, Any] = {}

        def settle_and_validate(records: list[dict[str, Any]]) -> None:
            nonlocal base, build, filled_total, accepted, decision_total, record_count, exceptions
            # A retry re-runs this callback; every counter restarts with the capture.
            filled_total = accepted = decision_total = 0
            record_count = len(records)
            exceptions = []
            with self._lock:
                base = self.repo.get_build(build_id)
            # Validation mutates the build copy; `base` must stay the captured
            # snapshot so the current-state check compares against it.
            build = json.loads(json.dumps(base))
            for record in records:
                if str(record.get("review_disposition") or "") in {"accepted", "rejected"} or _human_touched(record):
                    continue  # a person already decided this record
                outcome = settle_record(record, policy)
                filled_total += len(outcome["filled"])
                decision_total += len(outcome.get("decisions") or [])
                _sync_record_metadata_state(record, profile)
                ok, reasons = may_accept(record)
                if policy.accept_records and ok:
                    record["review_disposition"] = "accepted"
                    record["accepted"] = True
                    record["rejected"] = False
                    record["needs_review"] = False
                    record["review_reason"] = ""
                    record["accepted_by"] = "autonomous"
                    record["acceptance_mode"] = "autonomous"
                    record["acceptance_actor_kind"] = "policy"
                    record["autonomous_decision"] = {
                        "at": iso_now(),
                        "actor_kind": "autonomous_policy",
                        "policy": policy.public(),
                        "filled": outcome["filled"],
                        "decisions": outcome.get("decisions") or [],
                        "settled_fields": [f["field"] for f in outcome["filled"]],
                    }
                    record["record_revision"] = declared_record_revision(record, operation="the autonomous acceptance of the record") + 1
                    accepted += 1
                else:
                    if outcome.get("decisions"):
                        record["acceptance_mode"] = "autonomous"
                        record["acceptance_actor_kind"] = "policy"
                        record["autonomous_decision"] = {
                            "at": iso_now(),
                            "actor_kind": "autonomous_policy",
                            "policy": policy.public(),
                            "filled": outcome["filled"],
                            "decisions": outcome["decisions"],
                            "settled_fields": [f["field"] for f in outcome["filled"]],
                            "accepted": False,
                        }
                    exceptions.append({"record_id": record.get("record_id"), "reasons": (reasons or [item["reason"] for item in outcome["left"]] or ["left for review by policy"])[:6]})
            self._validate_record_states(build, records)

        def committed() -> None:
            # The summary must not revert the projection state the delta write
            # just committed: a stale snapshot would carry the pre-flip value.
            build["records_projection"] = self.repo.get_build(build_id).get("records_projection")
            self.repo.save_build(build)

        self.repo.reconcile_records(
            build_id, settle_and_validate, optimistic=True, coordination_lock=self._lock,
            is_current=lambda: self.repo.get_build(build_id) == base, on_commit=committed,
        )
        return {
            "records": record_count,
            "fields_filled": filled_total,
            "decisions": decision_total,
            "accepted": accepted,
            "left_for_review": len(exceptions),
            "exceptions": exceptions[:200],
        }


    def enrichment_ledger_csv(self) -> str:
        return self._ledger.to_csv()
