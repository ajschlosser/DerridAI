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

"""Research thread service: starts runs inside threads and mirrors job outcomes onto turns.

A thread is conversational continuity only. Every turn still produces its own
independently auditable ResearchRun (the job), so this module never touches the
prompt, the evidence packet, or response memory. It links identities and freezes
server-owned advisory context selections before starting a job.
"""
from __future__ import annotations

import copy
import logging
from typing import Any

from .. import operation_events
from ..models import RAGRunRequest
from .research_context import (
    ThreadContextPolicy,
    rank_cached_thread_context,
    select_thread_context,
)
from .research_thread_store import (
    ResearchThreadStore,
    ThreadNotFound,
    TurnFence,
    get_thread_store,
    job_matches_turn,
)
from .research_turn_results import saved_turn_result

logger = logging.getLogger(__name__)

RESOURCE = "research_threads"


def thread_store() -> ResearchThreadStore:
    return get_thread_store()


def notify_changed() -> None:
    operation_events.note_resource_changed(RESOURCE)


def start_run(
    jobs: Any,
    body: RAGRunRequest,
    *,
    owner: str,
    thread_id: str | None = None,
    retry_turn_id: str | None = None,
) -> dict[str, Any]:
    """Persist (or reuse) the turn for ``body`` and start its Research job.

    The client supplies only identifiers: prior thread content is always loaded
    server-side. A repeated idempotency key returns the original turn's job
    instead of creating another run.
    """
    store = thread_store()
    thread_id = thread_id or body.thread_id
    if retry_turn_id:
        turn = store.get_turn(retry_turn_id, owner)
        if body.prompt.strip() != turn["user_question"]:
            raise ValueError("A retry must resubmit the turn's original question.")
        # A retry keeps the explicit context scope the turn was asked with.
        previous_selection = turn.get("context_selection") or {}
        if body.context_turn_ids is None and previous_selection.get("strategy") == "explicit":
            body = body.model_copy(
                update={"context_turn_ids": list(previous_selection.get("requested_turn_ids") or [])}
            )
        turn = store.retry_turn(retry_turn_id, owner)
    else:
        if thread_id is None:
            thread_id = store.create_thread(owner)["thread_id"]
        turn, created = store.append_turn(
            thread_id,
            owner,
            body.prompt,
            user_instructions=body.instructions,
            idempotency_key=body.idempotency_key,
        )
        if not created and turn["job_id"]:
            return _with_thread(jobs.get(turn["job_id"]), turn)
    body = body.model_copy(update={"thread_id": turn["thread_id"]})
    try:
        # Resolve the same immutable pipeline version/override policy as the worker.
        from ..pipelines.manager import pipeline_manager
        from ..pipelines.models import PipelineDefinition
        from ..pipelines.overrides import resolve_pipeline_config
        from ..pipelines.research import compile_research_pipeline

        definition = (pipeline_manager.get_definition(body.pipeline_id, body.pipeline_version)
                      if body.pipeline_id else PipelineDefinition.model_validate(
                          pipeline_manager.resolve("research")["pipeline"]))
        if definition is None:
            raise ValueError("Research pipeline was not found")
        effective = resolve_pipeline_config(
            definition, settings_overrides=body.settings_pipeline_overrides,
            run_overrides=body.run_pipeline_overrides,
        ).effective
        plan = compile_research_pipeline(effective)
        context_config = plan.stage_configs.get(plan.thread_context_stage_id) or {}
        policy = ThreadContextPolicy(**{key: value for key, value in context_config.items()
                                       if key in {"max_turns", "max_characters", "max_answer_characters", "include_answers"}})
        body = body.model_copy(update={"pipeline_id": definition.pipeline_id, "pipeline_version": definition.version})
        cache = getattr(jobs, "_store", None)
        context = select_thread_context(
            store, turn["turn_id"], owner, jobs.get, policy=policy,
            read_saved=(lambda prior, username: saved_turn_result(prior, username, cache)) if cache else None,
            rank_older=(lambda query, texts: rank_cached_thread_context(query, texts, body.cross_encoder_model))
            if context_config.get("semantic", True) else None,
            explicit_turn_ids=body.context_turn_ids,
        )
        store.save_context_selection(turn["turn_id"], owner, context.snapshot())
        job = jobs.create(body, owner=owner, turn_id=turn["turn_id"])
    except Exception as exc:
        # The failure must land on the turn this request owns, whatever state
        # the row reached before the exception: fence to the turn's current
        # job and attempt so a concurrently progressing attempt is not ended.
        try:
            current = store.get_turn(turn["turn_id"], owner)
        except ThreadNotFound:
            current = None
        if current is not None:
            store.end_turn(
                current["turn_id"],
                owner,
                status="failed",
                error=str(exc),
                fence=TurnFence(job_id=current["job_id"], attempt=int(current["attempt"])),
            )
        notify_changed()
        raise
    notify_changed()
    return _with_thread(job, store.get_turn(turn["turn_id"], owner))


def _with_thread(job: dict[str, Any], turn: dict[str, Any]) -> dict[str, Any]:
    return {**job, "thread_id": turn["thread_id"], "turn_id": turn["turn_id"]}


def run_thread_audit(turn_id: str, owner: str) -> dict[str, Any]:
    """Copy the exact attempt snapshot before binding; never select history again."""
    turn = thread_store().get_turn(turn_id, owner)
    selection = turn.get("context_selection")
    if selection is not None and selection.get("attempt") != turn["attempt"]:
        raise ValueError("Thread context snapshot belongs to another attempt")
    return {
        "version": "research-thread-run-v1",
        "thread_id": turn["thread_id"],
        "turn_id": turn["turn_id"],
        "turn_ordinal": turn["ordinal"],
        "parent_turn_id": turn.get("parent_turn_id"),
        "attempt": turn["attempt"],
        "original_question": turn["user_question"],
        "context_selection": copy.deepcopy(selection),
        "context_consumed": False,
        "warnings": list(selection.get("warnings", [])) if selection is not None else ["thread_context_snapshot_unavailable"],
    }


