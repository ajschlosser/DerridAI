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

"""The declared-revision contract for corpus records (owner ruling D26).

Every record the pipeline creates declares ``record_revision``: records are
born at revision 1 and every committed content change advances it. A record
that reaches a revision-sensitive operation without declaring a revision is
therefore a data defect, and the operation fails visibly instead of acting
as if the record were at some revision.

Silent defaults are exactly what this contract exists to prevent. Two write
sites once disagreed on what a revision-less record meant after an edit —
one jumped it to revision 2, another set it to 1 — and a fabricated number
would ride along into evidence pins, assertions, staleness guards and audit
trails as though the system had decided it. Under the never-fabricate
principle, a site that needs a concrete revision fails visibly when the
record declares none, naming the record and the operation that needed it.

Fabricating a revision is not the same as stating that none was declared.
Some contracts model that absence explicitly — field assertions and memory
bindings allow ``None``, the publication projection omits the key, the
benchmark fixture floor discloses "no positive record_revision" as a
limitation — and at those seams the absence flows through honestly (see
:func:`declared_record_revision_or_none`). What no seam may do is invent a
positive revision the record never declared.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = [
    "UndeclaredRecordRevisionError",
    "declared_record_revision",
    "declared_record_revision_or_none",
]


class UndeclaredRecordRevisionError(ValueError):
    """A record reached a revision-sensitive operation without declaring one.

    Subclasses ``ValueError`` so existing boundary error handling (HTTP 4xx
    mapping, build-operation failure reporting) surfaces it like any other
    visible record defect.
    """


def _checked_revision(raw: Any, record_id: str, operation: str) -> int:
    """Validate one declared revision value; coercion is fabrication."""
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise UndeclaredRecordRevisionError(
            f"Record {record_id} declares record_revision={raw!r}, which is "
            f"not a valid revision number, so {operation} cannot proceed. "
            "Repair or rebuild the record before continuing."
        )
    return raw


def declared_record_revision(record: Mapping[str, Any], *, operation: str) -> int:
    """Return the revision ``record`` declares, or fail visibly (D26).

    ``operation`` names what was being attempted — for example
    ``"the bulk review edit"`` — so the failure tells the reviewer which
    action hit the defect and what to repair. A revision must be an integer
    of 1 or greater; strings, booleans, zero, negatives and other values are
    rejected rather than coerced, because coercion is fabrication by other
    means.

    Use this at every site that needs a concrete revision to act: revision
    increments, staleness and conflict checks, lineage, and derived stamps.
    At a seam whose contract models "no revision declared" as an explicit
    state, use :func:`declared_record_revision_or_none` instead.
    """
    record_id = str(record.get("record_id") or "") or "<unknown>"
    raw = record.get("record_revision")
    if raw is None:
        raise UndeclaredRecordRevisionError(
            f"Record {record_id} declares no record_revision, so {operation} "
            "cannot proceed. A record without a declared revision is a data "
            "defect; it will not be treated as revision 1. Repair or rebuild "
            "the record before continuing."
        )
    return _checked_revision(raw, record_id, operation)


def declared_record_revision_or_none(
    record: Mapping[str, Any], *, operation: str
) -> int | None:
    """The declared revision for a seam whose contract models absence.

    Owner ruling D26 forbids fabricating a revision — it does not forbid
    stating that none was declared. Some contracts carry that state
    explicitly: ``FieldAssertion`` and ``MetadataMemoryBinding`` allow a
    ``None`` revision, the publication projection omits the key, and the
    response-provenance binding writer leaves it absent (the resolver then
    treats "not proven" as distinct from revision 1). At those seams an
    absent revision flows through honestly instead of failing the operation.

    An *invalid* declared value is still a defect and fails visibly at every
    seam: zero, negatives, booleans and non-integers are rejected rather
    than coerced.
    """
    record_id = str(record.get("record_id") or "") or "<unknown>"
    raw = record.get("record_revision")
    if raw is None:
        return None
    return _checked_revision(raw, record_id, operation)
