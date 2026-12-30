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

"""Conservation properties for automatic text cleanup (FUTURE.md item 9).

Why: cleanup mutates scholarly text with regex rules before LLM enrichment.
The invariant that makes it safe is *declared* change only: everything
removed or altered must be accounted for by a rule and a report, the
original text must stay recoverable, and verse/quotation layouts must
survive untouched. These tests pin that contract across adversarial shapes
so future rule changes are deliberate.

How: pure helpers (``_clean_text_value``) and the public
``apply_automatic_text_cleanup`` over curated inputs - deterministic, no
random generators, because a flaky conservation test protects nothing.

Known boundary (characterized, not endorsed): ``line_hyphenation`` cannot
tell a true line-break hyphenation ("phi-" + newline + "losophical") from a
coincidental layout hyphen between two distinct words ("state-" + newline +
"of"); both lose the hyphen and join without a space. The characterization
test below pins the current behavior so any rule change is a decision, not
an accident. The conservation properties below therefore exclude line-final
hyphens from their corpus - they are covered by the characterization test.
"""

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

_WORD_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ0-9']+")


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(text.casefold())


# A record body exercising the removal rules without line-final hyphens:
# verse, a block quotation, and prose. All lines are short, so the
# poetry/quotation heuristic also protects this body from reflow - which is
# itself part of the conservation contract.
_PROSE_BODY = (
    "The trace is not a presence.\n"
    "It is the play of difference within\nevery sign.\n"
    "Verse survives cleanup:\n"
    "O short line\n"
    "O second line\n"
    "O third line\n"
    "O fourth line\n"
    "The block quotation stays whole:\n"
    "\u201cFirst quoted line\n"
    "Second quoted line\n"
    "Third quoted line\n"
    "Fourth quoted line\u201d\n"
)


def _records() -> list[dict]:
    """Two records sharing a running head, with page numbers at boundaries."""
    return [
        {
            "record_id": "r1",
            "text": f"ON COSMOPOLITANISM\n12\n{_PROSE_BODY}Downloaded from JSTOR.org",
            "text_length": 0,
        },
        {
            "record_id": "r2",
            "text": "ON COSMOPOLITANISM\n13\nAnother clause continues\nover a layout line.\nON COSMOPOLITANISM",
            "text_length": 0,
        },
    ]


@pytest.mark.unit
def test_cleanup_reports_every_removed_line_and_preserves_source_truth():
    """Removals are declared; the original text and a diff stay recoverable."""
    records = _records()
    originals = [record["text"] for record in records]
    report = cb.apply_automatic_text_cleanup(
        records, sorted(cb.TEXT_CLEANUP_RULES), document_terms=["On Cosmopolitanism"]
    )
    assert report["records_changed"] == 2
    for record, original in zip(records, originals):
        # Source truth: the untouched original is kept and diffed.
        assert record["source_extracted_text"] == original
        assert record["text_revision_history"][-1]["source"] == "automatic_cleanup"
        assert record["text_revision_history"][-1]["diff"]
        removed = record["text_cleanup_report"]["removed_lines"]
        # Declared removals: the running head, page numbers, and boilerplate
        # are the lines cleanup may drop, and each is reported.
        assert "ON COSMOPOLITANISM" in removed
        assert "12" in removed or "13" in removed
        if original.startswith("ON COSMOPOLITANISM\n12"):
            assert "Downloaded from JSTOR.org" in removed
        # Report honesty, both directions: a reported line is really gone.
        # (The converse - no unreported loss - is the word-level conservation
        # property below: joining preserves words while changing line
        # identity, so a line-level check would be wrong.)
        for line in removed:
            assert line not in record["text"]


@pytest.mark.unit
def test_cleanup_loses_no_word_outside_declared_removals():
    """Word conservation: every original word survives or lands in a removed line.

    This is the property FUTURE.md item 9 asks for - no word loss outside
    declared rules. The corpus excludes line-final hyphens (characterized
    separately) so joining and whitespace rules can only preserve or drop
    whole lines, never merge or invent tokens.
    """
    records = _records()
    report = cb.apply_automatic_text_cleanup(
        records, sorted(cb.TEXT_CLEANUP_RULES), document_terms=["On Cosmopolitanism"]
    )
    assert report["records_changed"] == 2
    for record in records:
        original_words = _words(record["source_extracted_text"])
        cleaned_words = _words(record["text"])
        removed_words = {
            word
            for line in record["text_cleanup_report"]["removed_lines"]
            for word in _words(line)
        }
        # No token invented: everything in the cleaned text was in the source.
        assert set(cleaned_words) <= set(original_words)
        # No silent loss: every source word is in the cleaned text or in a
        # reported removed line.
        lost = [
            word for word in original_words
            if word not in cleaned_words and word not in removed_words
        ]
        assert lost == []


@pytest.mark.unit
def test_verse_and_block_quotation_layouts_survive_verbatim():
    """Layout-sensitive text is never reflowed by the paragraph rule."""
    verse = "O short line\nO second line\nO third line\nO fourth line"
    cleaned, report = cb._clean_text_value(verse, {"paragraph_lines"}, set())
    assert cleaned == verse
    assert report["changed"] is False

    block = "\u201cFirst quoted line\nSecond quoted line\nThird quoted line\nFourth quoted line\u201d"
    cleaned, report = cb._clean_text_value(block, {"paragraph_lines"}, set())
    assert cleaned == block
    assert report["changed"] is False


@pytest.mark.unit
def test_prose_paragraph_joins_across_layout_lines():
    """The joining counterpart: prose laid out across lines is reflowed."""
    text = (
        "It is the play of difference within every sign and the trace\n"
        "is not a presence but a movement which complicates every simple\n"
        "opposition we might be tempted to make about it.\n"
    )
    cleaned, report = cb._clean_text_value(text, {"paragraph_lines"}, set())
    assert "complicates every simple opposition" in cleaned
    assert "\n" not in cleaned.strip()  # one joined paragraph
    assert report["changed"] is True


@pytest.mark.characterization
def test_line_hyphenation_characterization_true_and_coincidental():
    """Characterization (not endorsement): the rule cannot tell true hyphenation
    from a coincidental layout hyphen. Both lose the hyphen and join without a
    space. Pinned so a future rule change is deliberate; see module docstring.
    """
    true_hyphenation = "the phi-\nlosophical tradition"
    cleaned, _ = cb._clean_text_value(true_hyphenation, {"line_hyphenation"}, set())
    assert cleaned == "the philosophical tradition"

    coincidental = "state-\nof the art"
    cleaned, _ = cb._clean_text_value(coincidental, {"line_hyphenation"}, set())
    assert cleaned == "stateof the art"  # Known boundary: two words, one token.


@pytest.mark.unit
def test_whitespace_rules_never_drop_or_invent_words():
    """Whitespace normalization is the most conservative rule: words only."""
    text = "  hello \t  world  \n\n\n  spaced   out  \n"
    cleaned, report = cb._clean_text_value(text, {"whitespace", "empty_lines"}, set())
    assert _words(cleaned) == _words(text)
    assert report["changed"] is True
