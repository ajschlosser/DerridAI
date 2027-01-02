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

"""Deterministic text-cleanup rules for extracted Record text.

This module owns the model-free cleanup pass that Corpus Builder applies to
extracted text: page-number furniture, repeated short lines, line
hyphenation, paragraph rewrapping, empty lines, OCR artifacts, and
whitespace. Cleanup may be aggressive about layout noise; what makes it
safe is provenance (D03), so every changed Record keeps:

- the untouched original in ``source_extracted_text`` (never overwritten);
- a complete declaration of what changed: every removed line with the rule
  that removed it, and a per-change ``change_log`` with bounded context;
- a lossless unified diff between the text as it was before cleanup and
  the cleaned text, so a reviewer can compare, reject, or reconstruct the
  original from the retained delta; and
- an advanced ``record_revision`` when the text changed, so revision-bound
  pins and staleness guards see a committed cleanup.

Poetry and block quotations are recognized and kept; line joins preserve
poetry/quote layout. The diff and change log are deliberately unbounded:
a truncated delta would hide exactly the changes a reviewer needs to see.

Moved out of corpus_builder.py; the facade re-exports the public cleanup
surface so existing import sites keep working.
"""

from __future__ import annotations

import difflib
import hashlib
import re
import unicodedata
from collections import Counter
from typing import Any

from ..record_revision import declared_record_revision
from .corpus_record_quality import iso_now

TEXT_CLEANUP_RULES = {
    "page_numbers", "repeated_short_lines", "line_hyphenation",
    "paragraph_lines", "empty_lines", "ocr_artifacts", "whitespace",
}
_PAGE_NUMBER_LINE_RE = re.compile(r"^\s*(?:page\s+)?(?:[ivxlcdm]+|\d{1,4})\s*$", re.I)
_QUOTE_OR_LIST_LINE_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)]|[a-z][.)]|[ivxlcdm]+[.)]|[>»«“”\"'])\s*", re.I)
_SENTENCE_END_LINE_RE = re.compile(r"[.!?…:;][\]\)\}\"'»”’]*\s*$")
_HEADINGISH_LINE_RE = re.compile(r"^\s*(?:[A-ZÀ-ÖØ-Þ][A-ZÀ-ÖØ-Þ0-9 '\u2019\-–—:;,.]{3,}|.{0,80}:)\s*$")
_OCR_GARBAGE_RE = re.compile(r"(?:\ufffd|[|¦]{3,}|[_~^]{4,}|(?:[^\w\s.,;:!?()'\"–—-]){5,})")


_OCR_BOILERPLATE_RE = re.compile(r"(?:downloaded\s+from|all\s+use\s+subject\s+to|digitized\s+by\s+the\s+internet\s+archive|created\s+from\s+.+ebooks|ebook\s+central|jstor\.org|proquest\s+ebook)", re.I)

# Extraction artifacts with unambiguous typographic meaning: soft hyphens,
# zero-width marks, byte-order marks, and compatibility ligatures. The
# cleanup change log reports how many source characters each pass replaced.
# Annotated with str|int values so the mapping is invariant-compatible with
# ``str.maketrans`` (a bare dict[str, str] is rejected by the type checker).
_OCR_CHARACTER_REPLACEMENTS: dict[str, str | int] = {
    "\u00ad": "", "\u200b": "", "\u200c": "", "\u200d": "", "\ufeff": "",
    "ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl",
}

_LINE_HYPHENATION_RE = re.compile(r"(?<=[A-Za-zÀ-ÖØ-öø-ÿ])-\s*\n\s*(?=[A-Za-zÀ-ÖØ-öø-ÿ])")

_CONTEXT_CHARS = 40


def _bounded_context(left: str, right: str) -> str:
    """A small local fragment around a layout join, for the change log."""
    return left[-_CONTEXT_CHARS:] + "\n" + right[:_CONTEXT_CHARS]


