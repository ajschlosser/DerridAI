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

"""Deterministic scope, author, and work resolution for Research retrieval.

Extracted from rag.py so the retrieval pipeline and the scope-matching
logic can evolve independently. The helpers here answer one question:
which authors and works does a user's question refer to? They read the
collection inventory and match names deterministically; they never write
to the store, and scope metadata never becomes a Record property -
retrieval diagnostics stay operational and live with the pipeline
coordinator in rag.py.
"""

import logging
import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any

from ..chroma_store import ChromaStore
from .research_semantics import source_author, source_work_label

logger = logging.getLogger(__name__)

def _normalized_scope_text(value: Any) -> str:
    """Normalize author/work names for deterministic prompt-scope matching."""

    folded = str(value or "").casefold().replace("’", "'")
    # Research prompts routinely omit source-title diacritics (for example
    # "Du cote" for "Du côté") and use either Proust's or Prousts'. Scope
    # routing must tolerate those orthographic differences without asking the
    # model to guess source identity.
    folded = "".join(
        character
        for character in unicodedata.normalize("NFKD", folded)
        if not unicodedata.combining(character)
    )
    folded = re.sub(r"(?<=\w)(?:'s|s')(?=\W|$)", "", folded)
    return re.sub(r"[^\w]+", " ", folded, flags=re.UNICODE).strip()


def _mentions_scope_author(question: str, author: str) -> bool:
    """Return whether a prompt explicitly names a corpus author."""

    query = _normalized_scope_text(question)
    normalized_author = _normalized_scope_text(author)
    if not query or not normalized_author:
        return False
    if normalized_author in query:
        return True
    parts = [part for part in normalized_author.split() if part]
    surname = parts[-1] if parts else ""
    return bool(surname and len(surname) >= 4 and surname in set(query.split()))


def _mentioned_scope_authors(
    work_summaries: Sequence[Mapping[str, Any]],
    question: str,
) -> list[str]:
    """Return distinct corpus source authors explicitly named in the request."""

    authors: set[str] = set()
    for summary in work_summaries:
        values = summary.get("source_authors")
        if not isinstance(values, (list, tuple, set)):
            continue
        for value in values:
            author = str(value or "").strip()
            if author and _mentions_scope_author(question, author):
                authors.add(author)
    return sorted(authors, key=str.casefold)


def _author_scope_works(
    work_summaries: Sequence[Mapping[str, Any]],
    author: str,
) -> list[str]:
    """Return compact-inventory works attributed to one source author."""

    target = _normalized_scope_text(author)
    works: set[str] = set()
    for summary in work_summaries:
        values = summary.get("source_authors")
        if not isinstance(values, (list, tuple, set)):
            continue
        if any(_normalized_scope_text(value) == target for value in values):
            work = str(summary.get("scope_label") or "").strip()
            if work:
                works.add(work)
    return sorted(works)


def _source_subject_authors(
    work_summaries: Sequence[Mapping[str, Any]],
    question: str,
) -> list[str]:
    """Infer one documentary source author from narrow grammatical cues."""

    folded = str(question or "").casefold().replace("’", "'")
    folded = "".join(
        character
        for character in unicodedata.normalize("NFKD", folded)
        if not unicodedata.combining(character)
    )
    if not folded or _COMPARATIVE_SCOPE_PATTERN.search(folded):
        return []

    scored: dict[str, int] = {}
    for author in _mentioned_scope_authors(work_summaries, question):
        normalized = _normalized_scope_text(author)
        parts = [part for part in normalized.split() if part]
        aliases = [normalized]
        if parts and len(parts[-1]) >= 4:
            aliases.append(parts[-1])
        best = 0
        for alias in dict.fromkeys(aliases):
            escaped = re.escape(alias).replace(r"\ ", r"\s+")
            patterns = (
                (4, rf"\baccording\s+to\s+{escaped}\b"),
                (4, rf"\bselon\s+{escaped}\b"),
                (4, rf"\bd[' ]apres\s+{escaped}\b"),
                (3, rf"\b(?:what|how)\s+does\s+{escaped}\b"),
                (3, rf"\bque\s+dit\s+{escaped}\b"),
                (3, rf"\b{escaped}(?:'s|s')(?=\s|[,.?!:;]|$)"),
                (2, rf"\b(?:novels?|works?|writings?|texts?)\s+by\s+{escaped}\b"),
                (2, rf"\b{escaped}\s+on\b"),
            )
            for priority, pattern in patterns:
                if re.search(pattern, folded, flags=re.IGNORECASE):
                    best = max(best, priority)
        if best:
            scored[author] = best

    if not scored:
        return []
    highest = max(scored.values())
    winners = sorted(
        (author for author, priority in scored.items() if priority == highest),
        key=str.casefold,
    )
    return winners if len(winners) == 1 else []