def bind_job(turn_id: str, owner: str, job_id: str, *, attempt: int | None = None) -> None:
    thread_store().bind_job(
        turn_id, owner, job_id=job_id, research_run_id=job_id, expected_attempt=attempt
    )


def sync_turn_from_job(job: dict[str, Any], *, contextualized_query: str | None = None) -> bool:
    """Mirror a finished job's outcome onto its turn. Never raises into the job.

    The delivery is fenced to one attempt: it applies only while the job
    payload is still the turn's current run — same job id, owner, turn
    binding and, when the job carries its immutable thread audit, the same
    attempt — and the turn is still active. A terminal event from a
    superseded attempt changes nothing, and an identical duplicate delivery
    is a no-op rather than a rewrite of identities a newer attempt may own.

    ``contextualized_query`` carries the run's standalone retrieval query
    when the delivered payload excludes the job result — the worker's
    terminal delivery is a bounded copy without it. The reconcile path
    delivers the full job and needs no override: the result-derived value
    wins whenever it is present.

    Returns whether the turn was actually updated, so reconciliation can tell
    a settled turn from a delivery it correctly ignored.
    """
    turn_id = job.get("turn_id")
    owner = str(job.get("owner") or "")
    job_id = str(job.get("id") or "")
    if not turn_id or not owner or not job_id:
        return False
    status = job.get("status")
    if status not in ("completed", "failed", "cancelled"):
        return False
    store = thread_store()
    try:
        turn = store.get_turn(turn_id, owner)
    except ThreadNotFound:
        return False  # thread deleted while the run was in flight; the run is unaffected
    if not job_matches_turn(job, turn, owner=owner):
        logger.info(
            "Ignoring terminal delivery for job %s: turn %s is owned by job %s (attempt %s)",
            job_id, turn_id, turn.get("job_id"), turn.get("attempt"),
        )
        return False
    fence = TurnFence(job_id=job_id, attempt=int(turn["attempt"]))
    try:
        if status == "completed":
            cache = job.get("response_cache")
            record_id = cache.get("record_id") if isinstance(cache, dict) else None
            derived_query = ((job.get("result") or {}).get("query_metadata") or {}).get("prompt_query")
            applied = store.complete_turn(
                turn_id,
                owner,
                research_run_id=job_id,
                response_record_id=str(record_id or job_id),
                contextualized_query=derived_query if derived_query is not None else contextualized_query,
                fence=fence,
            )
        else:
            applied = store.end_turn(
                turn_id,
                owner,
                status=status,
                error=job.get("error_message") or job.get("stage_detail"),
                fence=fence,
            )
    except ThreadNotFound:
        return False  # thread deleted while the run was in flight; the run is unaffected
    except Exception:  # noqa: BLE001 - linkage must never break a finished run
        logger.exception("Could not link Research job %s to turn %s", job_id, turn_id)
        return False
    if applied is None:
        # The turn moved on between the identity check and the durable
        # update, or an identical delivery already landed. Nothing to mirror.
        logger.info(
            "Terminal delivery for job %s no longer applies to turn %s", job_id, turn_id
        )
        return False
    notify_changed()
    return True


RUN_UNAVAILABLE_ERROR = (
    "This question's run is no longer available; it was probably interrupted by a restart."
)
NOT_STARTED_ERROR = "This question was interrupted before its run started."


def reconcile_active_turns(jobs: Any, *, thread_id: str | None = None, startup: bool = False) -> int:
    """Settle queued/running turns whose job already ended; returns how many changed.

    A restart marks interrupted jobs failed in the job ledger without touching
    their turns, which would otherwise stay "running" and block the thread's
    follow-ups and retries. A missing job or an unbound queued turn is only
    conclusive at ``startup``: during normal operation a turn is bound before
    its job is registered, so a lookup can briefly miss a run that is starting.
    """
    store = thread_store()
    changed = 0
    for turn in store.active_turns(thread_id):
        owner = turn["owner"]
        error: str | None = None
        if turn["job_id"]:
            try:
                job = jobs.get(turn["job_id"])
            except KeyError:
                job = None
            if job is not None:
                if job.get("status") in ("completed", "failed", "cancelled"):
                    if sync_turn_from_job({**job, "turn_id": turn["turn_id"], "owner": owner}):
                        changed += 1
                continue
            error = RUN_UNAVAILABLE_ERROR
        else:
            error = NOT_STARTED_ERROR
        if not startup:
            continue
        try:
            settled = store.end_turn(
                turn["turn_id"],
                owner,
                status="failed",
                error=error,
                fence=TurnFence(job_id=turn["job_id"], attempt=int(turn["attempt"])),
            )
        except Exception:  # noqa: BLE001 - one bad row must not stop start-up
            logger.exception("Could not settle interrupted Research turn %s", turn["turn_id"])
            continue
        if settled is None:
            # The turn moved on while this reconciliation read it; a later
            # pass settles it against its current identity.
            continue
        changed += 1
    if changed and startup:
        notify_changed()
    return changed


def import_legacy_responses(owner: str, cache: Any, *, offset: int = 0, limit: int = 200) -> dict[str, Any]:
    """Materialize one bounded owner-scoped batch; preserve cache and provenance."""
    page = cache.get_legacy_response_summaries(owner, limit=limit, offset=offset)
    created = thread_store().materialize_legacy(owner, page["records"])
    if created:
        notify_changed()
    return {"created": len(created), "next_offset": offset + page["scanned"],
            "has_more": page["scanned"] == limit}
