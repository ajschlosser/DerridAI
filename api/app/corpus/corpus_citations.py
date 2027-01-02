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

"""Citation formatting shared by Corpus Builder and Research without retrieval imports."""

from __future__ import annotations

import re
from typing import Any

from ..bibliography import _mla_author_name, _mla_citation
from ..locator_contract import TIME, locator_fields
from ..research.research_semantics import source_author, source_work_label
from .corpus_models import translation_disclosure, translation_disclosure_text


def _translation_disclosure_note(record: dict[str, Any]) -> str:
    """The documentary translation disclosure as one deterministic sentence.

    Owner ruling D20 preserves the disclosure from import through evidence
    selection, publication and citation: a citation of a disclosed translation
    carries what the Record itself declares about how its text came to be in
    its current language. The resolver and renderer are the contract functions
    in ``corpus_models`` — the citation surface only renders them, so every
    consumer states the same disclosure. An undeclared Record renders nothing
    (omitted is not a state), and a declared method is never invented.
    """
    return translation_disclosure_text(translation_disclosure(record))


def _time_span_bounds(record: dict[str, Any]) -> list[tuple[float | int, float | int, str]]:
    """(start seconds, end seconds, speaker) for the record's time locators.

    Resolution goes through the locator contract: a time span's seconds come
    from its explicit time keys or its marker-resolved generic pair, exactly
    as recorded. A time span whose bounds are missing or unusable contributes
    no timestamp — its review marker is the channel for that state, and the
    contract never invents a bound here.
    """
    resolved: list[tuple[float | int, float | int, str]] = []
    for span in record.get("source_spans") or []:
        if not isinstance(span, dict):
            continue
        fields = locator_fields(span)
        if fields["locator_kind"] != TIME:
            continue
        start, end = fields["time_start"], fields["time_end"]
        if start is None or end is None:
            continue
        resolved.append((start, end, str(span.get("speaker") or "")))
    return resolved


def _citation_strings(record: dict[str, Any]) -> tuple[str, str]:
    # Author stays document authorship only (cELF remediation R24): a speaker
    # field is who is heard in a record, never who wrote it. When no author is
    # recorded the citation simply omits one — it is never fabricated from a
    # speaker identity.
    author = source_author(record)
    work = source_work_label(record)
    edition = str(record.get("edition") or "")
    year = record.get("year") or ""
    page_start = record.get("page_start")
    page_end = record.get("page_end")
    translator = str(record.get("translator") or "")

    last = author.split()[-1] if author.split() else author
    if page_start is None:
        pages = ""
    elif page_end is None or page_end == page_start:
        pages = str(page_start)
    else:
        pages = f"{page_start}-{page_end}"
    timed = _time_span_bounds(record)
    if timed:
        from ..source.source_audio import _timestamp_label

        pages = "; ".join(
            _timestamp_label(start, end) + (f" [{speaker}]" if speaker else "")
            for start, end, speaker in timed
        )
    # MLA in-text form: author surname and short title, then the locator with
    # no comma, colon or "p." ("Derrida, Of Grammatology 61"). The title is
    # kept because one answer often cites several works by the same author;
    # MLA drops the subtitle in the short form. No year: MLA in-text
    # citations do not use one. Nothing is invented when a field is absent.
    short_title = work.split(": ", 1)[0].strip()
    citation_head = ", ".join(part for part in (last, short_title) if part)
    inline = " ".join(part for part in (citation_head, pages) if part)

    parts = author.split()
    reversed_name = (
        f"{parts[-1]}, {' '.join(parts[:-1])}"
        if len(parts) > 1 else author
    )
    # The disclosure rides the full citation (D20): the in-text form stays
    # compact, as MLA in-text citations carry no notes.
    disclosure_note = _translation_disclosure_note(record)
    full = (
        # No author is assumed: when the record names none, the citation simply omits it.
        f"{reversed_name + '. ' if reversed_name else ''}{work}."
        f"{f' {translator} trans.' if translator else ''}"
        f"{f' {edition}.' if edition else ''}"
        f"{f' {year}.' if year else ''}"
        f"{f' {disclosure_note}' if disclosure_note else ''}"
    )
    return inline.strip(), re.sub(r"\s+", " ", full).strip()


