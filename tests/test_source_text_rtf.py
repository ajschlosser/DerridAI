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

"""RTF text-escape fidelity: ``\\uNNNN`` and cp1252 ``\\'hh`` decoding.

Why: ``rtf_to_text`` dropped ``\\uNNNN`` escapes silently (the control-word
stripper matched them) and read ``\\'hh`` bytes as latin-1 ``chr()``, so the
0x80-0x9F range arrived as C1 control characters. Accented French - the
failure FUTURE.md item 3 documents - and Word's cp1252 punctuation (€, ', ",
…) were lost or mangled, including in the ``author``/``title`` metadata.

The decoder now follows the RTF specification: ``\\uNNNN`` is decimal
(a negative value is a signed UTF-16 code unit, how Word writes surrogate
halves), followed by ``\\ucN`` alternative characters (default 1) that carry
no meaning; ``\\'hh`` maps through cp1252, and the five bytes cp1252 leaves
undefined keep their latin-1 meaning. A hex-letter argument is tolerated as
a non-standard producer variant and never consumes a fallback character;
the inherent ambiguity - a decimal escape whose alternative character is a
hex letter - is pinned in ``test_documented_hex_letter_ambiguity``.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app import source_text as st  # noqa: E402


def _rtf(body: str) -> str:
    """Run one RTF document body through the full extraction pipeline."""
    text, _ = st.rtf_to_text(("{\\rtf1 " + body + "}").encode("latin-1"))
    return text


@pytest.mark.unit
def test_decimal_unicode_escape_with_literal_fallback():
    assert _rtf(r"caf\u233? et") == "café et"


@pytest.mark.unit
def test_decimal_unicode_escape_with_hex_fallback():
    assert _rtf(r"caf\u233\'3f") == "café"


@pytest.mark.unit
def test_uc_skip_count_controls_how_many_fallbacks_are_dropped():
    assert _rtf(r"mot \u233?? fin") == "mot é? fin"  # default \uc1: one
    assert _rtf(r"mot \uc2\u233?? fin") == "mot é fin"  # \uc2: two


@pytest.mark.unit
def test_hex_letter_variant_never_consumes_following_text():
    # A producer that left the spec cannot be assumed to follow the fallback
    # convention either, so hex-letter arguments read nothing extra.
    assert _rtf(r"\u00e9t\u00e9") == "été"
    assert _rtf(r"caf\u00e9") == "café"


@pytest.mark.unit
def test_documented_hex_letter_ambiguity():
    # "233a" is not decimal, so it reads as hex 0x233a. A decimal escape
    # whose alternative character happens to be a hex letter is
    # indistinguishable from a hex variant; Word-family fallbacks are '?'
    # or \'hh, never bare hex letters, so conformant documents decode
    # exactly.
    assert _rtf(r"x\u233ay") == f"x{chr(0x233a)}y"


@pytest.mark.unit
def test_cp1252_hex_bytes_replace_the_latin1_control_reading():
    assert _rtf(r"l\'92\'9cuvre") == "l\u2019\u0153uvre"  # ' and œ
    assert _rtf(r"\'80 et \'85") == "€ et …"  # euro sign, ellipsis
    assert _rtf(r"\'93guillemets\'94") == "\u201cguillemets\u201d"  # curly quotes
    assert _rtf(r"caf\'e9") == "café"  # 0xE9: latin-1 and cp1252 agree


@pytest.mark.unit
@pytest.mark.parametrize("code", [0x81, 0x8D, 0x8F, 0x90, 0x9D])
def test_cp1252_undefined_bytes_keep_their_latin1_meaning(code: int):
    assert _rtf(f"x\\'{code:02x} y") == f"x{chr(code)} y"


@pytest.mark.unit
def test_signed_surrogate_pairs_combine():
    assert _rtf(r"\u-10179\u-8704? emoji") == "\U0001F600 emoji"


@pytest.mark.unit
def test_control_words_never_consume_the_fallback_budget():
    # \tab passes through untouched (the caller's replacement turns it into
    # a tab); the alternative character is taken from the literal text
    # that follows it, not from the control word.
    assert _rtf(r"\u233\tab? x") == "é\t x"


@pytest.mark.unit
def test_unpaired_surrogates_and_out_of_range_values_become_replacement_chars():
    assert _rtf(r"dangling \ud800 tail") == "dangling \ufffd tail"
    assert _rtf(r"\udc00 x") == "\ufffd x"  # low surrogate with no high half
    assert _rtf(r"\u9999999? x") == "\ufffd x"  # not a code point at all


@pytest.mark.unit
def test_fallback_budget_at_a_page_break_never_eats_the_next_pages_text():
    # _rtf_page_breaks runs first and inserts \f between chunks; a malformed
    # escape with no fallback before \page must keep both the marker and
    # the next page's first character.
    assert _rtf(r"caf\u233\page page two") == "café\fpage two"
    assert _rtf(r"caf\u233?\page page two") == "café\fpage two"


@pytest.mark.unit
def test_paragraph_line_tab_replacements_still_apply():
    # The escape decoder passes control words through; the pipeline's
    # replacements and stripper must see them exactly as before - including
    # the terminator space the simple replaces leave behind.
    assert _rtf(r"a\par b\line c\tab d") == "a\n b\n c\t d"


@pytest.mark.unit
def test_metadata_fields_decode_the_same_escapes():
    _, embedded = st.rtf_to_text(rb"{\rtf1 {\author L\'92\u339?uvre} body}")
    assert embedded["author"] == "L\u2019\u0153uvre"
    _, embedded = st.rtf_to_text(rb"{\rtf1 {\title Caf\u00e9 \u233? society} body}")
    assert embedded["title"] == "Café é society"


@pytest.mark.unit
def test_rtf_plain_decodes_and_collapses():
    assert st._rtf_plain(r"  l\'92\u339?uvre  ") == "l\u2019\u0153uvre"


@pytest.mark.unit
def test_accented_french_survives_mixed_escape_styles():
    # The FUTURE.md item 3 failure, end to end: a decimal \u escape, a
    # cp1252 byte pair, and hex-letter variants in one document. (\u8230 is
    # the ellipsis in spec decimal; its hex digits 2026 are all decimal.)
    body = r"caf\u233? et l\'92\u339?uvre : \u201c\u20ac\u8230\u201d"
    assert _rtf(body) == "café et l\u2019\u0153uvre : \u201c\u20ac\u2026\u201d"