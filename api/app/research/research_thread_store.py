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

"""Authoritative Research thread/turn persistence and domain service.

A thread is conversational continuity; every assistant answer stays the output
of its own independently auditable ResearchRun. Thread structure lives in the
system SQLite database, never in Chroma or the response cache, which only carry
completed answer artifacts. Deterministic code owns IDs, ownership, ordering and
idempotency here; thread text is advisory context and is never evidence.
"""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..persistence import _iso_now
from ..pipelines.storage import PipelineDatabase, dump_json, load_json

ACTIVE_STATUSES = frozenset({"queued", "running"})
TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})
TURN_STATUSES = ACTIVE_STATUSES | TERMINAL_STATUSES
TITLE_MAX_CHARS = 80


@dataclass(frozen=True)
class TurnFence:
    """The attempt identity a terminal turn update must match to apply.

    ``job_id`` names the job the update delivers for (``None`` names the
    absence of a bound job); ``attempt`` is the turn attempt the update
    belongs to. A fenced update applies only while the turn is still active
    and still carries exactly this identity, so a late callback from a
    superseded attempt ends nothing instead of rewriting a newer run.
    """

    job_id: str | None
    attempt: int


def job_matches_turn(
    job: dict[str, Any], turn: dict[str, Any], *, owner: str | None = None
) -> bool:
    """Whether a job payload is the one this turn row currently names.

    This is the single identity check shared by terminal delivery, advisory
    context selection and saved-response recovery: the job's own id, owner
    and turn binding must agree, and — when the job carries its immutable
    thread audit — so must the audit's thread and attempt. A job from a
    superseded attempt never matches, even when its turn binding agrees, so
    one attempt's identities can never be merged into another's.
    """
    if not job or not turn:
        return False
    if str(job.get("id") or "") != str(turn.get("job_id") or ""):
        return False
    if owner is not None and str(job.get("owner") or "") != str(owner or ""):
        return False
    if str(job.get("turn_id") or "") != str(turn.get("turn_id") or ""):
        return False
    audit = job.get("research_thread")
    if isinstance(audit, dict):
        if str(audit.get("thread_id") or "") != str(turn.get("thread_id") or ""):
            return False
        attempt = audit.get("attempt")
        if (
            not isinstance(attempt, int)
            or isinstance(attempt, bool)
            or attempt != turn.get("attempt")
        ):
            return False
    return True


class ThreadNotFound(LookupError):
    """Missing thread/turn, or one the caller does not own (indistinguishable)."""


class ThreadBusy(RuntimeError):
    """A turn is already queued or running in this linear thread."""


def derive_title(question: str) -> str:
    """Deterministic title from the first question; no model call."""
    text = " ".join(str(question or "").split())
    if len(text) <= TITLE_MAX_CHARS:
        return text or "Untitled"
    cut = text[:TITLE_MAX_CHARS].rsplit(" ", 1)[0] or text[:TITLE_MAX_CHARS]
    return cut.rstrip(" ,;:.-") + "…"


def _thread_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "thread_id": row["thread_id"],
        "owner": row["owner"],
        "title": row["title"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "archived_at": row["archived_at"],
        "pinned_at": row["pinned_at"],
        "originating_response_record_id": row["originating_response_record_id"],
    }


