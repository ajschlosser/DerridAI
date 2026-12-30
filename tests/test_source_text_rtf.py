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

The decoder also honours the specification's scoping and delimiter rules:
``\\ucN`` is scoped like a character property and restored when its group
closes, the keyword-terminating space is consumed with the control word and
never counted, an open fallback run ends at a group delimiter, and each
surrogate half's alternative character follows it.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app.source import source_text as st  # noqa: E402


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
    # A fallback starting with a non-hex letter (the specification's own
    # example) terminates the argument naturally: \u915 is decimal 915, 'G'
    # is the skipped alternative character, and "Value" survives intact.
    assert _rtf(r"Lab\u915GValue") == "LabΓValue"


@pytest.mark.unit
def test_hex_unicode_runs_are_capped_at_four_digits():
    # A hex argument denotes at most one UTF-16 code unit, so a run longer
    # than four digits is not swallowed whole: the first four digits form
    # the code unit and the remainder returns to the stream as text. This
    # keeps the escape from stealing the leading digits of a following
    # word that happens to be entirely hex letters.
    assert _rtf(r"\u00e8crire") == "ècrire"
    assert _rtf(r"x\u1234abcdy") == f"x{chr(0x1234)}abcdy"
    assert _rtf(r"\u1234a") == f"{chr(0x1234)}a"
    # A negative argument is capped the same way: four digits after the
    # sign, remainder returned as text, signed UTF-16 reading unchanged.
    assert _rtf(r"x\u-abcd1234y") == f"x{chr(0x10000 - 0xABCD)}1234y"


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
def test_fallback_after_each_surrogate_half_is_skipped():
    # A producer may write the alternative character after each half of a
    # surrogate pair. The high half's fallback follows it (it must not
    # survive as literal text), and the pair's fallback follows the pair -
    # without either fallback eating the real text that comes next.
    assert _rtf(r"\u-10179?\u-8704? emoji") == "\U0001F600 emoji"
    # The escaped-byte form of the same fallback behaves identically.
    assert _rtf(r"\u-10179\'3f\u-8704\'3f emoji") == "\U0001F600 emoji"
    # A dangling high half still arms its fallback run before the replacement
    # character is emitted for the unpaired half.
    assert _rtf(r"\u-10179?x") == "\ufffdx"


@pytest.mark.unit
def test_uc_skip_count_is_scoped_to_its_group():
    # Spec: \ucN values are scoped like character properties; on exiting the
    # group the previous value is restored. A group-local \uc0 must not leak
    # past its closing brace and suppress the outer default of one.
    assert _rtf(r"{\uc0\u233}\u232? fin") == "éè fin"
    assert _rtf(r"{\uc2\u233??}\u232? fin") == "éè fin"
    # Nested scopes restore the enclosing scope's value, not the default.
    assert _rtf(r"{\uc0{\uc2\u233??}\u232? fin}") == "éè? fin"


@pytest.mark.unit
def test_keyword_terminating_space_is_not_counted_as_fallback():
    # Spec: a keyword-terminating space before the ANSI fallback characters
    # is consumed with the control word and is not counted in the characters
    # to skip. The fallback character after it is still skipped.
    assert _rtf(r"\u233 ? fin") == "é fin"
    # Only one space is the delimiter; a second space is a real character
    # (and with \uc1 the first fallback character is that space).
    assert _rtf(r"\u233  ? fin") == "é? fin"
    # A hex-letter escape is a non-standard producer: the spec's delimiter
    # convention cannot be assumed, so its following space is real text.
    assert _rtf(r"Caf\u00e9 society") == "Café society"


@pytest.mark.unit
def test_fallback_run_ends_at_a_group_delimiter():
    # Spec: if a scope delimiter is encountered while scanning skippable
    # data, the skippable data ends before the delimiter - the budget never
    # eats the brace, and whatever budget remains is void.
    assert _rtf(r"\uc2\u233{ab}") == "éab"
    assert _rtf(r"\u233?{ab}") == "éab"
    assert _rtf(r"\u233{ab}cd") == "éabcd"


def _cp1252_forms(phrase: str) -> list[str]:
    """One phrase encoded through the three supported RTF text mechanisms.

    Decimal ``\\u`` escapes with a ``?`` fallback, hex-letter ``\\u``
    escapes, and cp1252 ``\\'hh`` bytes where cp1252 has the character.
    A hex form is only unambiguous when it contains a hex letter: an
    all-digit argument (U+0153's ``0153``, U+2018's ``2018``) is
    indistinguishable from the decimal escape, and the spec makes ``\\u``
    decimal, so those characters use the decimal form in every mechanism.
    """
    decimal: list[str] = []
    hexed: list[str] = []
    ansi: list[str] = []
    for char in phrase:
        code = ord(char)
        if code < 128:
            for form in (decimal, hexed, ansi):
                form.append(char)
            continue
        decimal_form = f"\\u{code}?"
        decimal.append(decimal_form)
        hex_digits = f"{code:04x}"
        hexed.append(f"\\u{hex_digits}" if any(c in "abcdef" for c in hex_digits) else decimal_form)
        try:
            ansi.append("\\'" + char.encode("cp1252").hex())
        except UnicodeEncodeError:
            ansi.append(decimal_form)
    return decimal, hexed, ansi


@pytest.mark.unit
def test_multilingual_equivalence_across_escape_mechanisms():
    # French ligatures and accents, German diacritics, and cp1252
    # typographic punctuation, encoded three ways: extraction must agree
    # character for character, with no fallback characters surviving.
    phrases = (
        "différance, écriture, œuvre",
        "Größe, Müller, Straße",
        "‘guillemets’ — 1900… €",
    )
    for phrase in phrases:
        forms = _cp1252_forms(phrase)
        results = [_rtf("".join(form)) for form in forms]
        assert results[0] == phrase, (phrase, results[0])
        assert results[1] == phrase, (phrase, results[1])
        assert results[2] == phrase, (phrase, results[2])


@pytest.mark.unit
def test_non_latin_scripts_and_combining_marks_are_conserved():
    # Greek, Cyrillic, and Arabic through decimal escapes; a combining
    # diacritic must stay a combining sequence (no silent normalization);
    # a supplementary-plane character arrives as a signed surrogate pair.
    assert _rtf(r"\u955\u972\u947\u959\u962") == "λόγος"
    assert _rtf(r"\u1046\u1076") == "Жд"  # Cyrillic
    assert _rtf(r"\u1593\u1602") == "عق"  # Arabic
    assert _rtf("e\\u769") == "e\u0301"  # e + combining acute, not NFC
    assert _rtf(r"\u-10176\u-9216?x") == "\U00020000x"  # CJK ext. B pair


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