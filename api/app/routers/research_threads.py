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

"""Research thread routes: owner-scoped navigation and follow-up turns.

Thread and turn payloads are shells (identifiers, question text, status and
linkage). Evidence and answers are read through the existing Research result
and Response Library routes, so listing a thread never ships evidence packets.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from ..config import settings
from ..content_filter import enforce_researcher_text
from ..http_auth import request_user
from ..models import RAGRunRequest
from ..research import research_threads
from ..research.research_thread_export import build_thread_export
from ..research.research_thread_store import ThreadNotFound
from ..research.research_turn_results import owned_turn_result
from ..researcher_view import sanitize_rag_job
from ..services import rag_jobs
from ..services import store as response_store
from .jobs import start_research_run

router = APIRouter(tags=["research-threads"])


class ThreadCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=200)


class ThreadPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=200)
    archived: bool | None = None
    pinned: bool | None = None


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Research thread not found.")


@router.get("/api/research/threads")
def list_threads(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    search: str | None = Query(default=None, max_length=200),
    include_archived: bool = False,
) -> dict[str, Any]:
    owner = request_user(request).username
    threads = research_threads.thread_store().list_threads(
        owner, limit=limit + 1, offset=offset, search=search, include_archived=include_archived
    )
    return {"threads": threads[:limit], "has_more": len(threads) > limit}


@router.post("/api/research/threads/import-legacy")
def import_legacy(request: Request, offset: int = Query(default=0, ge=0)) -> dict[str, Any]:
    return research_threads.import_legacy_responses(request_user(request).username, response_store, offset=offset)


@router.post("/api/research/threads", status_code=201)
def create_thread(body: ThreadCreate, request: Request) -> dict[str, Any]:
    thread = research_threads.thread_store().create_thread(
        request_user(request).username, title=body.title
    )
    research_threads.notify_changed()
    return thread


@router.get("/api/research/threads/{thread_id}")
def get_thread(thread_id: str, request: Request) -> dict[str, Any]:
    owner = request_user(request).username
    try:
        thread = research_threads.thread_store().get_thread(thread_id, owner)
        if any(turn["status"] in ("queued", "running") for turn in thread["turns"]):
            # A run that ended without updating its turn must not keep the thread busy.
            if research_threads.reconcile_active_turns(rag_jobs, thread_id=thread_id):
                thread = research_threads.thread_store().get_thread(thread_id, owner)
        return thread
    except ThreadNotFound as exc:
        raise _not_found() from exc


@router.patch("/api/research/threads/{thread_id}")
def patch_thread(thread_id: str, body: ThreadPatch, request: Request) -> dict[str, Any]:
    """Sparse update: only fields present in the request body are changed.

    Supplied-field semantics: an omitted field keeps its stored value. None of
    the patchable fields supports clearing with null — a thread always keeps a
    non-empty title, and archived/pinned are toggled back with ``false`` — so
    an explicit null is rejected with guidance instead of being silently read
    as an omission.
    """
    user = request_user(request)
    supplied = body.model_fields_set
    if "title" in supplied:
        if body.title is None:
            raise HTTPException(
                status_code=422,
                detail=(
                    "title cannot be null; omit it to keep the current title "
                    "or send a non-empty string to rename the thread."
                ),
            )
        if not " ".join(body.title.split()):
            raise HTTPException(
                status_code=422,
                detail="title must not be empty; send a non-empty title or omit it.",
            )
    if "archived" in supplied and body.archived is None:
        raise HTTPException(
            status_code=422,
            detail="archived cannot be null; send false to unarchive or omit it.",
        )
    if "pinned" in supplied and body.pinned is None:
        raise HTTPException(
            status_code=422,
            detail="pinned cannot be null; send false to unpin or omit it.",
        )
    owner = user.username
    store = research_threads.thread_store()
    try:
        thread = store.get_thread(thread_id, owner)
        if "title" in supplied:
            if user.role != "admin":
                enforce_researcher_text({"title": body.title})
            thread = store.rename_thread(thread_id, owner, body.title)
        if "archived" in supplied:
            thread = store.set_archived(thread_id, owner, body.archived)
        if "pinned" in supplied:
            thread = store.set_pinned(thread_id, owner, body.pinned)
    except ThreadNotFound as exc:
        raise _not_found() from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if supplied:
        research_threads.notify_changed()
    return {key: value for key, value in thread.items() if key != "turns"}


@router.delete("/api/research/threads/{thread_id}", status_code=204)
def delete_thread(thread_id: str, request: Request) -> None:
    try:
        research_threads.thread_store().delete_thread(thread_id, request_user(request).username)
    except ThreadNotFound as exc:
        raise _not_found() from exc
    research_threads.notify_changed()


@router.post("/api/research/threads/{thread_id}/turns")
def append_turn(thread_id: str, body: RAGRunRequest, request: Request) -> dict[str, Any]:
    """Start the next question of an existing thread (runs through the normal Research validation)."""
    return start_research_run(body, request, thread_id=thread_id)


@router.get("/api/research/threads/{thread_id}/turns/{turn_id}")
def get_turn(thread_id: str, turn_id: str, request: Request) -> dict[str, Any]:
    try:
        turn = research_threads.thread_store().get_turn(turn_id, request_user(request).username)
    except ThreadNotFound as exc:
        raise _not_found() from exc
    if turn["thread_id"] != thread_id:
        raise _not_found()
    return turn


@router.post("/api/research/threads/{thread_id}/turns/{turn_id}/retry")
def retry_turn(thread_id: str, turn_id: str, body: RAGRunRequest, request: Request) -> dict[str, Any]:
    """Re-run a failed or cancelled turn in place: same visible question, next attempt."""
    try:
        turn = research_threads.thread_store().get_turn(turn_id, request_user(request).username)
    except ThreadNotFound as exc:
        raise _not_found() from exc
    if turn["thread_id"] != thread_id:
        raise _not_found()
    return start_research_run(body, request, thread_id=thread_id, retry_turn_id=turn_id)


@router.get("/api/research/threads/{thread_id}/turns/{turn_id}/result")
def get_turn_result(thread_id: str, turn_id: str, request: Request) -> dict[str, Any]:
    user = request_user(request)
    try:
        turn = research_threads.thread_store().get_turn(turn_id, user.username)
        if turn["thread_id"] != thread_id:
            raise ThreadNotFound(turn_id)
        job = owned_turn_result(turn, user.username, rag_jobs, response_store)
    except (ThreadNotFound, KeyError) as exc:
        raise _not_found() from exc
    return job if user.role == "admin" else sanitize_rag_job(
        job, max_chars=settings.researcher_text_max_chars
    )


@router.get("/api/research/threads/{thread_id}/export")
def export_thread(thread_id: str, request: Request) -> dict[str, Any]:
    """Questions, answers and citation/audit references; never passage text."""
    owner = request_user(request).username
    try:
        thread = research_threads.thread_store().get_thread(thread_id, owner)
    except ThreadNotFound as exc:
        raise _not_found() from exc
    return build_thread_export(
        thread, lambda turn: owned_turn_result(turn, owner, rag_jobs, response_store)
    )
