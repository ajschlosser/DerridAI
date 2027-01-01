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

"""Publication and export acceptance for the record-store delta writes (plan W4).

Why: the delta routes commit only changed rows and leave the on-disk JSONL
projection stale-but-flagged until an explicit refresh completes it. Plan W4's
acceptance requires the consumers to be verified against that world: publication
and export output must not change because of the delta routing, two publications
of identical state must be byte-identical, and the legacy JSONL bootstrap must
keep working when the first write is a delta write.
How: `_install_publishable` creates a two-record ready build; the tests then
publish, export, and delta-write around it, comparing archive and member bytes
and the projection's dirty flag.
"""

from __future__ import annotations

import hashlib
import json
import sys
import types
import zipfile
from pathlib import Path

import pytest

try:
    import chromadb  # noqa: F401
except ModuleNotFoundError:
    sys.modules["chromadb"] = types.SimpleNamespace()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

from app.corpus import corpus_builder as cb

pytestmark = pytest.mark.usefixtures("isolated_metadata_projection")

_MARKER_FIELD = "nlp_candidates"  # stripped from publication rows; never blocks readiness
_MARKER = {"marker": "delta-write"}


def _install_publishable(repo: cb.PdfCorpusRepository):
    """Create an asset, a ready build, and two accepted complete records."""
    asset = {
        "asset_id": "pdf-test", "sha256": "source-sha", "filename": "test.pdf",
        "page_count": 1, "block_count": 2, "ocr_pages": 0, "warnings": [],
        "metadata": {}, "pages": [],
    }
    cb._json_write(repo.asset_meta_path("pdf-test"), asset)
    repo.asset_blocks_path("pdf-test").write_text(
        "".join(
            json.dumps({
                "block_id": block_id, "page": 1, "bbox": [0, 0, 1, 1], "type": "paragraph",
                "text": text, "extraction_method": "native", "confidence": 1.0,
            }) + "\n"
            for block_id, text in (("b1", "Record text"), ("b2", "Second record text"))
        ),
        encoding="utf-8",
    )
    build = repo.create_build({
        "asset_id": "pdf-test", "source_sha256": "source-sha", "source_filename": "test.pdf",
        "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION,
        "profile_version": 8, "app_version": "0.60.0",
        "document_prompt_version": cb.DOCUMENT_PROMPT_VERSION,
        "segmentation_prompt_version": cb.SEGMENTATION_PROMPT_VERSION,
        "metadata_prompt_version": cb.METADATA_PROMPT_VERSION,
        "provider": "ollama", "model": "profile-model",
        "request": {"provider_profile_id": "primary", "record_sizing": {"preferred_record_chars": 1750}},
        "manifest": {"title": "Test Book", "document_author": "Test Author"},
        "validation": {"valid": True},
    })
    bid = build["build_id"]
    review_fields = {
        "region_type": {"status": "human_confirmed"},
        "primary_text": {"status": "human_confirmed"},
        "discourse_role": {"status": "human_confirmed"},
    }
    repo.save_records(bid, [
        {
            "record_id": record_id, "record_revision": 1, "text": text, "text_length": len(text),
            "source_asset_id": "pdf-test", "source_block_ids": [block_id],
            "source_spans": [{"block_id": block_id, "page": 1}],
            "accepted": True, "review_disposition": "accepted", "needs_review": False,
            "region_type": "main_text", "primary_text": True, "discourse_role": "assertion",
            "metadata_complete": True, "metadata_incomplete_fields": [],
            "metadata_field_status": dict(review_fields),
        }
        for record_id, block_id, text in (
            ("r1", "b1", "Record text"), ("r2", "b2", "Second record text"),
        )
    ])
    build = repo.get_build(bid)
    build.update({
        "record_count": 2, "accepted_count": 2, "rejected_count": 0, "needs_review_count": 0,
        "validation": {"valid": True}, "status": "ready", "stage": "ready", "progress": 0.98,
    })
    repo.save_build(build)
    return bid


def _delta_mark(bid: str, repo: cb.PdfCorpusRepository) -> None:
    """One delta write that persists a marker on r1 (a row-level, never-full-store write)."""
    def mark(rows: list[dict]) -> None:
        rows[0][_MARKER_FIELD] = _MARKER

    repo.reconcile_records(bid, mark)


def test_two_publications_of_identical_state_are_byte_identical(tmp_path):
    """Publishing the same reviewed state twice produces identical archive bytes (plan W4).

    The publication pipeline is an immutable snapshot: nothing in it may depend on
    publication identity or timing, and the delta routing must not change that.
    Both archives carry their own SHA-512 sidecar.
    """
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    try:
        bid = _install_publishable(repo)
        first = manager.publish(bid)
        second = manager.publish(bid)
        first_path = repo.publication_path(first["publication_id"])
        second_path = repo.publication_path(second["publication_id"])
        first_bytes = first_path.read_bytes()
        second_bytes = second_path.read_bytes()
        assert first_bytes == second_bytes
        assert first["archive_sha512"] == second["archive_sha512"] == hashlib.sha512(first_bytes).hexdigest()
        assert first["sha512"] == hashlib.sha512(first_bytes).hexdigest()
    finally:
        manager._executor.shutdown(wait=True)