def _looks_like_poetry_or_quotation(lines: list[str]) -> bool:
    meaningful = [line.strip() for line in lines if line.strip()]
    if len(meaningful) < 4:
        return False
    short = sum(1 for line in meaningful if len(line) <= 52)
    quoted = sum(1 for line in meaningful if line.startswith(("\"", "“", "‘", "'", ">", "«")))
    # Poetry tends to be consistently short-lined; block quotations often keep
    # an explicit quotation marker. Preserve both rather than flattening them.
    return (short / len(meaningful) >= 0.72) or (quoted / len(meaningful) >= 0.5)


def _clean_wrapped_lines(text: str) -> tuple[str, int, list[dict[str, Any]]]:
    """Repair layout line wraps conservatively without flattening poetry/quotes.

    Returns the reflowed text, the number of joins, and one change-log entry
    per join with a bounded fragment of the joined lines, so every reflow is
    declared rather than silently applied.
    """
    paragraphs = re.split(r"(\n\s*\n)", text)
    out: list[str] = []
    changes = 0
    join_events: list[dict[str, Any]] = []
    trailing_strips = 0
    for part in paragraphs:
        if not part or re.fullmatch(r"\n\s*\n", part):
            out.append(part)
            continue
        lines = part.splitlines()
        if _looks_like_poetry_or_quotation(lines):
            out.append(part)
            continue
        joined: list[str] = []
        i = 0
        while i < len(lines):
            current = lines[i].rstrip()
            if i + 1 >= len(lines):
                joined.append(current)
                if current != lines[i]:
                    trailing_strips += 1
                break
            nxt = lines[i + 1].lstrip()
            can_join = bool(
                current.strip() and nxt.strip()
                and not _SENTENCE_END_LINE_RE.search(current)
                and not _QUOTE_OR_LIST_LINE_RE.match(current)
                and not _QUOTE_OR_LIST_LINE_RE.match(nxt)
                and not _HEADINGISH_LINE_RE.match(current)
                and not _HEADINGISH_LINE_RE.match(nxt)
                and (re.match(r"^[a-zà-öø-ÿ]", nxt) or len(current) >= 45)
            )
            if can_join:
                # Preserve hyphenated lexical compounds, but repair obvious
                # PDF line-break hyphenation when the next line starts lowercase.
                hyphenated = current.endswith("-") and re.match(r"^[a-zà-öø-ÿ]", nxt)
                merged = current[:-1] + nxt if hyphenated else current + " " + nxt
                joined.append(merged)
                join_events.append({
                    "rule": "paragraph_lines",
                    "kind": "hyphenated_line_join" if hyphenated else "line_join",
                    "context": _bounded_context(current, nxt),
                })
                changes += 1
                i += 2
            else:
                joined.append(current)
                if current != lines[i]:
                    trailing_strips += 1
                i += 1
        out.append("\n".join(joined))
    if trailing_strips:
        # Trailing-space stripping is part of the reflow contract; declare it
        # so a whitespace-only cleanup is never an undeclared change.
        join_events.append({"rule": "paragraph_lines", "kind": "trailing_space_strip", "lines": trailing_strips})
        changes += trailing_strips
    return "".join(out), changes, join_events