def _markdown_italic(value: str) -> str:
    """Mark a title for italics unless its own characters would break the markup."""
    text = value.strip()
    if not text or "*" in text or text[0] == "_" or text[-1] == "_":
        return text
    return f"*{text}*"


def _mla_metadata(record: dict[str, Any]) -> dict[str, Any]:
    publisher = str(record.get("publisher") or "").strip()
    edition = str(record.get("edition") or "").strip()
    return {
        "source_type": record.get("source_type") or record.get("document_type") or "book",
        "document_author": source_author(record),
        "document_title": source_work_label(record),
        "translator": record.get("translator"),
        "editor": record.get("editor"),
        # Ingestion stores the publisher as the edition when no edition is known.
        "edition": "" if edition and edition == publisher else edition,
        "publisher": publisher,
        "publication_year": record.get("publication_year") or record.get("year"),
        "container_title": record.get("container_title") or record.get("book_title"),
        "journal_title": record.get("journal_title"),
        "volume": record.get("volume"),
        "issue": record.get("issue"),
        "doi": record.get("doi"),
        "url": record.get("url"),
    }


def mla_works_cited_entry(record: dict[str, Any]) -> str:
    """One MLA 9 Works Cited entry from recorded metadata; titles carry Markdown italics.

    Values are formatted, never corrected: a wrong recorded year stays visible for review.
    A disclosed translation adds its documentary disclosure note (D20): the method,
    the declared translator and the original reference ride the entry that cites the work.
    """
    entry = re.sub(r"\s+", " ", _mla_citation(_mla_metadata(record), emphasis=_markdown_italic)).strip()
    disclosure_note = _translation_disclosure_note(record)
    return f"{entry} {disclosure_note}" if disclosure_note else entry


def _mla_locator(record: dict[str, Any]) -> str:
    timed = _time_span_bounds(record)
    if timed:
        from ..source.source_audio import _timestamp_label

        return "; ".join(_timestamp_label(start, end) for start, end, _speaker in timed)
    start, end = record.get("page_start"), record.get("page_end")
    if start is None:
        return ""
    return str(start) if end is None or end == start else f"{start}\u2013{end}"


def mla_in_text(record: dict[str, Any], *, include_title: bool) -> str:
    """MLA 9 parenthetical citation: author and locator, adding the title when one
    author has several cited works or the Record names no author."""
    author = source_author(record)
    last = author.split()[-1] if author.split() else ""
    # MLA short title: the subtitle is dropped, as in the run's inline citation.
    title = source_work_label(record).split(": ", 1)[0].strip()
    head = last
    if title and (include_title or not last):
        italic = _markdown_italic(title)
        head = f"{last}, {italic}" if last else italic
    locator = _mla_locator(record)
    body = " ".join(part for part in (head, locator) if part)
    # Nothing recorded to cite: no citation rather than an empty "()".
    return f"({body})" if body else ""


def _sort_key(entry: str) -> str:
    plain = entry.replace("*", "").casefold()
    return re.sub(r"^(a|an|the)\s+", "", plain)


def mla_works_cited(records: list[dict[str, Any]], extra: list[str] | tuple[str, ...] = ()) -> list[str]:
    """Alphabetical MLA 9 Works Cited, one entry per work, with three hyphens for a
    repeated author. ``extra`` entries (recorded citations whose Record is not
    available) are sorted in as written."""
    seen: set[str] = set()
    entries: list[tuple[str, str, str]] = [(_sort_key(entry), "", entry) for entry in dict.fromkeys(extra) if entry]
    for record in records:
        entry = mla_works_cited_entry(record)
        key = str(record.get("canonical_work_id") or entry)
        if not entry or key in seen or entry in {item[2] for item in entries}:
            continue
        seen.add(key)
        author = source_author(record)
        prefix = (_mla_author_name(author).rstrip(". ") + ". ") if author else ""
        entries.append((_sort_key(entry), prefix, entry))
    entries.sort(key=lambda item: item[0])
    out: list[str] = []
    previous = None
    for _, prefix, entry in entries:
        if prefix and prefix == previous and entry.startswith(prefix):
            out.append("---. " + entry[len(prefix):])
        else:
            out.append(entry)
        previous = prefix or None
    return out