def test_a_delta_round_trip_leaves_publication_and_export_output_unchanged(tmp_path):
    """A delta detour that ends at the same state changes no consumer output (plan W4).

    The build's records are stored through the full-store writer, exported and
    published, and then the build takes a detour through two delta writes (add
    a marker, remove it). The detour must commit rows without ever touching the
    JSONL file, and it must end row-identical to where it started — so the
    export's records member and the publication archive taken after the detour
    must be byte-identical to those taken before. This is the routing-invariance
    regression plan W4 requires: consumers read committed rows, and identical
    rows mean identical output regardless of the write path that produced them.
    (The comparison stays within one build: migration assigns fresh assertion
    identities per build, so two builds never hold identical rows.)
    """
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    try:
        bid = _install_publishable(repo)
        rows_before = repo.load_records(bid)
        export_before = manager.create_unfinished_export(bid)
        publication_before = manager.publish(bid)
        archive_before = repo.publication_path(publication_before["publication_id"]).read_bytes()

        def mark(rows: list[dict]) -> None:
            rows[0][_MARKER_FIELD] = _MARKER

        def unmark(rows: list[dict]) -> None:
            rows[0].pop(_MARKER_FIELD, None)

        jsonl = repo.build_records_path(bid)
        jsonl_before_detour = jsonl.read_bytes()
        repo.reconcile_records(bid, mark)
        stored = {row["record_id"]: row for row in repo.load_records(bid)}
        assert stored["r1"][_MARKER_FIELD] == _MARKER
        assert jsonl.read_bytes() == jsonl_before_detour  # the delta write never rewrites the JSONL
        repo.reconcile_records(bid, unmark)
        assert jsonl.read_bytes() == jsonl_before_detour
        assert repo.load_records(bid) == rows_before  # the detour ended where it started

        export_after = manager.create_unfinished_export(bid)
        with zipfile.ZipFile(export_before["path"]) as first, zipfile.ZipFile(export_after["path"]) as second:
            assert first.read("records.jsonl") == second.read("records.jsonl")

        publication_after = manager.publish(bid)
        archive_after = repo.publication_path(publication_after["publication_id"]).read_bytes()
        assert archive_after == archive_before
    finally:
        manager._executor.shutdown(wait=True)


def test_export_and_publication_track_rows_not_a_stale_jsonl_projection(tmp_path):
    """A delta write's stale-but-flagged JSONL never reaches a consumer (plan W4).

    After a delta write the on-disk projection lags the committed rows and the
    dirty flag says so. The export re-serializes the committed rows, so its
    records member carries the delta-committed marker even though the file does
    not; publication refreshes the dirty projection first, and the refreshed
    file carries the marker with the flag cleared.
    """
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    try:
        bid = _install_publishable(repo)
        _delta_mark(bid, repo)
        jsonl = repo.build_records_path(bid)
        stale_bytes = jsonl.read_bytes()
        assert b"delta-write" not in stale_bytes
        assert repo.records_projection_dirty(bid) is True

        export = manager.create_unfinished_export(bid)
        with zipfile.ZipFile(export["path"]) as archive:
            member = archive.read("records.jsonl")
        assert b"delta-write" in member  # the rows win over the stale file
        assert member != stale_bytes

        publication = manager.publish(bid)
        assert repo.records_projection_dirty(bid) is False
        assert b"delta-write" in jsonl.read_bytes()  # the refresh completed the projection
        archive_path = repo.publication_path(publication["publication_id"])
        assert publication["sha512"] == hashlib.sha512(archive_path.read_bytes()).hexdigest()
    finally:
        manager._executor.shutdown(wait=True)


def test_publication_and_export_work_when_the_jsonl_projection_is_absent(tmp_path):
    """An absent projection is rebuilt from the committed rows, never read (plan W4).

    Deleting the JSONL file simulates a build whose projection was never written
    (or was lost). The export reads the rows directly; publication's dirty
    refresh recreates the file from the rows. Neither consumer may fail or
    publish stale content.
    """
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    try:
        bid = _install_publishable(repo)
        _delta_mark(bid, repo)
        repo.build_records_path(bid).unlink()

        export = manager.create_unfinished_export(bid)
        with zipfile.ZipFile(export["path"]) as archive:
            assert b"delta-write" in archive.read("records.jsonl")

        publication = manager.publish(bid)
        jsonl = repo.build_records_path(bid)
        assert jsonl.exists()  # the refresh recreated it from the rows
        assert b"delta-write" in jsonl.read_bytes()
        assert repo.records_projection_dirty(bid) is False
        archive_path = repo.publication_path(publication["publication_id"])
        assert publication["sha512"] == hashlib.sha512(archive_path.read_bytes()).hexdigest()
    finally:
        manager._executor.shutdown(wait=True)


def test_a_delta_write_bootstraps_a_legacy_jsonl_only_build(tmp_path):
    """The first write of a legacy JSONL-only build may be a delta write (plan W4).

    Legacy builds carry their records as JSONL with no record store. The delta
    path must bootstrap the store from the JSONL exactly like every other
    access, then commit its change: the marked record and its untouched sibling
    both come back from the store afterwards.
    """
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    bid = _install_publishable(repo)
    repo.build_records_db_path(bid).unlink()
    assert not repo.build_records_db_path(bid).exists()

    _delta_mark(bid, repo)

    stored = {row["record_id"]: row for row in repo.load_records(bid)}
    assert stored["r1"][_MARKER_FIELD] == _MARKER
    assert _MARKER_FIELD not in stored["r2"]
    assert stored["r2"]["text"] == "Second record text"
