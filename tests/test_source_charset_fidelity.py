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

"""Declared-charset fidelity for URL/HTML text ingestion, and its asset-identity cost.

Why: FUTURE.md item 3 - the html branch forced utf-8 with errors="replace" no
matter what charset the response declared, and plain-text decoding guessed
without ever consulting the declaration, so pages and imports that declared
iso-8859-1 or Shift-JIS arrived as replacement-character garbage.

Policy (declared_text_charset): a usable declaration (a known codec outside
the utf-8 family) is trusted with errors="replace" - browser semantics. The
legacy paths already target utf-8 optimally, so utf-8-family and unknown
declarations stay with them, which preserves historical asset identities
(Wikisource captures declare charset=utf-8 and must not duplicate on
re-import). A usable declaration also adds a canonical charset segment to the
non-pdf asset identity: the decoded text differs, so the asset differs.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app.corpus import corpus_builder as cb  # noqa: E402
from app.source import source_media as sm  # noqa: E402


def _block_text(result: dict) -> str:
    return "\n".join(str(block.get("text") or "") for block in result["blocks"])


@pytest.mark.unit
@pytest.mark.parametrize(
    "content_type, expected",
    [
        ("", ""),
        ("text/html", ""),
        ("text/html; charset=utf-8", ""),  # utf-8 family: legacy paths own it
        ("text/html; charset=UTF-8", ""),  # case variants canonicalize
        ("text/html; charset=utf-8-sig", ""),
        ("text/html; charset=iso-8859-1", "iso8859-1"),  # canonical name
        ("text/html; charset=WINDOWS-1252", "cp1252"),  # aliases merge
        ("text/html; charset=x-fake-codec", ""),  # unknown codec: legacy
    ],
)
def test_declared_text_charset(content_type: str, expected: str):
    assert sm.declared_text_charset(content_type) == expected


@pytest.mark.unit
def test_html_honors_the_declared_charset():
    # The FUTURE.md failure case: bytes that are invalid utf-8 but valid
    # iso-8859-1. The legacy path forces utf-8 replacement characters; the
    # declaration wins.
    data = "<html><body><p>caf\xe9</p></body></html>".encode("iso-8859-1")
    legacy = _block_text(sm.extract_non_pdf(data, filename="page.html", kind="html"))
    declared = _block_text(
        sm.extract_non_pdf(data, filename="page.html", kind="html", charset="iso-8859-1")
    )
    assert "café" in declared
    assert "café" not in legacy
    assert "\ufffd" in legacy


@pytest.mark.unit
def test_text_branch_honors_the_declared_charset_over_the_guessing_chain():
    # Shift-JIS bytes the legacy chain would mangle through cp1252/latin-1.
    data = "ひらがな".encode("shift_jis")
    declared = _block_text(
        sm.extract_non_pdf(data, filename="page.txt", kind="text", charset="shift_jis")
    )
    legacy = _block_text(sm.extract_non_pdf(data, filename="page.txt", kind="text"))
    assert "ひらがな" in declared
    assert "ひらがな" not in legacy


@pytest.mark.unit
def test_unknown_and_utf8_family_declarations_keep_the_legacy_paths():
    data = "<html><body><p>caf\xe9</p></body></html>".encode()
    for declaration in ("x-fake-codec", "utf-8", "UTF-8", "utf-8-sig"):
        result = _block_text(
            sm.extract_non_pdf(data, filename="page.html", kind="html", charset=declaration)
        )
        assert "café" in result


@pytest.mark.unit
def test_declared_charset_versions_the_asset_identity(tmp_path: Path):
    repo = cb.PdfCorpusRepository(tmp_path)
    data = "<html><body><p>caf\xe9</p></body></html>".encode("iso-8859-1")
    plain = repo.save_asset(data, filename="page.html")
    latin = repo.save_asset(
        data, filename="page.html", content_type="text/html; charset=iso-8859-1"
    )
    alias = repo.save_asset(
        data, filename="page.html", content_type="text/html; charset=ISO-8859-1"
    )
    utf8 = repo.save_asset(
        data, filename="page.html", content_type="text/html; charset=utf-8"
    )
    # A usable declaration changes the decoded text, so it changes the asset.
    assert latin["asset_id"] != plain["asset_id"]
    # Alias spellings of one codec cannot split identities.
    assert alias["asset_id"] == latin["asset_id"]
    # The utf-8 family keeps the historical identity (Wikisource captures
    # declare charset=utf-8 and must not duplicate on re-import).
    assert utf8["asset_id"] == plain["asset_id"]