def _explicitly_named_works(
    work_summaries: Sequence[Mapping[str, Any]],
    question: str,
) -> list[str]:
    """Return corpus work titles explicitly named in the researcher's text."""

    query = _normalized_scope_text(question)
    if not query:
        return []

    display_question = "".join(
        character
        for character in unicodedata.normalize("NFKD", str(question or "").replace("’", "'"))
        if not unicodedata.combining(character)
    )
    named: set[str] = set()
    for summary in work_summaries:
        work = str(summary.get("scope_label") or "").strip()
        normalized_work = _normalized_scope_text(work)
        if not work or not normalized_work:
            continue
        phrase_pattern = re.escape(normalized_work).replace(r"\ ", r"\s+")
        if not re.search(rf"(?<!\w){phrase_pattern}(?!\w)", query):
            continue
        tokens = normalized_work.split()
        if len(tokens) == 1:
            display_work = "".join(
                character
                for character in unicodedata.normalize("NFKD", work)
                if not unicodedata.combining(character)
            )
            exact_display = re.search(
                rf"(?<!\w){re.escape(display_work)}(?!\w)",
                display_question,
                flags=re.IGNORECASE,
            )
            cue = re.search(
                rf"\b(?:in|from|book|work|text|novel)\s+{re.escape(tokens[0])}\b",
                query,
                flags=re.IGNORECASE,
            )
            if not exact_display and not cue:
                continue
        named.add(work)
    return sorted(named)


def _mentioned_work_groups(
    work_summaries: Sequence[Mapping[str, Any]],
    question: str,
    *,
    max_groups: int = 4,
) -> list[list[str]]:
    """Resolve explicitly named works/authors to bounded corpus work groups.

    Named authors and works are routing signals only. They do not establish any
    scholarly claim or source authority; they reserve retrieval coverage for
    corpus scopes the researcher explicitly requested.
    """

    query = _normalized_scope_text(question)
    if not query:
        return []

    explicitly_named = set(_explicitly_named_works(work_summaries, question))
    groups: list[list[str]] = []
    author_works: dict[str, set[str]] = {}
    for summary in work_summaries:
        work = str(summary.get("scope_label") or "").strip()
        if not work:
            continue
        if work in explicitly_named:
            groups.append([work])

        author_values = summary.get("source_authors")
        if not isinstance(author_values, (list, tuple, set)):
            author_values = []
        for raw_author in author_values:
            author = str(raw_author or "").strip()
            if not author or not _mentions_scope_author(question, author):
                continue
            key = _normalized_scope_text(author)
            author_works.setdefault(key, set()).add(work)

    groups.extend(sorted(works) for works in author_works.values())

    distinct: list[list[str]] = []
    for group in groups:
        works = sorted({str(work).strip() for work in group if str(work).strip()})
        if not works:
            continue
        # A specifically named work already satisfies the broader author group
        # containing it; do not consume another reserved evidence slot.
        if any(set(existing) & set(works) for existing in distinct):
            continue
        distinct.append(works)
        if len(distinct) >= max(1, int(max_groups)):
            break
    return distinct


_COMPARATIVE_SCOPE_PATTERN = re.compile(
    r"\b(?:compare|comparison|contrast|versus|vs\.?)\b",
    flags=re.IGNORECASE,
)
_NONEXCLUSIVE_SOURCE_DIRECTIVE_PATTERN = re.compile(
    r"\b(?:cite|citation|include|mention|consult|draw\s+on|use)\b",
    flags=re.IGNORECASE,
)
_STRONG_SINGLE_SOURCE_SUBJECT_PATTERN = re.compile(
    r"(?:['’]s\b|\bwhat\s+does\b|\baccording\s+to\b|"
    r"\b(?:novels?|works?|writings?|texts?)\s+by\b|\bin\s+the\s+(?:novels?|works?|writings?|texts?)\s+of\b)",
    flags=re.IGNORECASE,
)