def _clean_text_value(text: str, rules: set[str], recurring_lines: set[str], document_terms: set[str] | None = None) -> tuple[str, dict[str, Any]]:
    """Apply cleanup rules and declare every change completely.

    The report is the cleanup's side of the provenance contract: ``removed_lines``
    lists every dropped line (uncapped, so nothing is removed undeclared), and
    ``change_log`` maps each change to the rule that made it with a bounded
    fragment of the affected text. Callers pair this with the untouched
    original so a reviewer can compare, reject, or reconstruct.
    """
    original = str(text or "")
    value = original
    document_terms = {term.casefold().strip() for term in (document_terms or set()) if term and len(term.strip()) >= 3}
    removed: list[str] = []
    change_log: list[dict[str, Any]] = []
    changes = 0
    if "ocr_artifacts" in rules:
        # Repair only extraction artefacts with unambiguous typographic meaning.
        # Do not guess at lexical errata here; uncertain corrections belong in
        # the opt-in LLM touch-up workflow.
        updated = value.translate(str.maketrans(_OCR_CHARACTER_REPLACEMENTS)).replace("\f", "\n")
        if updated != value:
            repairs = sum(value.count(ch) for ch in _OCR_CHARACTER_REPLACEMENTS) + value.count("\f")
            change_log.append({"rule": "ocr_artifacts", "kind": "character_repair", "repairs": repairs})
            changes += 1
            value = updated
    if "line_hyphenation" in rules:
        # Each line-break hyphenation is declared with the fragment it joined,
        # so a reviewer can see every place the hyphen disappeared.
        for match in _LINE_HYPHENATION_RE.finditer(value):
            start = max(0, match.start() - _CONTEXT_CHARS)
            end = min(len(value), match.end() + _CONTEXT_CHARS)
            change_log.append({
                "rule": "line_hyphenation",
                "kind": "hyphen_join",
                "context": value[start:end],
            })
        updated = _LINE_HYPHENATION_RE.sub("", value)
        if updated != value:
            changes += 1
            value = updated
    if rules & {"page_numbers", "repeated_short_lines", "ocr_artifacts"}:
        kept: list[str] = []
        raw_lines = value.splitlines()
        meaningful_indexes = [index for index, line in enumerate(raw_lines) if line.strip()]
        boundary_indexes = set(meaningful_indexes[:3] + meaningful_indexes[-3:])
        for index, line in enumerate(raw_lines):
            stripped = line.strip()
            normalized = stripped.casefold()
            remove = False
            removing_rule = ""
            if "page_numbers" in rules and index in boundary_indexes and _PAGE_NUMBER_LINE_RE.match(stripped):
                remove = True
                removing_rule = "page_numbers"
            elif "repeated_short_lines" in rules and index in boundary_indexes and normalized and len(normalized) <= 120 and (normalized in recurring_lines or normalized in document_terms):
                remove = True
                removing_rule = "repeated_short_lines"
            elif "ocr_artifacts" in rules:
                control_count = sum(1 for ch in stripped if unicodedata.category(ch) == "Cc" and ch not in "\t\n\r")
                printable = sum(1 for ch in stripped if ch.isalnum() or ch.isspace() or ch in ".,;:!?()[]{}'\"-–—")
                ratio = printable / max(1, len(stripped))
                if stripped and (_OCR_GARBAGE_RE.search(stripped) or _OCR_BOILERPLATE_RE.search(stripped) or "\ufffd" in stripped or control_count or (len(stripped) >= 5 and ratio < 0.55)):
                    remove = True
                    removing_rule = "ocr_artifacts"
            if remove:
                if stripped:
                    removed.append(stripped)
                    change_log.append({"rule": removing_rule, "kind": "line_removal", "line": stripped})
                changes += 1
            else:
                kept.append(line)
        value = "\n".join(kept)
    if "paragraph_lines" in rules:
        # A wrapped paragraph can span many physical PDF lines. Iterate a few
        # conservative passes so joining line 1→2 does not leave 2→3 behind.
        for _ in range(4):
            value, count, join_events = _clean_wrapped_lines(value)
            change_log.extend(join_events)
            changes += count
            if not count:
                break
    if "empty_lines" in rules:
        updated = re.sub(r"^[ \t]+$", "", value, flags=re.M)
        updated = re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", updated)
        if updated != value:
            change_log.append({"rule": "empty_lines", "kind": "blank_line_collapse"})
            changes += 1
            value = updated
    if "whitespace" in rules:
        updated = re.sub(r"[ \t]+\n", "\n", value)
        updated = re.sub(r"[ \t]{2,}", " ", updated).strip()
        if updated != value:
            change_log.append({"rule": "whitespace", "kind": "whitespace_normalization"})
            changes += 1
            value = updated
    return value, {
        "changed": value != original,
        "changes": changes,
        "removed_lines": removed,
        "change_log": change_log,
    }


