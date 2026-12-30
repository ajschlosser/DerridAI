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

"""Corpus Builder review reads for the GraphQL façade.

Administrator-only, matching ``/api/pdf/*`` (route policy in ``middleware.py``).
REST reaches the corpus repository directly (the corpus workspace routers
in ``routers/``); the
``stored_*`` functions here are the GraphQL entry points over the same
repository, reading its persisted reviewer-safe review-queue projections
(``corpus_queue_projection``) instead of rescanning the build's Records.
Every read applies reviewer presentation for the requesting reviewer.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from ..corpus.corpus_builder import pdf_corpus_repository
from ..corpus.corpus_review_queue import QueueFilter
from ..corpus.corpus_review_state import _decorate_review_state
from ..corpus.corpus_reviewer_helpers import _present_for_reviewer
from .access import AccessContext, NotFound, reviewer_scope

# Mirrors REST's own page-size ceiling (``Query(..., le=200)`` on
# ``GET /api/pdf/corpus-builds/{id}/records``).
MAX_QUEUE_PAGE = 200


def stored_review_queue(
    access: AccessContext, build_id: str, *, filters: QueueFilter, offset: int, limit: int,
    cursor: str | None = None, direction: str = "forward",
) -> dict[str, Any]:
    access.require_admin()
    try:
        with reviewer_scope(access):
            return pdf_corpus_repository.projected_review_page(
                build_id, filters, offset=offset, limit=max(1, min(MAX_QUEUE_PAGE, int(limit))),
                cursor=cursor, direction=direction,
            )
    except KeyError as exc:
        raise NotFound(f"Corpus build {build_id!r} was not found.") from exc


def stored_metadata_facets(
    access: AccessContext, build_id: str, fields: list[str] | None = None,
) -> dict[str, list[str]]:
    access.require_admin()
    try:
        with reviewer_scope(access):
            return pdf_corpus_repository.review_metadata_facets(build_id, fields)
    except KeyError as exc:
        raise NotFound(f"Corpus build {build_id!r} was not found.") from exc


def present_record(access: AccessContext, record: dict[str, Any]) -> dict[str, Any]:
    """One Record as this reviewer should see it: review state plus blind-review scrub."""
    presented = deepcopy(record)
    _decorate_review_state(presented)
    with reviewer_scope(access):
        _present_for_reviewer(presented)
    return presented


def stored_records_by_ids(
    access: AccessContext,
    build_id: str,
    record_ids: list[str],
) -> list[dict[str, Any] | None]:
    """Indexed reviewer-presented Record reads; never deserialize the whole corpus."""
    access.require_admin()
    try:
        records = pdf_corpus_repository.get_records(build_id, record_ids, include_queue_version=True)
    except KeyError as exc:
        raise NotFound(f"Corpus build {build_id!r} was not found.") from exc
    return [present_record(access, record) if record is not None else None for record in records]


def stored_record_by_id(
    access: AccessContext,
    build_id: str,
    record_id: str,
) -> dict[str, Any]:
    record = stored_records_by_ids(access, build_id, [record_id])[0]
    if record is None:
        raise NotFound(f"Record {record_id!r} was not found.")
    return record
