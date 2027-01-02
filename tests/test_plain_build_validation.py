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

"""Plain-build validation contract: a missing SourceUnit store is not an empty one.

Segmentation mints ``source_unit_ids`` on every record, but a plain build has no
explicit SourceUnit store. ``source_units_for_validation`` must report that missing
store as ``None`` (validate by the legacy ``source_block_ids`` topology) rather than
as an empty list, which the record-content clause would otherwise read as "this build
is unit-aware" and validate the records against an empty unit topology — reporting
every unit reference as missing and failing an otherwise valid build. A store that is
present (even if empty) is a different state: it goes through normalization, which
synthesizes compatibility units from the blocks, so those builds stay valid too.
Regression for the follow-up #2 investigation.
"""

from __future__ import annotations

from pathlib import Path


def _plain_build(tmp_path: Path):
    """A plain text build whose records carry source_unit_ids but has no unit store.

    Mirrors the production segmentation path: ``_construct_records`` mints
    ``source_unit_ids`` (unit id = block id) on every record, and no
    ``source_units.jsonl`` store is ever created.
    """
    from app.corpus import corpus_builder as cb
    from app.corpus.corpus_segmentation import (
        _construct_records,
        page_record_boundaries,
    )

    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    paragraphs = ["alpha " * 80, "beta " * 80, "gamma " * 80, "delta " * 80]
    asset = repo.save_asset("\n\n".join(p.strip() for p in paragraphs).encode(), filename="notes.txt")
    aid = str(asset["asset_id"])
    build = repo.create_build({"asset_id": aid, "source_sha256": asset["sha256"], "source_filename": "notes.txt"})
    bid = str(build["build_id"])
    blocks = [b for b in repo.load_blocks(aid) if not b.get("excluded_reason")]
    records = _construct_records(asset, blocks, page_record_boundaries(blocks))
    repo.save_records(bid, records)
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    return repo, manager, aid, bid, records


def _validate(repo, manager, aid: str, bid: str):
    profile = manager._profile_of_build(repo.get_build(bid))
    blocks = [b for b in repo.load_blocks(aid) if not b.get("excluded_reason")]
    return manager.validate_records(
        blocks,
        repo.load_records(bid),
        {
            **profile,
            "_validation_source_units": repo.source_units_for_validation(bid),
            "_check_corpus_conservation": True,
        },
    )


def test_missing_unit_store_reads_as_none_not_empty(tmp_path: Path):
    """A build with no SourceUnit store reports None, never an empty list."""
    repo, _manager, _aid, bid, _records = _plain_build(tmp_path)
    assert repo.source_units_for_validation(bid) is None


def test_plain_build_validates_on_the_legacy_block_path(tmp_path: Path):
    """Records claim unit ids, but with no store they validate by block ids.

    What: a plain build whose records carry ``source_unit_ids`` from segmentation and
    which has no SourceUnit store. Why: the missing store used to read as ``[]`` and
    the record-content clause switched validation to an empty unit topology, so every
    unit reference was reported "missing or inactive source unit" and a valid build
    failed. With the fix the build validates on the legacy source_block_ids path.
    """
    repo, manager, aid, bid, records = _plain_build(tmp_path)
    assert any(record.get("source_unit_ids") for record in records)  # records claim units
    validation = _validate(repo, manager, aid, bid)
    assert validation["valid"] is True
    assert validation["source_valid"] is True
    assert validation["source_reference_errors"] == []


def test_empty_present_store_synthesizes_units_and_stays_valid(tmp_path: Path):
    """An explicitly created but empty store is normalized, not treated as legacy.

    ``normalize_source_units`` synthesizes a compatibility unit per block ("a block is
    the compatibility unit until a structural edit replaces it"), so an empty store
    resolves to one unit per block and the records' unit ids (minted as block ids)
    still resolve. This is the complement to the None fix: a plain build stays valid
    whether the store is missing (legacy block path) or present-but-empty
    (synthesized units) — the false "missing source unit" failure is gone from both.
    """
    repo, manager, aid, bid, records = _plain_build(tmp_path)
    assert any(record.get("source_unit_ids") for record in records)
    repo.save_source_units(bid, [])
    units = repo.source_units_for_validation(bid)
    assert units and all(unit.get("active") for unit in units)  # synthesized, not []
    validation = _validate(repo, manager, aid, bid)
    assert validation["valid"] is True
    assert validation["source_reference_errors"] == []