def _turn_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "turn_id": row["turn_id"],
        "thread_id": row["thread_id"],
        "ordinal": row["ordinal"],
        "user_question": row["user_question"],
        "user_instructions": row["user_instructions"],
        "status": row["status"],
        "job_id": row["job_id"],
        "research_run_id": row["research_run_id"],
        "response_record_id": row["response_record_id"],
        "parent_turn_id": row["parent_turn_id"],
        "contextualized_query": row["contextualized_query"],
        "context_selection": load_json(row["context_selection_json"], None),
        "error": row["error"],
        "attempt": row["attempt"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


class ResearchThreadStore(PipelineDatabase):
    """Thread/turn tables plus owner-scoped operations on the system database."""

    def _init_schema(self) -> None:
        with self.lock, self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS research_threads (
                    thread_id TEXT PRIMARY KEY,
                    owner TEXT NOT NULL,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    archived_at TEXT,
                    deleted_at TEXT,
                    originating_response_record_id TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_research_threads_owner_updated
                    ON research_threads(owner, updated_at DESC);
                -- Idempotent legacy materialization; tombstones keep the key so
                -- a deleted singleton thread is never resurrected.
                CREATE UNIQUE INDEX IF NOT EXISTS idx_research_threads_legacy
                    ON research_threads(owner, originating_response_record_id)
                    WHERE originating_response_record_id IS NOT NULL;

                CREATE TABLE IF NOT EXISTS research_turns (
                    turn_id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL,
                    ordinal INTEGER NOT NULL,
                    user_question TEXT NOT NULL,
                    user_instructions TEXT,
                    idempotency_key TEXT,
                    status TEXT NOT NULL,
                    job_id TEXT,
                    research_run_id TEXT,
                    response_record_id TEXT,
                    parent_turn_id TEXT,
                    contextualized_query TEXT,
                    context_selection_json TEXT,
                    error TEXT,
                    attempt INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (thread_id, ordinal),
                    FOREIGN KEY (thread_id) REFERENCES research_threads(thread_id)
                        ON DELETE CASCADE
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_research_turns_idempotency
                    ON research_turns(thread_id, idempotency_key)
                    WHERE idempotency_key IS NOT NULL;
                CREATE INDEX IF NOT EXISTS idx_research_turns_job
                    ON research_turns(job_id) WHERE job_id IS NOT NULL;
                CREATE INDEX IF NOT EXISTS idx_research_turns_run
                    ON research_turns(research_run_id) WHERE research_run_id IS NOT NULL;
                CREATE INDEX IF NOT EXISTS idx_research_turns_response
                    ON research_turns(response_record_id) WHERE response_record_id IS NOT NULL;
                """
            )
            # Migration: owner-set pins (pinned threads list first; NULL = not pinned).
            columns = {row[1] for row in conn.execute("PRAGMA table_info(research_threads)")}
            if "pinned_at" not in columns:
                conn.execute("ALTER TABLE research_threads ADD COLUMN pinned_at TEXT")

    # -- internals ---------------------------------------------------------

    def _owned_thread(self, conn: sqlite3.Connection, thread_id: str, owner: str) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM research_threads WHERE thread_id=? AND owner=? AND deleted_at IS NULL",
            (thread_id, owner),
        ).fetchone()
        if row is None:
            raise ThreadNotFound(thread_id)
        return row

    def _owned_turn(self, conn: sqlite3.Connection, turn_id: str, owner: str) -> sqlite3.Row:
        row = conn.execute(
            """SELECT t.* FROM research_turns t JOIN research_threads h USING (thread_id)
               WHERE t.turn_id=? AND h.owner=? AND h.deleted_at IS NULL""",
            (turn_id, owner),
        ).fetchone()
        if row is None:
            raise ThreadNotFound(turn_id)
        return row

    @staticmethod
    def _touch(conn: sqlite3.Connection, thread_id: str, now: str) -> None:
        conn.execute("UPDATE research_threads SET updated_at=? WHERE thread_id=?", (now, thread_id))

    # -- threads -----------------------------------------------------------

    def create_thread(self, owner: str, *, title: str | None = None) -> dict[str, Any]:
        now = _iso_now()
        thread_id = f"rt_{uuid.uuid4().hex}"
        with self.lock, self.connect() as conn:
            conn.execute(
                "INSERT INTO research_threads (thread_id, owner, title, created_at, updated_at)"
                " VALUES (?,?,?,?,?)",
                (thread_id, owner, (title or "").strip() or "Untitled", now, now),
            )
            return _thread_row(self._owned_thread(conn, thread_id, owner))

    def list_threads(
        self,
        owner: str,
        *,
        limit: int = 50,
        offset: int = 0,
        search: str | None = None,
        include_archived: bool = False,
    ) -> list[dict[str, Any]]:
        """Bounded summaries only: no evidence packets or answer bodies."""
        # The route asks for one row past its page size to report has_more.
        limit = max(1, min(int(limit), 201))
        where = ["h.owner=?", "h.deleted_at IS NULL"]
        args: list[Any] = [owner]
        if not include_archived:
            where.append("h.archived_at IS NULL")
        term = (search or "").strip()
        if term:
            like = "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append(
                "(h.title LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM research_turns s"
                " WHERE s.thread_id=h.thread_id AND s.user_question LIKE ? ESCAPE '\\'))"
            )
            args += [like, like]
        sql = f"""
            SELECT h.*,
              (SELECT COUNT(*) FROM research_turns t WHERE t.thread_id=h.thread_id) AS turn_count,
              (SELECT user_question FROM research_turns t WHERE t.thread_id=h.thread_id
                 ORDER BY ordinal ASC LIMIT 1) AS first_question,
              (SELECT user_question FROM research_turns t WHERE t.thread_id=h.thread_id
                 ORDER BY ordinal DESC LIMIT 1) AS last_question,
              (SELECT status FROM research_turns t WHERE t.thread_id=h.thread_id
                 ORDER BY ordinal DESC LIMIT 1) AS last_status,
              COALESCE((SELECT MAX(t.created_at) FROM research_turns t WHERE t.thread_id=h.thread_id),
                 h.created_at) AS last_asked_at
            FROM research_threads h WHERE {" AND ".join(where)}
            ORDER BY (h.pinned_at IS NULL), h.pinned_at DESC, last_asked_at DESC, h.thread_id LIMIT ? OFFSET ?"""  # noqa: S608 - fixed fragments; values bound
        with self.lock, self.connect() as conn:
            rows = conn.execute(sql, (*args, limit, max(0, int(offset)))).fetchall()
        out = []
        for row in rows:
            item = _thread_row(row)
            item.update(
                turn_count=row["turn_count"],
                first_question=row["first_question"],
                last_question=row["last_question"],
                last_status=row["last_status"],
                # Recency is when the owner last asked a question. Run progress, retries and
                # renames update updated_at but must not reorder the owner's list.
                last_asked_at=row["last_asked_at"],
            )
            out.append(item)
        return out

    def get_thread(self, thread_id: str, owner: str) -> dict[str, Any]:
        """Thread metadata plus ordered turn shells (no evidence payloads)."""
        with self.lock, self.connect() as conn:
            thread = _thread_row(self._owned_thread(conn, thread_id, owner))
            turns = conn.execute(
                "SELECT * FROM research_turns WHERE thread_id=? ORDER BY ordinal", (thread_id,)
            ).fetchall()
        thread["turns"] = [_turn_row(row) for row in turns]
        return thread

    def rename_thread(self, thread_id: str, owner: str, title: str) -> dict[str, Any]:
        title = " ".join(str(title or "").split())
        if not title:
            raise ValueError("title must not be empty")
        with self.lock, self.connect() as conn:
            self._owned_thread(conn, thread_id, owner)
            conn.execute(
                "UPDATE research_threads SET title=?, updated_at=? WHERE thread_id=?",
                (title[:200], _iso_now(), thread_id),
            )
            return _thread_row(self._owned_thread(conn, thread_id, owner))

    def set_archived(self, thread_id: str, owner: str, archived: bool) -> dict[str, Any]:
        with self.lock, self.connect() as conn:
            self._owned_thread(conn, thread_id, owner)
            conn.execute(
                "UPDATE research_threads SET archived_at=? WHERE thread_id=?",
                (_iso_now() if archived else None, thread_id),
            )
            return _thread_row(self._owned_thread(conn, thread_id, owner))

    def set_pinned(self, thread_id: str, owner: str, pinned: bool) -> dict[str, Any]:
        """Pinning is owner navigation state; it does not touch updated_at or turns."""
        with self.lock, self.connect() as conn:
            self._owned_thread(conn, thread_id, owner)
            conn.execute(
                "UPDATE research_threads SET pinned_at=? WHERE thread_id=?",
                (_iso_now() if pinned else None, thread_id),
            )
            return _thread_row(self._owned_thread(conn, thread_id, owner))

    def delete_thread(self, thread_id: str, owner: str) -> None:
        """Tombstone the thread and drop its turn history.

        Canonical corpus data, claims, support bindings and the response cache
        are untouched; a surviving response simply loses its thread linkage.
        """
        with self.lock, self.connect() as conn:
            self._owned_thread(conn, thread_id, owner)
            now = _iso_now()
            conn.execute("DELETE FROM research_turns WHERE thread_id=?", (thread_id,))
            conn.execute(
                "UPDATE research_threads SET deleted_at=?, updated_at=?, title='' WHERE thread_id=?",
                (now, now, thread_id),
            )

    # -- turns -------------------------------------------------------------

    def append_turn(
        self,
        thread_id: str,
        owner: str,
        user_question: str,
        *,
        user_instructions: str | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Append a queued turn atomically; returns ``(turn, created)``.

        A repeated idempotency key returns the original turn (``created=False``).
        The default parent is the preceding turn; linear v1 allows one active
        turn per thread, otherwise parent/context semantics are ambiguous.
        """
        question = str(user_question or "").strip()
        if not question:
            raise ValueError("question must not be empty")
        key = (idempotency_key or "").strip() or None
        with self.lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            thread = self._owned_thread(conn, thread_id, owner)
            if key:
                existing = conn.execute(
                    "SELECT * FROM research_turns WHERE thread_id=? AND idempotency_key=?",
                    (thread_id, key),
                ).fetchone()
                if existing is not None:
                    return _turn_row(existing), False
            last = conn.execute(
                "SELECT turn_id, ordinal, status FROM research_turns WHERE thread_id=?"
                " ORDER BY ordinal DESC LIMIT 1",
                (thread_id,),
            ).fetchone()
            if conn.execute(
                "SELECT 1 FROM research_turns WHERE thread_id=? AND status IN ('queued','running')",
                (thread_id,),
            ).fetchone():
                raise ThreadBusy(thread_id)
            now = _iso_now()
            turn_id = f"rtt_{uuid.uuid4().hex}"
            conn.execute(
                """INSERT INTO research_turns (turn_id, thread_id, ordinal, user_question,
                   user_instructions, idempotency_key, status, parent_turn_id, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    turn_id,
                    thread_id,
                    (last["ordinal"] + 1) if last else 1,
                    question,
                    user_instructions,
                    key,
                    "queued",
                    last["turn_id"] if last else None,
                    now,
                    now,
                ),
            )
            if not last and thread["title"] in ("", "Untitled"):
                conn.execute(
                    "UPDATE research_threads SET title=? WHERE thread_id=?",
                    (derive_title(question), thread_id),
                )
            self._touch(conn, thread_id, now)
            return _turn_row(self._owned_turn(conn, turn_id, owner)), True

    def get_turn(self, turn_id: str, owner: str) -> dict[str, Any]:
        with self.lock, self.connect() as conn:
            return _turn_row(self._owned_turn(conn, turn_id, owner))

    def turn_for_job(self, job_id: str) -> dict[str, Any] | None:
        with self.lock, self.connect() as conn:
            row = conn.execute(
                "SELECT t.* FROM research_turns t JOIN research_threads h USING (thread_id)"
                " WHERE t.job_id=? AND h.deleted_at IS NULL",
                (job_id,),
            ).fetchone()
        return _turn_row(row) if row else None

    def active_turns(self, thread_id: str | None = None) -> list[dict[str, Any]]:
        """Queued/running turns of live threads, with their owner, for reconciliation."""
        sql = """SELECT t.*, h.owner AS thread_owner FROM research_turns t
                 JOIN research_threads h USING (thread_id)
                 WHERE h.deleted_at IS NULL AND t.status IN ('queued','running')"""
        args: tuple[Any, ...] = ()
        if thread_id is not None:
            sql += " AND t.thread_id=?"
            args = (thread_id,)
        with self.lock, self.connect() as conn:
            rows = conn.execute(sql + " ORDER BY t.thread_id, t.ordinal", args).fetchall()
        return [{**_turn_row(row), "owner": row["thread_owner"]} for row in rows]

    def save_context_selection(
        self, turn_id: str, owner: str, selection: dict[str, Any]
    ) -> dict[str, Any]:
        """Freeze one advisory context snapshot per attempt, before job binding."""
        with self.lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            turn = self._owned_turn(conn, turn_id, owner)
            if turn["status"] != "queued" or turn["job_id"]:
                raise ThreadBusy(turn_id)
            existing = load_json(turn["context_selection_json"], None)
            if isinstance(existing, dict) and existing.get("attempt") == turn["attempt"]:
                return _turn_row(turn)
            snapshot = {**selection, "attempt": turn["attempt"]}
            conn.execute(
                "UPDATE research_turns SET context_selection_json=? WHERE turn_id=?",
                (dump_json(snapshot), turn_id),
            )
            return _turn_row(self._owned_turn(conn, turn_id, owner))

    def bind_job(
        self,
        turn_id: str,
        owner: str,
        *,
        job_id: str,
        research_run_id: str | None = None,
        contextualized_query: str | None = None,
        context_selection: dict[str, Any] | None = None,
        expected_attempt: int | None = None,
    ) -> dict[str, Any]:
        """Attach a Research job to a queued turn; also used for retry attempts.

        Binding is one durable operation: the turn must still be queued and
        unbound (or bound to this same job), and ``expected_attempt`` — when
        the caller knows the attempt it prepared — must still match. A bind
        that arrives after the turn moved on is refused, never merged.
        """
        with self.lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            turn = self._owned_turn(conn, turn_id, owner)
            if expected_attempt is not None and turn["attempt"] != expected_attempt:
                raise ThreadBusy(turn_id)
            if turn["status"] in ("completed", "running") or (
                turn["status"] == "queued" and turn["job_id"] and turn["job_id"] != job_id
            ):
                raise ThreadBusy(turn_id)
            now = _iso_now()
            cursor = conn.execute(
                """UPDATE research_turns SET job_id=?, research_run_id=COALESCE(?, research_run_id),
                   contextualized_query=COALESCE(?, contextualized_query),
                   context_selection_json=COALESCE(?, context_selection_json),
                   status='running', error=NULL, updated_at=?
                   WHERE turn_id=? AND status='queued'
                     AND (job_id IS NULL OR job_id=?) AND attempt=?""",
                (
                    job_id,
                    research_run_id,
                    contextualized_query,
                    dump_json(context_selection) if context_selection is not None else None,
                    now,
                    turn_id,
                    job_id,
                    turn["attempt"],
                ),
            )
            if cursor.rowcount != 1:
                raise ThreadBusy(turn_id)
            self._touch(conn, turn["thread_id"], now)
            return _turn_row(self._owned_turn(conn, turn_id, owner))

    def complete_turn(
        self,
        turn_id: str,
        owner: str,
        *,
        research_run_id: str | None,
        response_record_id: str | None,
        contextualized_query: str | None = None,
        fence: TurnFence | None = None,
    ) -> dict[str, Any] | None:
        """Complete a turn with the identities of the run that produced it.

        With ``fence`` the completion is one conditional durable operation:
        it applies only while the turn is still active and still bound to the
        fence's job and attempt. A delivery that arrives after the turn moved
        on — superseded by a retry, or an identical delivery already landed —
        applies to nothing and returns ``None``, so a stale callback can never
        rewrite the identities of a newer attempt.
        """
        with self.lock, self.connect() as conn:
            if fence is not None:
                conn.execute("BEGIN IMMEDIATE")
            turn = self._owned_turn(conn, turn_id, owner)
            now = _iso_now()
            if fence is None:
                conn.execute(
                    """UPDATE research_turns SET status='completed', error=NULL,
                       research_run_id=COALESCE(?, research_run_id), response_record_id=?, updated_at=?, contextualized_query=COALESCE(?, contextualized_query)
                       WHERE turn_id=?""",
                    (research_run_id, response_record_id, now, contextualized_query, turn_id),
                )
            else:
                cursor = conn.execute(
                    """UPDATE research_turns SET status='completed', error=NULL,
                       research_run_id=COALESCE(?, research_run_id), response_record_id=?, updated_at=?, contextualized_query=COALESCE(?, contextualized_query)
                       WHERE turn_id=? AND status IN ('queued','running')
                         AND job_id IS ? AND attempt=?""",
                    (
                        research_run_id,
                        response_record_id,
                        now,
                        contextualized_query,
                        turn_id,
                        fence.job_id,
                        fence.attempt,
                    ),
                )
                if cursor.rowcount != 1:
                    return None
            self._touch(conn, turn["thread_id"], now)
            return _turn_row(self._owned_turn(conn, turn_id, owner))

    def end_turn(
        self, turn_id: str, owner: str, *, status: str, error: str | None = None,
        fence: TurnFence | None = None,
    ) -> dict[str, Any] | None:
        """Mark a turn failed/cancelled, keeping the question and sequence intact.

        With ``fence`` the terminal update is one conditional durable
        operation: it applies only while the turn is still active and still
        owned by the fence's job and attempt. A late callback from a
        superseded attempt ends nothing and returns ``None``; an identical
        duplicate delivery is a no-op rather than a rewrite.
        """
        if status not in ("failed", "cancelled"):
            raise ValueError("status must be failed or cancelled")
        with self.lock, self.connect() as conn:
            if fence is not None:
                conn.execute("BEGIN IMMEDIATE")
            turn = self._owned_turn(conn, turn_id, owner)
            now = _iso_now()
            if fence is None:
                if turn["status"] == "completed":
                    raise ThreadBusy(turn_id)
                conn.execute(
                    "UPDATE research_turns SET status=?, error=?, updated_at=? WHERE turn_id=?",
                    (status, (error or "")[:1000] or None, now, turn_id),
                )
            else:
                cursor = conn.execute(
                    "UPDATE research_turns SET status=?, error=?, updated_at=? "
                    "WHERE turn_id=? AND status IN ('queued','running') "
                    "AND job_id IS ? AND attempt=?",
                    (
                        status,
                        (error or "")[:1000] or None,
                        now,
                        turn_id,
                        fence.job_id,
                        fence.attempt,
                    ),
                )
                if cursor.rowcount != 1:
                    return None
            self._touch(conn, turn["thread_id"], now)
            return _turn_row(self._owned_turn(conn, turn_id, owner))

    def retry_turn(self, turn_id: str, owner: str) -> dict[str, Any]:
        """Re-queue a failed/cancelled turn in place: same visible question, new attempt.

        The new attempt starts without answer identities: the previous
        attempt's run and response record belong to that attempt, and its
        artifacts keep their own audit lineage independently of this row. The
        frozen context snapshot deliberately survives until the new attempt
        saves its own, so an audit of the stale snapshot stays visible rather
        than disappearing silently.
        """
        with self.lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            turn = self._owned_turn(conn, turn_id, owner)
            if turn["status"] not in ("failed", "cancelled"):
                raise ThreadBusy(turn_id)
            if conn.execute(
                "SELECT 1 FROM research_turns WHERE thread_id=? AND status IN ('queued','running')",
                (turn["thread_id"],),
            ).fetchone():
                raise ThreadBusy(turn["thread_id"])
            now = _iso_now()
            conn.execute(
                """UPDATE research_turns SET status='queued', error=NULL, job_id=NULL,
                   research_run_id=NULL, response_record_id=NULL,
                   attempt=attempt+1, updated_at=? WHERE turn_id=?""",
                (now, turn_id),
            )
            self._touch(conn, turn["thread_id"], now)
            return _turn_row(self._owned_turn(conn, turn_id, owner))

    # -- legacy singleton threads -----------------------------------------

    def materialize_legacy(
        self, owner: str, responses: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Idempotently expose legacy one-off responses as one-turn threads.

        ``responses`` are completed legacy summaries (``record_id``, ``question``,
        ``created_at``, optional ``run_id``). The response record itself is not
        rewritten. Already materialized (or tombstoned) responses are skipped.
        """
        created: list[dict[str, Any]] = []
        with self.lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for item in responses:
                record_id = str(item.get("record_id") or "").strip()
                question = str(item.get("question") or "").strip()
                if not record_id or not question:
                    continue
                if conn.execute(
                    "SELECT 1 FROM research_threads WHERE owner=? AND originating_response_record_id=?",
                    (owner, record_id),
                ).fetchone():
                    continue
                stamp = str(item.get("created_at") or "") or _iso_now()
                thread_id = f"rt_{uuid.uuid4().hex}"
                conn.execute(
                    """INSERT INTO research_threads (thread_id, owner, title, created_at, updated_at,
                       originating_response_record_id) VALUES (?,?,?,?,?,?)""",
                    (thread_id, owner, derive_title(question), stamp, stamp, record_id),
                )
                conn.execute(
                    """INSERT INTO research_turns (turn_id, thread_id, ordinal, user_question, status,
                       research_run_id, response_record_id, created_at, updated_at, user_instructions)
                       VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (
                        f"rtt_{uuid.uuid4().hex}",
                        thread_id,
                        1,
                        question,
                        "completed",
                        item.get("run_id"),
                        record_id,
                        stamp,
                        stamp,
                        item.get("instructions"),
                    ),
                )
                created.append({"thread_id": thread_id, "response_record_id": record_id})
        return created


_store: ResearchThreadStore | None = None


def get_thread_store(path: str | Path | None = None) -> ResearchThreadStore:
    """Process-wide store on the system database (lazy; tests pass a path)."""
    global _store
    if path is not None:
        return ResearchThreadStore(path)
    if _store is None:
        _store = ResearchThreadStore()
    return _store
