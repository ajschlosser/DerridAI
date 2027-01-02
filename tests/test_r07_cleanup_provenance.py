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

"""R07 / T07 acceptance: aggressive cleanup preserves source through provenance.

Why: text cleanup may aggressively normalize extraction noise (owner ruling
D03), but that is only safe because the untouched source-extracted text is
always preserved and the reviewer gets a reconstructible delta to compare.
This suite pins the T07 acceptance criteria for the cleanup module:

- the protected character classes (negations, a repeated qualification,
  lexical hyphens, the word ``civil``, a standalone ``I``, a year, damaged
  characters) survive cleanup or are declared removed while the original
  keeps them;
- positive controls prove the aggressive rules actually fire: a truly
  wrapped word is rejoined and page-number furniture is removed;
- the stored delta is lossless and reconstructible in both directions, even
  beyond the size the previous revision truncated at;
- a reviewer can accept, reject, undo, and reconstruct the original; and
- a late cleanup that changes committed text advances the record revision.

How: the pure ``apply_automatic_text_cleanup`` / ``_clean_text_value``
helpers and one repository round-trip over curated, deterministic inputs.
This complements ``test_text_cleanup_conservation.py`` (word-level
conservation and layout preservation) rather than repeating it: here the
question is never "did a word vanish" but "is every change declared, and is
the original always recoverable".
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import types
from pathlib import Path

import pytest

try:
    import chromadb  # type: ignore  # noqa: F401
except ModuleNotFoundError:
    sys.modules["chromadb"] = types.SimpleNamespace()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

from app.corpus import corpus_builder as cb  # noqa: E402

# A single record carrying every protected character class T07 names, plus the
# two positive controls. Line breaks are placed so the aggressive rules fire
# predictably: "12"/"348" are boundary page numbers, the wrapped word splits
# across lines 11/12, and the damaged glyph sits mid-body on line 9.
_T07_CORPUS = "\n".join([
    "ON DE LA HOSPITALITÉ",
    "12",
    "The trace is not a presence, and it never was a simple origin.",
    "No archive closes the circle, and in a sense every reading of",
    "the well-known gesture of the gift repeats itself in a sense.",
    "I",
    "Derrida writes that the civil concept of hospitality remains",
    "conditional, and the year 1953 marks no decision about the",
    "coming of the event, though the mark of the trait stays",
    "damaged: the glyph \ufffd remains in the extracted line.",
    "in a sense, and in a sense the self-deconstruction of what",
    "comes continues beyond every horizon of expectation, responsi-",
    "bility beyond every arrival that was ever promised or feared.",
    "348",
])

_DAMAGED_LINE = "damaged: the glyph \ufffd remains in the extracted line."

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _record(text: str, **extra: object) -> dict:
    record = {"record_id": "r1", "text": text, "text_length": len(text)}
    record.update(extra)
    return record


def _apply_delta(source: str, diff: str, *, reverse: bool = False) -> str:
    """Apply a stored unified diff to its source text in either direction.

    Forward mode reconstructs the cleaned text from the original; reverse mode
    reconstructs the original from the cleaned text. The cleanup history stores
    the line-oriented diff (``lineterm=""``), so both sides are line sequences.
    Raising on anything that does not apply cleanly is what makes a truncated
    or lossy delta fail the test instead of silently passing.
    """
    src = source.splitlines()
    out: list[str] = []
    pos = 0
    lines = diff.splitlines()
    i = 0
    seen_hunk = False
    while i < len(lines):
        line = lines[i]
        match = _HUNK_RE.match(line)
        if match is None:
            i += 1
            if not seen_hunk:
                continue  # file header (--- / +++) before the first hunk
            raise ValueError(f"unexpected diff content outside a hunk: {line!r}")
        seen_hunk = True
        start = int(match.group(3) if reverse else match.group(1)) - 1
        if start < pos:
            raise ValueError("diff hunks are out of order")
        out.extend(src[pos:start])
        pos = start
        i += 1
        while i < len(lines):
            body = lines[i]
            if _HUNK_RE.match(body):
                break
            tag = body[:1]
            if tag == " ":
                if pos >= len(src):
                    raise ValueError("diff context overruns the source text")
                out.append(src[pos])
                pos += 1
            elif tag == "-":
                if reverse:
                    out.append(body[1:])  # original-only line: re-inserted going backward
                else:
                    pos += 1              # original-only line: skipped going forward
            elif tag == "+":
                if reverse:
                    pos += 1              # cleaned-only line: skipped going backward
                else:
                    out.append(body[1:])  # cleaned-only line: inserted going forward
            else:
                raise ValueError(f"unexpected diff line: {body!r}")
            i += 1
    out.extend(src[pos:])
    return "\n".join(out)


# --- T07 protected character classes and positive controls -----------------


@pytest.mark.unit
def test_cleanup_enabled_preserves_every_protected_character_class():
    """Aggressive cleanup may restructure layout but never destroys meaning.

    Each protected class either survives in the cleaned text or is declared
    removed while the untouched original keeps it. The positive controls show
    the aggressive rules really fire: the truly wrapped word is rejoined and
    the page-number furniture is removed.
    """
    records = [_record(_T07_CORPUS, record_revision=1)]
    report = cb.apply_automatic_text_cleanup(records, sorted(cb.TEXT_CLEANUP_RULES))
    record = records[0]

    assert report["records_changed"] == 1
    # Source truth: the original is preserved byte-for-byte.
    assert record["source_extracted_text"] == _T07_CORPUS
    cleaned = record["text"]
    cleaned_lines = [line.strip() for line in cleaned.splitlines()]

    # Positive controls: the aggressive rules actually did their job.
    assert "responsibility" in cleaned, "a truly wrapped word must be rejoined"
    assert "responsi-\nbility" not in cleaned
    assert "12" not in cleaned_lines, "a boundary page number must be removed"
    assert "348" not in cleaned_lines

    # Protected classes: negations, repeated qualification, lexical hyphens,
    # the word "civil", a standalone "I", and a year all survive in place.
    assert re.search(r"\bnot\b", cleaned)
    assert re.search(r"\bnever\b", cleaned)
    assert re.search(r"\bno\b", cleaned)
    assert cleaned.count("in a sense") >= 2, "the repeated qualification survives"
    assert "well-known" in cleaned, "a lexical hyphen survives"
    assert "self-deconstruction" in cleaned
    assert re.search(r"\bcivil\b", cleaned), "the word 'civil' survives"
    assert "I" in cleaned_lines, "the standalone 'I' survives"
    assert "1953" in cleaned, "the year survives"

    # Damaged characters: the rule may drop the line, but only as a declared
    # removal, and the untouched original still carries the damaged glyph.
    assert "\ufffd" not in cleaned
    assert "\ufffd" in record["source_extracted_text"]
    removed = record["text_cleanup_report"]["removed_lines"]
    assert _DAMAGED_LINE in removed
    assert "12" in removed and "348" in removed

    # Every removal is declared in the change mapping, attributed to a rule.
    change_log = record["text_cleanup_report"]["change_log"]
    removal_entries = {entry["line"] for entry in change_log if entry["kind"] == "line_removal"}
    assert removal_entries == set(removed)
    assert any(
        entry["kind"] == "hyphen_join" and "responsi-" in entry["context"]
        for entry in change_log
    ), "the hyphen join is declared with its fragment"
    # A cleanup that changed committed text advanced the revision.
    assert record["record_revision"] == 2


@pytest.mark.unit
def test_cleanup_disabled_leaves_the_extracted_text_untouched():
    """With cleanup disabled the pipeline is the identity: nothing is lost.

    The protected classes need no rescue when no rule runs; the text, the
    revision, and the absence of any provenance binding are all unchanged.
    """
    records = [_record(_T07_CORPUS, record_revision=1)]
    report = cb.apply_automatic_text_cleanup(records, [])
    assert report["records_changed"] == 0
    assert report["revisions_advanced"] == 0
    record = records[0]
    assert record["text"] == _T07_CORPUS
    assert record["record_revision"] == 1
    assert "source_extracted_text" not in record
    assert "text_revision_history" not in record


# --- Reconstructible, lossless delta ----------------------------------------


@pytest.mark.unit
def test_delta_is_reconstructible_in_both_directions():
    """The stored delta reconstructs original and cleaned exactly, both ways.

    Forward application reproduces the cleaned text from the original; reverse
    application reproduces the original from the cleaned text. The recorded
    hashes must agree with the text they claim to describe.
    """
    records = [_record(_T07_CORPUS, record_revision=1)]
    cb.apply_automatic_text_cleanup(records, sorted(cb.TEXT_CLEANUP_RULES))
    record = records[0]
    entry = record["text_revision_history"][-1]
    diff = entry["diff"]
    assert diff

    assert _apply_delta(record["source_extracted_text"], diff) == record["text"]
    assert _apply_delta(record["text"], diff, reverse=True) == record["source_extracted_text"]

    assert entry["previous_sha256"] == hashlib.sha256(_T07_CORPUS.encode("utf-8")).hexdigest()
    assert entry["text_sha256"] == hashlib.sha256(record["text"].encode("utf-8")).hexdigest()
    assert entry["source_extracted_sha256"] == hashlib.sha256(
        record["source_extracted_text"].encode("utf-8")
    ).hexdigest()
    assert entry["previous_length"] == len(_T07_CORPUS)
    assert entry["text_length"] == len(record["text"])


@pytest.mark.unit
def test_delta_stays_lossless_beyond_the_old_truncation_cap():
    """A diff larger than the previous 20k cap must still apply both ways.

    The earlier revision stored ``diff[:20000]``, silently hiding changes on
    large records. This record's diff exceeds that size; reconstruction must
    still be exact, and the whitespace-only change must be declared rather
    than reported as a zero-change modification.
    """
    text = "\n".join(
        f"Clause {i} of the argument continues across the layout with enough "
        f"length to carry a complete and meaningful thought.   "
        for i in range(200)
    )
    records = [_record(text, record_revision=1)]
    report = cb.apply_automatic_text_cleanup(records, sorted(cb.TEXT_CLEANUP_RULES))
    record = records[0]
    entry = record["text_revision_history"][-1]

    assert len(entry["diff"]) > 20000, "this fixture must exceed the old truncation cap"
    assert _apply_delta(record["source_extracted_text"], entry["diff"]) == record["text"]
    assert _apply_delta(record["text"], entry["diff"], reverse=True) == record["source_extracted_text"]
    # The change is declared (trailing-space strip), not a silent no-op report.
    assert report["changes"] > 0
    assert any(
        entry["kind"] == "trailing_space_strip"
        for entry in record["text_cleanup_report"]["change_log"]
    )


@pytest.mark.unit
def test_character_repair_is_declared_with_a_count():
    """Ligature and soft-hyphen repair is a declared change with a count."""
    text = "The o\uFB03ce of the argument\u00ad is not a simple one."
    records = [_record(text, record_revision=1)]
    cb.apply_automatic_text_cleanup(records, sorted(cb.TEXT_CLEANUP_RULES))
    record = records[0]

    assert record["text"] == "The office of the argument is not a simple one."
    assert record["source_extracted_text"] == text, "the damaged original is preserved"
    repairs = [
        entry for entry in record["text_cleanup_report"]["change_log"]
        if entry["kind"] == "character_repair"
    ]
    assert len(repairs) == 1
    assert repairs[0]["repairs"] == 2  # one ligature and one soft hyphen


# --- Accept / reject / undo / reconstruction --------------------------------


@pytest.mark.unit
def test_reviewer_can_accept_reject_undo_and_reconstruct_the_original():
    """Accept keeps the cleaned text; reject/undo restores the source exactly.

    The provenance chain must also survive a late re-clean: the bound original
    is never overwritten, and each cleanup revision chains by hash.
    """
    records = [_record(_T07_CORPUS, record_revision=1)]
    cb.apply_automatic_text_cleanup(records, sorted(cb.TEXT_CLEANUP_RULES))
    record = records[0]
    cleaned = record["text"]
    original = record["source_extracted_text"]

    # Accept: the cleaned text and its declaration are what the reviewer keeps.
    assert record["text_cleanup_status"] == "automatic"
    assert record["text_cleanup_report"]["changes"] > 0
    assert record["text_revision_history"][-1]["text_sha256"] == hashlib.sha256(
        cleaned.encode("utf-8")
    ).hexdigest()

    # Reject / undo: restoring the bound original recovers the source exactly,
    # including everything the aggressive rules dropped.
    record["text"] = original
    assert record["text"] == _T07_CORPUS
    assert "\ufffd" in record["text"]
    assert "12" in record["text"].splitlines()

    # A late re-clean after undo is deterministic and chains the provenance.
    cb.apply_automatic_text_cleanup(records, sorted(cb.TEXT_CLEANUP_RULES))
    assert record["text"] == cleaned, "re-cleaning the restored original is deterministic"
    assert record["source_extracted_text"] == _T07_CORPUS, "the bound original is never overwritten"
    assert record["record_revision"] == 3
    assert len(record["text_revision_history"]) == 2
    first, second = record["text_revision_history"]
    assert second["previous_sha256"] == first["previous_sha256"]
    assert second["source_extracted_sha256"] == first["source_extracted_sha256"]


@pytest.mark.unit
def test_a_later_cleanup_never_overwrites_an_already_bound_original():
    """A record whose source text is already bound keeps that binding."""
    bound = "IMMUTABLE EXTRACTION."
    pre_cleanup = "ON COSMOPOLITANISM\n12\nBody text continues."
    records = [_record(pre_cleanup, record_revision=2, source_extracted_text=bound)]
    cb.apply_automatic_text_cleanup(records, sorted(cb.TEXT_CLEANUP_RULES))
    record = records[0]

    assert record["source_extracted_text"] == bound, "setdefault must not overwrite"
    assert record["text"] != pre_cleanup, "the layout noise was still cleaned"
    entry = record["text_revision_history"][-1]
    assert entry["previous_sha256"] == hashlib.sha256(pre_cleanup.encode("utf-8")).hexdigest()
    assert entry["source_extracted_sha256"] == hashlib.sha256(bound.encode("utf-8")).hexdigest()


@pytest.mark.unit
def test_a_late_reclean_chains_provenance_and_keeps_the_original():
    """A second cleanup pass advances the revision and preserves the original.

    Removing the first layer of furniture shifts the record boundaries, so a
    line that was interior on the first pass becomes furniture on the next.
    The bound original is untouched, the revision keeps advancing, and each
    history entry chains to the text the previous pass produced.
    """
    chain_text = "\n".join([
        "ON COSMOPOLITANISM",
        "The argument proceeds.",
        "It is not a simple one.",
        "xii",
        "viii",
        "A final clause.",
        "348",
    ])
    records = [_record(chain_text, record_revision=1)]
    rules = sorted(cb.TEXT_CLEANUP_RULES)
    cb.apply_automatic_text_cleanup(records, rules, document_terms=["On Cosmopolitanism"])
    first_cleaned = records[0]["text"]

    cb.apply_automatic_text_cleanup(records, rules, document_terms=["On Cosmopolitanism"])
    record = records[0]

    assert record["source_extracted_text"] == chain_text, "the original is never overwritten"
    assert "xii" not in record["text"], "the shifted boundary is cleaned on the late pass"
    assert record["record_revision"] == 3, "each committed cleanup advances the revision"
    assert len(record["text_revision_history"]) == 2
    assert record["text_revision_history"][-1]["previous_sha256"] == hashlib.sha256(
        first_cleaned.encode("utf-8")
    ).hexdigest()


# --- Revision discipline ----------------------------------------------------


@pytest.mark.unit
def test_a_committed_cleanup_advances_the_record_revision():
    """A cleanup that changes committed text must not be revision-blind.

    Evidence pins and staleness guards are bound to record_revision; a cleanup
    that changed the text without advancing it would leave those guards
    describing content that no longer exists.
    """
    dirty = "Running head\n12\nThe body text continues here and keeps going."
    records = [_record(dirty, record_revision=3)]
    report = cb.apply_automatic_text_cleanup(records, sorted(cb.TEXT_CLEANUP_RULES))
    assert report["revisions_advanced"] == 1
    assert records[0]["record_revision"] == 4
    assert records[0]["source_extracted_text"] == dirty


@pytest.mark.unit
def test_an_unchanged_record_keeps_its_revision_and_binds_no_provenance():
    """A cleanup with nothing to do touches neither the revision nor the record."""
    clean = "The trace is not a simple presence."
    records = [_record(clean, record_revision=5)]
    report = cb.apply_automatic_text_cleanup(records, sorted(cb.TEXT_CLEANUP_RULES))
    assert report["records_changed"] == 0
    assert report["revisions_advanced"] == 0
    record = records[0]
    assert record["record_revision"] == 5
    assert record["text"] == clean
    assert "source_extracted_text" not in record
    assert "text_revision_history" not in record


@pytest.mark.integration
def test_a_late_cleanup_committed_through_the_repository_advances_the_revision(tmp_path):
    """The full loop: cleanup, commit through the repository, revision persists.

    This is the "late cleanup that is committed" case from T07 end to end: a
    persisted Record is cleaned, saved, and reloaded, and the advanced revision
    plus the preserved original and diff all survive persistence.
    """
    from app.config import APP_VERSION

    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    asset = {
        "asset_id": "a", "sha256": "x", "filename": "x.pdf", "page_count": 1, "block_count": 2,
        "ocr_pages": 0, "warnings": [], "metadata": {}, "pages": [],
    }
    cb._json_write(repo.asset_meta_path("a"), asset)
    blocks = [
        {"block_id": "b1", "page": 1, "bbox": [0, 0, 1, 1], "type": "paragraph",
         "text": "First sentence.", "extraction_method": "native", "confidence": 1.0},
        {"block_id": "b2", "page": 1, "bbox": [0, 0, 1, 1], "type": "paragraph",
         "text": "Second sentence.", "extraction_method": "native", "confidence": 1.0},
    ]
    with repo.asset_blocks_path("a").open("w", encoding="utf-8") as handle:
        for block in blocks:
            handle.write(json.dumps(block) + "\n")
    build = repo.create_build({
        "asset_id": "a", "source_sha256": "x", "source_filename": "x.pdf", "source_page_count": 1,
        "source_block_count": 2, "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION,
        "profile_version": 1, "app_version": APP_VERSION, "provider": "ollama", "model": "test",
        "request": {}, "warnings": [],
    })
    build_id = build["build_id"]
    dirty = "Running head\n12\nThe body text continues here."
    repo.save_records(build_id, [{
        "record_id": "r1", "record_revision": 1, "text": dirty, "text_length": len(dirty),
        "source_asset_id": "a", "source_block_ids": ["b1"],
        "source_spans": [{"block_id": "b1", "page": 1}],
        "metadata_field_status": {}, "metadata_stage_status": {},
        "review_disposition": "pending", "accepted": False, "rejected": False, "needs_review": False,
    }])

    loaded = repo.load_records(build_id)
    cb.apply_automatic_text_cleanup(loaded, sorted(cb.TEXT_CLEANUP_RULES))
    repo.save_records(build_id, loaded)

    persisted = repo.get_record(build_id, "r1")
    assert persisted["record_revision"] == 2, "the committed cleanup advanced the revision"
    assert persisted["source_extracted_text"] == dirty
    assert persisted["text"] != dirty
    assert persisted["text_revision_history"][-1]["diff"]