def _exclusive_scope_works(
    groups: Sequence[Sequence[str]],
    question: str,
    *,
    explicitly_named_works: Sequence[str] = (),
) -> list[str]:
    """Return a closed documentary scope only when the request establishes one.

    Explicit work titles are the strongest deterministic signal: when the
    researcher names Work A and Work B as the objects of the request, retrieval
    is limited to exactly those works. A single named author can also close scope
    when that author is the subject. Citation/additive directives remain open,
    and author-level comparisons remain open unless work titles were enumerated.
    """

    text = str(question or "")
    explicit_works = sorted({
        str(work).strip()
        for work in explicitly_named_works
        if str(work).strip()
    })
    if (
        _NONEXCLUSIVE_SOURCE_DIRECTIVE_PATTERN.search(text)
        and not _STRONG_SINGLE_SOURCE_SUBJECT_PATTERN.search(text)
    ):
        return []
    if explicit_works:
        return explicit_works

    normalized_groups = [
        sorted({str(work).strip() for work in group if str(work).strip()})
        for group in groups
    ]
    normalized_groups = [group for group in normalized_groups if group]
    if len(normalized_groups) != 1 or _COMPARATIVE_SCOPE_PATTERN.search(text):
        return []
    return normalized_groups[0]


def _scope_work_summaries(
    store: ChromaStore,
    collections: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Collect compact author/work inventory for deterministic scope routing."""

    collection_names = [
        name
        for name in dict.fromkeys(
            str(collection.get("name") or "").strip()
            for collection in collections
        )
        if name
    ]
    if not collection_names:
        return []

    scope_inventory = getattr(store, "research_scope_inventory", None)
    if callable(scope_inventory):
        try:
            return [
                dict(item)
                for item in scope_inventory(collection_names)
                if isinstance(item, Mapping)
            ]
        except Exception:
            # Memory containment is an invariant, not an optimization. A compact
            # inventory failure must not fall back to work_stats(), which loads
            # every document in the collection and can ratchet API RSS per run.
            logger.warning(
                "Compact Work/author inventory failed; skipping inferred Research scope",
                exc_info=True,
            )
            return []

    # Compatibility fallback for lightweight test doubles or older store
    # implementations. Production ChromaStore must not take this path because
    # work_stats() materializes every source document to compute word counts.
    work_summaries: dict[str, dict[str, Any]] = {}
    work_stats = getattr(store, "work_stats", None)
    if not callable(work_stats):
        return []
    for name in collection_names:
        try:
            rows = work_stats(name)
        except Exception:
            logger.debug(
                "Could not inspect fallback Work inventory for explicit Research scope",
                exc_info=True,
            )
            continue
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            work = source_work_label(row)
            if not work:
                continue
            summary = work_summaries.setdefault(
                work,
                {"scope_label": work, "source_authors": set()},
            )
            author = source_author(row)
            if author:
                summary["source_authors"].add(author)

    return [
        {
            "scope_label": item["scope_label"],
            "source_authors": sorted(item["source_authors"]),
        }
        for item in work_summaries.values()
    ]


def _explicit_scope_work_groups(
    store: ChromaStore,
    collections: Sequence[Mapping[str, Any]],
    question: str,
) -> list[list[str]]:
    """Collect author/work targets from the searched corpus inventory."""

    return _mentioned_work_groups(
        _scope_work_summaries(store, collections),
        question,
    )


def _scope_rag_candidates(
    rows: list[dict[str, Any]],
    collection: dict[str, Any],
    locale_codes: set[str],
) -> list[dict[str, Any]]:
    if collection.get("collection_role") == "language":
        return rows
    scoped: list[dict[str, Any]] = []
    for candidate in rows:
        record = candidate.get("record") or {}
        language_value = record.get("document_language")
        if language_value is None:
            language_value = record.get("document_languages")
        codes = ChromaStore._record_language_codes(language_value)
        # Records that declare no language cannot be excluded by a locale
        # filter; dropping them made small single-work corpora return nothing.
        if not codes or not locale_codes or codes & locale_codes:
            scoped.append(candidate)
    return scoped
