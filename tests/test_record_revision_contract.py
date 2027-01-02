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

"""The declared-revision contract (owner ruling D26): fail visibly, never fabricate.

Records are born at revision 1 and every committed content change advances
the field, so a record that reaches a revision-sensitive operation without
declaring a revision is a data defect. These tests pin the contract itself
and one boundary per class: the increment path (human-touch marking), the
review projection (display), and a wired write boundary (bulk review on a
real repository).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

from app.config import APP_VERSION
from app.record_revision import (
    UndeclaredRecordRevisionError,
    declared_record_revision,
    declared_record_revision_or_none,
)


def test_declared_revision_passes_through_valid_values() -> None:
    assert declared_record_revision({"record_id": "r1", "record_revision": 1}, operation="the test") == 1
    assert declared_record_revision({"record_id": "r1", "record_revision": 42}, operation="the test") == 42


@pytest.mark.parametrize(
    "malformed",
    [
        {},  # the key is absent entirely
        {"record_revision": None},
        {"record_revision": True},  # a bool is an int in Python; it is not a revision
        {"record_revision": 0},
        {"record_revision": -1},
        {"record_revision": "3"},  # coercion is fabrication by other means
        {"record_revision": 2.5},
    ],
    ids=["missing", "none", "bool", "zero", "negative", "string", "float"],
)
def test_undeclared_or_invalid_revision_fails_visibly(malformed) -> None:
    record = {"record_id": "r1", **malformed}
    with pytest.raises(UndeclaredRecordRevisionError) as exc_info:
        declared_record_revision(record, operation="the bulk review disposition")

    message = str(exc_info.value)
    assert "r1" in message
    assert "the bulk review disposition" in message
    # The two failure kinds say which one happened; neither fabricates a number.
    assert "will not be treated as revision 1" in message or "not a valid revision number" in message


def test_unknown_record_id_is_named_as_unknown() -> None:
    with pytest.raises(UndeclaredRecordRevisionError, match="<unknown>"):
        declared_record_revision({}, operation="the test")


def test_the_error_is_a_visible_value_error() -> None:
    # Existing boundary handling (HTTP mapping, build-operation failures) surfaces
    # it like any other record defect — it is not a new error channel to wire up.
    assert issubclass(UndeclaredRecordRevisionError, ValueError)


# --- The absence-modeling variant (seams whose contracts carry None) ----------


def test_or_none_states_absence_honestly() -> None:
    """A seam that models "no revision" explicitly gets None, not a failure."""
    assert declared_record_revision_or_none({"record_id": "r1"}, operation="the test") is None
    assert declared_record_revision_or_none({"record_id": "r1", "record_revision": None}, operation="the test") is None
    assert declared_record_revision_or_none({"record_id": "r1", "record_revision": 5}, operation="the test") == 5


@pytest.mark.parametrize(
    "invalid",
    [
        {"record_revision": True},
        {"record_revision": 0},
        {"record_revision": -1},
        {"record_revision": "3"},
        {"record_revision": 2.5},
    ],
    ids=["bool", "zero", "negative", "string", "float"],
)
def test_or_none_still_rejects_invalid_declarations(invalid) -> None:
    """Absence is honest; a malformed declaration is still a defect."""
    record = {"record_id": "r1", **invalid}
    with pytest.raises(UndeclaredRecordRevisionError, match="not a valid revision number"):
        declared_record_revision_or_none(record, operation="the assertion supersession")


def test_publication_of_an_unversioned_record_still_builds_assertions() -> None:
    """T02's committed behavior: an unversioned Record publishes without a
    revision — the assertion seam states the absence instead of failing the
    publication or minting revision 1."""
    from app.field_assertions import create_inherited_assertion

    record = {"record_id": "r-unversioned", "text": "Unversioned text."}
    assertion = create_inherited_assertion(record, "discourse_role", "reported_position")
    assert assertion.record_revision is None


def test_human_touch_fails_visibly_on_a_revision_less_record() -> None:
    """The increment class: no silent jump from a missing revision to 2."""
    from app.corpus.corpus_enrichment_helpers import _mark_human_touch

    record = {"record_id": "r1", "text": "some text"}
    with pytest.raises(UndeclaredRecordRevisionError, match="r1"):
        _mark_human_touch(record, ["discourse_role"])


def test_human_touch_still_advances_a_declared_revision() -> None:
    from app.corpus.corpus_enrichment_helpers import _mark_human_touch

    record = {"record_id": "r1", "record_revision": 3}
    _mark_human_touch(record, ["discourse_role"])
    assert record["human_touched_revision"] == 4


def test_review_projection_refuses_a_revision_less_record(monkeypatch) -> None:
    """The display class: the projection states the defect instead of printing 1."""
    from app.routers import corpus_review

    class _Repo:
        def get_record(self, build_id: str, record_id: str) -> dict:
            return {"record_id": record_id, "review_disposition": "pending"}

    monkeypatch.setattr(corpus_review, "pdf_corpus_repository", _Repo())
    with pytest.raises(UndeclaredRecordRevisionError, match="r1"):
        corpus_review.get_pdf_corpus_record_review_status("build-1", "r1")


@pytest.mark.usefixtures("isolated_metadata_projection")
def test_bulk_review_refuses_a_revision_less_record(tmp_path: Path) -> None:
    """A wired write boundary: bulk disposition against a defective record fails
    visibly and leaves the defect untouched rather than minting revision 2."""
    from app.corpus import corpus_builder as cb

    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    asset = {"asset_id": "a", "sha256": "x", "filename": "x.pdf", "page_count": 2, "block_count": 2, "ocr_pages": 0, "warnings": [], "metadata": {}, "pages": []}
    cb._json_write(repo.asset_meta_path("a"), asset)
    with repo.asset_blocks_path("a").open("w", encoding="utf-8") as handle:
        for index in (1, 2):
            handle.write(json.dumps({"block_id": f"b{index}", "page": index, "bbox": [0, 0, 1, 1], "type": "paragraph", "text": f"text {index}", "extraction_method": "native", "confidence": 1.0}) + "\n")
    build = repo.create_build({"asset_id": "a", "source_sha256": "x", "source_filename": "x.pdf", "source_page_count": 2, "source_block_count": 2, "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION, "profile_version": 11, "app_version": APP_VERSION, "provider": "ollama", "model": "test", "request": {"enrichment_mode": "fast"}, "manifest": {"title": "Book", "document_author": "Derrida"}})
    build["status"] = "running"
    build["stage"] = "enriching"
    build["record_count"] = 2
    repo.save_build(build)
    rows = [
        {"record_id": "r1", "record_revision": 1, "text": "text 1", "text_length": 6, "source_asset_id": "a", "source_block_ids": ["b1"], "source_spans": [{"block_id": "b1", "page": 1}], "pdf_pages": [1], "accepted": False, "rejected": False, "review_disposition": "pending", "metadata_field_status": {}, "metadata_stage_status": {"discourse": "queued", "quotation": "queued", "indexing": "queued"}, "metadata_enrichment_state": "queued"},
        {"record_id": "r2", "record_revision": 1, "text": "text 2", "text_length": 6, "source_asset_id": "a", "source_block_ids": ["b2"], "source_spans": [{"block_id": "b2", "page": 2}], "pdf_pages": [2], "accepted": False, "rejected": False, "review_disposition": "pending", "metadata_field_status": {}, "metadata_stage_status": {"discourse": "queued", "quotation": "queued", "indexing": "queued"}, "metadata_enrichment_state": "queued"},
    ]
    repo.save_records(build["build_id"], rows)
    # Corrupt one record the way a malformed hand-edit or a damaged restore would:
    # the revision field is gone.
    rows[0].pop("record_revision")
    repo.save_records(build["build_id"], rows)

    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    with pytest.raises(UndeclaredRecordRevisionError, match="r1"):
        manager.bulk_disposition(build["build_id"], "rejected", record_ids=["r1", "r2"])

    # The defect is still a defect: no revision was minted for it.
    persisted = {str(row["record_id"]): row for row in repo.load_records(build["build_id"])}
    assert "record_revision" not in persisted["r1"]
