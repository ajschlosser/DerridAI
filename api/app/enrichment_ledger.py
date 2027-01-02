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

"""An append-only ledger of what enrichment proposed and what people decided.

Every event carries the run id, model and field, so any number of runs can write to it at once
without coordinating and every metric (acceptance, calibration, corrections, cost) is a query over
the same rows rather than a counter that can drift. Rows are only ever appended; a correction is a
new row, never an edit. Appends are single `write` calls in append mode, so concurrent writers
cannot interleave inside a line.

Reads keep the outcomes distinct (R31): a ledger that was never written is empty, a ledger that
exists but cannot be read raises :class:`LedgerReadError` instead of reading like an empty one,
and rows lost to damage are counted in ``read_diagnostics`` rather than dropped silently.
"""

from __future__ import annotations

import csv
import io
import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .reviewer_context import current_reviewer

# What can happen to a value. PROPOSED and AUTOFILLED are the model's doing, CALL is one model request
# (its cost), and the rest are human decisions.
PROPOSED, AUTOFILLED, CALL = "proposed", "autofilled", "call"
RECORD_RUN = "record_run"  # one Record through enrichment, merge, and durable persistence
BLIND_LABEL = "blind_label"  # a person's value for a field whose model value they could not see
RECHECK_SEAL, RECHECK = "recheck_seal", "recheck"  # a decision set aside to be asked again, and the second answer
SUSPENDED, RESUMED = "suspended", "resumed"  # the autofill policy switching a model and field off, and back on
ACCEPTED, CORRECTED, REJECTED = "accepted", "corrected", "rejected"
# A reviewer replaced a model value with one whose equivalence could be neither established nor
# ruled out. The reviewer's value stands, but the row is neutral: it counts as neither an
# acceptance nor a correction, so it stays out of every precision denominator.
UNRESOLVED = "review_unresolved"
REVIEW_EVENTS = {ACCEPTED, CORRECTED, REJECTED}
HUMAN_EVENTS = REVIEW_EVENTS | {UNRESOLVED, BLIND_LABEL, RECHECK_SEAL, RECHECK, "second_label"}


class LedgerReadError(RuntimeError):
    """The ledger file exists but cannot be read, so its contents are unknown.

    An unreadable ledger must never read like an empty one. Counts, the audit
    CSV export and sealed lookups raise this instead of reporting zeros or a
    silent ``None``: a zero review-count denominator or a header-only audit
    built on an unreadable file would look like truth while hiding the failure.
    A ledger that was never written (no file yet) is genuinely empty and reads
    as such.
    """


class EnrichmentLedger:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        # Outcome of the most recent read: whether the file could be read at
        # all, and how many rows were lost to damage. Values stay falsy on a
        # healthy read so "no problem" never looks like a failure signal.
        self.read_diagnostics: dict[str, Any] = {
            "read_failed": False,
            "torn_rows": 0,
            "non_object_rows": 0,
        }

    def append(self, kind: str, *, model: str, field: str, build_id: str = "", record_id: str = "", run_id: str = "", **extra: Any) -> None:
        row = {
            "at": datetime.now(UTC).isoformat(), "kind": kind, "run_id": run_id, "build_id": build_id,
            "record_id": record_id, "model": model, "field": field, **extra,
        }
        if kind in HUMAN_EVENTS and "reviewer" not in row:
            row["reviewer"] = current_reviewer.get()  # empty for background work and for tests with no request
        line = json.dumps(row, ensure_ascii=False, default=str) + "\n"
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)

    def events(self) -> list[dict[str, Any]]:
        """Every readable event row, in write order.

        A ledger that was never written is empty. A ledger that exists but
        cannot be read raises :class:`LedgerReadError` — failure and emptiness
        are different outcomes. Rows lost to damage (torn lines from a crash,
        non-object rows) are excluded but counted in ``read_diagnostics`` so
        the loss is visible instead of silently shrinking the ledger.
        """
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            self.read_diagnostics = {
                "read_failed": False, "torn_rows": 0, "non_object_rows": 0,
            }
            return []
        except OSError as exc:
            self.read_diagnostics = {
                "read_failed": True, "torn_rows": 0, "non_object_rows": 0,
                "error": str(exc),
            }
            raise LedgerReadError(
                f"The enrichment ledger at {self.path} cannot be read: {exc}"
            ) from exc
        rows: list[dict[str, Any]] = []
        torn = non_object = 0
        for line in lines:
            if not line.strip():
                continue  # a blank line carries no event and loses nothing
            try:
                row = json.loads(line)
            except ValueError:
                # A torn line from a crash costs one event; the count says so.
                torn += 1
                continue
            if isinstance(row, dict):
                rows.append(row)
            else:
                non_object += 1
        self.read_diagnostics = {
            "read_failed": False, "torn_rows": torn, "non_object_rows": non_object,
        }
        return rows

    def sealed_value(self, build_id: str, record_id: str, field: str, kind: str = PROPOSED, column: str = "value") -> Any:
        """A value held back from the reviewer: the model's for a blind field, their own first answer for a re-check.

        It lives only here, never in the record the browser receives.

        ``None`` means no such sealed value exists. An unreadable ledger raises
        :class:`LedgerReadError` instead of reporting that absence.
        """
        found = None
        for row in self.events():
            if row.get("kind") == kind and (kind != PROPOSED or row.get("blind")) and (row.get("build_id"), row.get("record_id"), row.get("field")) == (build_id, record_id, field):
                found = row.get(column)
        return found

    def review_counts(self, model: str, field: str) -> tuple[int, int]:
        """(reviews, accepted) for one model on one field, across every build and run.

        An unreadable ledger raises :class:`LedgerReadError`: a (0, 0) denominator
        taken from an unreadable file would silently drive the autofill policy.
        """
        reviews = accepted = 0
        for row in self.events():
            if row.get("gold"):
                continue  # gold records are scored, never learned from
            if row.get("model") == model and row.get("field") == field and row.get("kind") in REVIEW_EVENTS:
                reviews += 1
                accepted += row["kind"] == ACCEPTED
        return reviews, accepted

    def to_csv(self) -> str:
        """One row per event, one column per key; lists and objects are JSON text so no row is ragged.

        An unreadable ledger raises :class:`LedgerReadError` rather than exporting
        a header-only file that looks like a complete audit. Rows lost to damage
        are counted in ``read_diagnostics``; the export stays row-pure (no
        fabricated diagnostic event) and callers must carry the diagnostics
        alongside it.
        """
        rows = self.events()
        # A value held back from a reviewer must not be readable in the export either, while it is still held. The
        # decision rows (blind_label, recheck, second_label) carry both answers once they are in.
        for row in rows:
            if row.get("kind") == RECHECK_SEAL or (row.get("kind") == PROPOSED and row.get("blind")):
                row["value"] = "[sealed]"
        lead = ["at", "kind", "run_id", "build_id", "record_id", "model", "field", "reviewer", "arm", "ablations", "gold", "model_version", "prompt_version", "code_version", "temperature", "seed"]
        columns = lead + sorted({key for row in rows for key in row} - set(lead))
        out = io.StringIO()
        writer = csv.DictWriter(out, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v) for k, v in row.items()})
        return out.getvalue()
