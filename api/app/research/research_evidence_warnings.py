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

"""Evidence warnings for Research answers: deterministic, flag-only facts.

Why: a researcher needs to know when an answer leans too hard on one source,
or when a work or author the question named is absent from the cited
evidence. The rules were decided 2026-10-16 (RESEARCH_WORKSPACE_UX_IMPLEMENTATION_PLAN.md
§15 item 4) and the channel is flag-only: a warning never rewrites,
regenerates, or blocks the answer.

How: the backend computes the payload when the answer is generated and stores
it with the run under a versioned contract, so the flag is reproducible and
exportable. Nothing is recomputed on read: an answer saved before this
contract exists carries no payload, shows no flag, and makes no "checked"
claim.

The narrow-evidence counts consume the owned marker grammar
(``iter_evidence_markers``): each cited evidence ID counts once per marker
occurrence, and only markers that resolve to an evidence item bound to a
Record identity contribute. An unresolvable marker is the provenance side's
concern — its disposition is reported there — not this flag's. Name detection
reuses the deterministic scope matchers, so only names the corpus already
knows can be detected; a name the corpus does not know is not a miss, it is
invisible, and the User Guide says so.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ..rag import iter_evidence_markers
from .research_scope_resolution import (
    _explicitly_named_works,
    _mentioned_scope_authors,
    _normalized_scope_text,
)
from .research_semantics import (
    POSITION_HOLDER_ID,
    SOURCE_AUTHOR_ID,
    SPEAKER_ID,
    semantic_text,
    source_work_label,
)

EVIDENCE_WARNINGS_CONTRACT = "derridai-evidence-warnings-v1"

# The author roles the named-author rule checks, by stable semantic identity.
# ``semantic_text`` resolves current FieldAssertions first and falls back to
# the top-level compatibility projections, so one read per role covers
# "reviewed or not".
_QUOTED_SPEAKER_ID = "derridai.quotation.speaker"
_AUTHOR_ROLE_IDS = (
    SOURCE_AUTHOR_ID,
    SPEAKER_ID,
    _QUOTED_SPEAKER_ID,
    POSITION_HOLDER_ID,
)


def _cited_record_ids(evidence: Sequence[Any]) -> dict[str, Mapping[str, Any]]:
    """Map evidence tag to its item for tags that appear in the text.

    Kept separate from the counting loop so the caller can deduplicate IDs
    per marker while reading the grammar's occurrences.
    """
    by_id: dict[str, Mapping[str, Any]] = {}
    for item in evidence:
        if not isinstance(item, Mapping):
            continue
        tag = str(item.get("evidence_id") or "")
        if tag and tag not in by_id:
            by_id[tag] = item
    return by_id


def compute_evidence_warnings(
    *,
    answer_text: str,
    evidence: Sequence[Any],
    request_text: str,
    work_summaries: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """One versioned payload of flag-only facts about the answer's evidence.

    Narrow evidence: count each cited evidence ID once per marker occurrence
    and resolve the counts to Records. Flag when there are at least 3
    citations and one Record holds more than half of them (``concentration``),
    or when the answer cites only one distinct Record (``single_source``).

    Named author or work not matched: names are detected in the request text
    with the deterministic corpus matchers only. A named work is matched when
    a cited Record belongs to it; a named author is matched when a cited
    Record carries that author as source author, speaker, quoted speaker, or
    position holder, reviewed or not.
    """
    by_id = _cited_record_ids(evidence)

    citations = 0
    record_counts: dict[str, int] = {}
    cited_records: list[Mapping[str, Any]] = []
    seen_record_ids: set[str] = set()
    for occurrence in iter_evidence_markers(str(answer_text or "")):
        for tag in dict.fromkeys(occurrence.ids):
            item = by_id.get(tag)
            record = item.get("record") if isinstance(item, Mapping) else None
            if not isinstance(record, Mapping):
                continue
            record_id = str(record.get("record_id") or "").strip()
            if not record_id:
                continue
            citations += 1
            record_counts[record_id] = record_counts.get(record_id, 0) + 1
            if record_id not in seen_record_ids:
                seen_record_ids.add(record_id)
                cited_records.append(record)

    narrow_reason: str | None = None
    dominant_record_id: str | None = None
    dominant_citations: int | None = None
    if citations >= 1 and len(record_counts) == 1:
        narrow_reason = "single_source"
        dominant_record_id = next(iter(record_counts))
        dominant_citations = record_counts[dominant_record_id]
    elif citations >= 3 and record_counts:
        # The record-ID tie-break keeps the payload deterministic.
        top_id, top_count = max(
            record_counts.items(),
            key=lambda pair: (pair[1], pair[0]),
        )
        if top_count * 2 > citations:
            narrow_reason = "concentration"
            dominant_record_id = top_id
            dominant_citations = top_count

    named_works = _explicitly_named_works(work_summaries, request_text)
    named_authors = _mentioned_scope_authors(work_summaries, request_text)

    cited_works: set[str] = set()
    cited_authors: set[str] = set()
    for record in cited_records:
        work = source_work_label(record)
        if work:
            cited_works.add(_normalized_scope_text(work))
        for role in _AUTHOR_ROLE_IDS:
            value = semantic_text(record, role)
            if value:
                cited_authors.add(_normalized_scope_text(value))

    unmatched_works = [
        work
        for work in named_works
        if _normalized_scope_text(work) not in cited_works
    ]
    unmatched_authors = [
        author
        for author in named_authors
        if _normalized_scope_text(author) not in cited_authors
    ]

    return {
        "contract": EVIDENCE_WARNINGS_CONTRACT,
        "narrow_evidence": {
            "flagged": narrow_reason is not None,
            "reason": narrow_reason,
            "citation_count": citations,
            "distinct_records": len(record_counts),
            "dominant_record_id": dominant_record_id,
            "dominant_citations": dominant_citations,
        },
        "named_works": {
            "flagged": bool(unmatched_works),
            "unmatched": unmatched_works,
        },
        "named_authors": {
            "flagged": bool(unmatched_authors),
            "unmatched": unmatched_authors,
        },
    }