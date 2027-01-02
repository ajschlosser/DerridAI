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

"""Publications and ledgers are current-format-only (cELF remediation D19 + R18).

Owner ruling D19: "Always only the most current spec/format." The compressed
``.jsonl.zst`` archive is the only publication/ledger format. The legacy
plaintext ``.jsonl`` compatibility reader is removed: a legacy-only publication
is preserved on disk but clearly rejected (never silently served or deleted),
and an unknown ledger extension is rejected before any decompression attempt
rather than failing with an opaque zstd error.

T18 adds the byte-level guarantees: every rejection above leaves the stored
bytes intact, and a file carrying the current extension but not a valid
Zstandard stream is refused clearly too — unconverted bytes are never treated
as a converted ledger.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

import app.derridai_ledger as ledger
import pytest
from app.corpus import corpus_builder as cb


def _repo(tmp_path: Path) -> cb.PdfCorpusRepository:
    return cb.PdfCorpusRepository(tmp_path / "repo")


# --- publication_path: the compressed archive is the only format ------------


def test_publication_path_returns_the_compressed_archive(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo.root / "publications" / "pub-1.jsonl.zst").write_bytes(b"zst")
    assert repo.publication_path("pub-1").name == "pub-1.jsonl.zst"


def test_publication_path_rejects_legacy_only_and_preserves_the_file(
    tmp_path: Path,
) -> None:
    """A legacy plaintext-only publication is refused clearly, never deleted."""
    repo = _repo(tmp_path)
    legacy = repo.root / "publications" / "pub-legacy.jsonl"
    original = '{"record_id": "r1"}\n'
    legacy.write_text(original, encoding="utf-8")
    with pytest.raises(ValueError, match="legacy"):
        repo.publication_path("pub-legacy")
    # The owner ruling preserves files regardless: the snapshot stays on disk,
    # byte-for-byte (T18).
    assert legacy.read_text(encoding="utf-8") == original


def test_publication_path_prefers_compressed_when_both_exist(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo.root / "publications" / "pub-2.jsonl.zst").write_bytes(b"zst")
    (repo.root / "publications" / "pub-2.jsonl").write_text("{}\n", encoding="utf-8")
    assert repo.publication_path("pub-2").name == "pub-2.jsonl.zst"


def test_publication_path_returns_compressed_when_nothing_exists(
    tmp_path: Path,
) -> None:
    """A missing publication resolves to the compressed path (caller 404s)."""
    repo = _repo(tmp_path)
    assert repo.publication_path("missing").name == "missing.jsonl.zst"


# --- iter_jsonl_zst: unknown/legacy extensions are rejected clearly ---------


def test_iter_jsonl_zst_rejects_the_plaintext_extension(tmp_path: Path) -> None:
    plain = tmp_path / "ledger.jsonl"
    original = "{}\n"
    plain.write_text(original, encoding="utf-8")
    with pytest.raises(ValueError, match="jsonl.zst"):
        list(ledger.iter_jsonl_zst(plain))
    assert plain.read_text(encoding="utf-8") == original


def test_iter_jsonl_zst_rejects_an_unknown_extension(tmp_path: Path) -> None:
    weird = tmp_path / "ledger.txt"
    original = b"not a zstd stream"
    weird.write_bytes(original)
    with pytest.raises(ValueError, match="jsonl.zst"):
        list(ledger.iter_jsonl_zst(weird))
    assert weird.read_bytes() == original


def test_iter_jsonl_zst_rejects_invalid_archive_content(tmp_path: Path) -> None:
    """T18: the current extension is not enough; the bytes must be a Zstandard stream.

    Unconverted bytes are never treated as a converted ledger: a file named
    ``.jsonl.zst`` that does not decompress is refused clearly, and its bytes
    stay untouched.
    """
    bogus = tmp_path / "ledger.jsonl.zst"
    original = b"this is definitely not a zstd stream" * 10
    bogus.write_bytes(original)
    with pytest.raises(ledger.LedgerValidationError, match="not a valid Zstandard archive"):
        list(ledger.iter_jsonl_zst(bogus))
    assert bogus.read_bytes() == original


def test_legacy_plaintext_reader_is_removed() -> None:
    """D19 removed the dead compatibility reader; it must not come back."""
    assert not hasattr(ledger, "iter_ledger_records")