def _recurring_cleanup_lines(records: list[dict[str, Any]], minimum_occurrences: int = 2) -> set[str]:
    """Detect running headers/footers only at record boundaries.

    Restricting detection to the first/last meaningful lines prevents recurring
    philosophical phrases inside the body from being mistaken for page furniture.
    """
    counts: Counter[str] = Counter()
    for record in records:
        meaningful = [line.strip() for line in str(record.get("text") or "").splitlines() if line.strip()]
        seen: set[str] = set()
        for stripped in meaningful[:3] + meaningful[-3:]:
            key = stripped.casefold()
            if not key or len(key) > 120 or _PAGE_NUMBER_LINE_RE.match(stripped) or key in seen:
                continue
            seen.add(key)
            counts[key] += 1
    return {key for key, count in counts.items() if count >= minimum_occurrences}


def apply_automatic_text_cleanup(records: list[dict[str, Any]], rules: list[str] | tuple[str, ...] | set[str], document_terms: list[str] | tuple[str, ...] | set[str] | None = None) -> dict[str, Any]:
    """Clean corpus text before enrichment while preserving source truth.

    Provenance contract (D03): the untouched original is kept in
    ``source_extracted_text`` and never overwritten by a later pass; the
    record gains a complete change declaration and a lossless diff; and a
    cleanup that changes committed text advances ``record_revision`` so
    revision-bound evidence pins and staleness guards observe it. Cleanup
    may be aggressive about layout; it may never be silent.
    """
    enabled = {str(rule) for rule in rules if str(rule) in TEXT_CLEANUP_RULES}
    recurring = _recurring_cleanup_lines(records)
    document_term_set = {str(term).strip() for term in (document_terms or []) if str(term).strip()}
    changed_records = 0
    total_changes = 0
    removed_line_count = 0
    revisions_advanced = 0
    for record in records:
        original = str(record.get("text") or "")
        cleaned, report = _clean_text_value(original, enabled, recurring, document_term_set)
        if not report["changed"]:
            continue
        # The source-extracted text is the scholarly original: bind it once
        # and never let a later cleanup pass overwrite it.
        record.setdefault("source_extracted_text", original)
        record["text"] = cleaned
        record["text_length"] = len(cleaned)
        record["text_cleanup_status"] = "automatic"
        record["text_cleanup_report"] = {
            "source": "automatic_pre_enrichment",
            "rules": sorted(enabled),
            "changes": int(report["changes"]),
            "removed_lines": list(report["removed_lines"]),
            "change_log": list(report["change_log"]),
            "at": iso_now(),
        }
        history = list(record.get("text_revision_history") or [])
        history.append({
            "at": iso_now(), "source": "automatic_cleanup",
            "previous_sha256": hashlib.sha256(original.encode("utf-8")).hexdigest(),
            "text_sha256": hashlib.sha256(cleaned.encode("utf-8")).hexdigest(),
            "source_extracted_sha256": hashlib.sha256(str(record.get("source_extracted_text") or "").encode("utf-8")).hexdigest(),
            "previous_length": len(original), "text_length": len(cleaned),
            # Lossless and deliberately unbounded: a truncated diff hides
            # changes from the reviewer the delta exists to inform. Line-
            # oriented like the human text-edit diff so every diff line stays
            # independent (keepends concatenates unterminated last lines).
            "diff": "\n".join(difflib.unified_diff(
                original.splitlines(), cleaned.splitlines(),
                fromfile="previous_text", tofile="cleaned_text", lineterm="",
            )),
            "resolved_source_issues": False,
        })
        record["text_revision_history"] = history[-50:]
        # A cleanup that changed the text is a committed content change:
        # advance the revision that evidence pins and staleness guards read.
        record["record_revision"] = declared_record_revision(record, operation="the text-cleanup edit") + 1
        revisions_advanced += 1
        changed_records += 1
        total_changes += int(report["changes"])
        removed_line_count += len(report["removed_lines"])
    return {
        "enabled": True,
        "rules": sorted(enabled),
        "records_changed": changed_records,
        "changes": total_changes,
        "removed_lines": removed_line_count,
        "revisions_advanced": revisions_advanced,
        "recurring_line_patterns": len(recurring),
    }
