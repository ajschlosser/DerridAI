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

"""Bounded review writes commit only the changed records (write-pattern plan W4).

Why: interactive review commands touch a few records of a book-length store, but
each used to rewrite every record through the full-store writer. The delta
routes commit only the rows that changed and leave the on-disk JSONL projection
stale-but-flagged until an explicit refresh completes it.
How: each test makes the full-store writer fail the test if it is called, then
checks the affected record's effects are committed, the untouched records keep
their review identity (disposition and revision), the JSONL bytes are unchanged,
and the dirty flag is set.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

try:
    import chromadb  # noqa: F401
except ModuleNotFoundError:
    sys.modules["chromadb"] = types.SimpleNamespace()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

from app.config import APP_VERSION
from app.corpus import corpus_builder as cb

pytestmark = pytest.mark.usefixtures("isolated_metadata_projection")


def _install(tmp_path: Path):
    """A three-record build (r1..r3) over one complete source asset."""
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    asset = {
        "asset_id": "a", "sha256": "x", "filename": "x.pdf", "page_count": 1,
        "block_count": 3, "ocr_pages": 0, "warnings": [], "metadata": {},
        "pages": [{"page": 1, "width": 612, "height": 792}],
    }
    cb._json_write(repo.asset_meta_path("a"), asset)
    repo.asset_blocks_path("a").write_text(
        "".join(
            json.dumps({
                "block_id": f"b{i}", "page": 1, "bbox": [0, 0, 1, 1], "type": "paragraph",
                "text": f"Sentence {i} of the source.",
                "extraction_method": "native", "confidence": 1.0,
            }) + "\n"
            for i in (1, 2, 3)
        ),
        encoding="utf-8",
    )
    build = repo.create_build({
        "asset_id": "a", "source_sha256": "x", "source_filename": "x.pdf",
        "source_page_count": 1, "source_block_count": 3,
        "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION,
        "profile_version": 11, "app_version": APP_VERSION,
        "provider": "ollama", "model": "test", "request": {"enrichment_mode": "fast"},
        "manifest": {"title": "Book", "document_author": "Derrida"},
        "status": "awaiting_review", "stage": "review",
    })
    bid = build["build_id"]
    repo.save_records(bid, [
        {
            "record_id": f"r{i}", "record_revision": 1, "text": f"Sentence {i} of the source.",
            "text_length": len(f"Sentence {i} of the source."), "source_asset_id": "a",
            "source_block_ids": [f"b{i}"], "source_spans": [{"block_id": f"b{i}", "page": 1}],
            "pdf_pages": [1], "accepted": False, "rejected": False,
            "review_disposition": "pending", "metadata_field_status": {},
            "metadata_stage_status": {"discourse": "complete", "quotation": "complete", "indexing": "complete"},
            "metadata_enrichment_state": "complete",
        }
        for i in (1, 2, 3)
    ])
    return repo, bid


def test_bulk_disposition_commits_only_the_selected_records(tmp_path, monkeypatch):
    """Bulk-rejecting one record of three writes one record, not the store (plan W4)."""
    repo, bid = _install(tmp_path)
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    try:
        jsonl = repo.build_records_path(bid)
        before = jsonl.read_bytes()
        monkeypatch.setattr(
            repo, "save_records",
            lambda *args, **kwargs: pytest.fail("bulk disposition rewrote the whole record store"),
        )
        result = manager.bulk_disposition(bid, "rejected", record_ids=["r1"])
        assert result["changed"] == 1
        stored = {row["record_id"]: row for row in repo.load_records(bid)}
        assert stored["r1"]["review_disposition"] == "rejected"
        assert stored["r1"]["record_revision"] == 2
        assert stored["r1"]["rejected"] is True
        assert "__review__" in stored["r1"].get("human_touched_fields", [])
        assert stored["r2"]["review_disposition"] == "pending"
        assert stored["r2"]["record_revision"] == 1
        assert jsonl.read_bytes() == before
        assert (repo.get_build(bid).get("records_projection") or {}).get("dirty") is True
    finally:
        manager._executor.shutdown(wait=True)


def test_boundary_adjudication_commits_only_the_adjudicated_pair(tmp_path, monkeypatch):
    """The second reader's verdict lands on the pair, not on every record (plan W4)."""
    repo, bid = _install(tmp_path)
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    try:
        manager._runtime_requests[bid] = {"provider": "ollama", "model": "test"}
        monkeypatch.setattr(
            manager, "_adjudicate_record_boundary_pair",
            lambda left, right, manifest, request, build_id: {
                "boundary_id": "r1->r2", "decision": "keep", "confidence": 0.91,
                "reason": "Coherent boundary", "suggested_after_block_id": "b1",
            },
        )
        jsonl = repo.build_records_path(bid)
        before = jsonl.read_bytes()
        monkeypatch.setattr(
            repo, "save_records",
            lambda *args, **kwargs: pytest.fail("boundary adjudication rewrote the whole record store"),
        )
        result = manager.adjudicate_record_boundary(bid, "r1", "next")
        assert result["decision"]["decision"] == "keep"
        assert result["left_record"]["record_id"] == "r1"
        assert result["right_record"]["record_id"] == "r2"
        stored = {row["record_id"]: row for row in repo.load_records(bid)}
        assert stored["r1"]["boundary_llm_after"]["decision"] == "keep"
        assert stored["r2"]["boundary_llm_before"]["confidence"] == 0.91
        assert stored["r3"].get("boundary_llm_after") is None
        assert stored["r3"].get("boundary_llm_before") is None
        assert stored["r3"]["record_revision"] == 1
        assert jsonl.read_bytes() == before
        assert (repo.get_build(bid).get("records_projection") or {}).get("dirty") is True
        history = repo.get_build(bid).get("boundary_second_reader_history") or []
        assert history and history[-1]["requested_by"] == "human"
    finally:
        manager._executor.shutdown(wait=True)


def test_text_touchup_commands_commit_only_the_touched_record(tmp_path, monkeypatch):
    """Saving and then dismissing a proposal each write one record, not the store (plan W4)."""
    repo, bid = _install(tmp_path)
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    try:
        jsonl = repo.build_records_path(bid)
        before = jsonl.read_bytes()
        monkeypatch.setattr(
            repo, "save_records",
            lambda *args, **kwargs: pytest.fail("the touch-up command rewrote the whole record store"),
        )
        saved = manager.save_text_touchup_proposal(
            bid, "r1",
            {"proposal_id": "touchup-1", "source_text": "Sentence 1 of the source.",
             "proposed_text": "Suggested text."},
        )
        assert saved["text_touchup_proposal"]["proposal_id"] == "touchup-1"
        assert saved["text_touchup_proposal"]["status"] == "pending_review"
        stored = {row["record_id"]: row for row in repo.load_records(bid)}
        assert stored["r1"]["needs_review"] is True
        assert stored["r1"]["text_touchup_proposal"]["proposed_text"] == "Suggested text."
        assert stored["r2"].get("text_touchup_proposal") is None
        assert stored["r2"]["record_revision"] == 1
        assert stored["r3"].get("text_touchup_proposal") is None
        assert stored["r3"]["record_revision"] == 1

        dismissed = manager.set_text_touchup_proposal_status(bid, "r1", "dismissed")
        assert dismissed["text_touchup_proposal"]["status"] == "dismissed"
        stored = {row["record_id"]: row for row in repo.load_records(bid)}
        assert stored["r1"]["text_touchup_proposal"]["status"] == "dismissed"
        assert stored["r2"].get("text_touchup_proposal") is None
        assert jsonl.read_bytes() == before
        assert (repo.get_build(bid).get("records_projection") or {}).get("dirty") is True
    finally:
        manager._executor.shutdown(wait=True)


def test_metadata_rerun_commits_only_the_rerun_record(tmp_path, monkeypatch):
    """A single-record re-enrichment writes that record, not the store (plan W4)."""
    repo, bid = _install(tmp_path)
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    try:
        def fake(_request, prompt, *, response_model, max_tokens, schema_name, build_id="", **_kwargs):
            return {
                "metadata": {"region_type": "main_text", "primary_text": True, "discourse_role": "analysis"},
                "field_evidence": {}, "review_reason": "",
            }

        monkeypatch.setattr(manager, "_chat_json", fake)
        jsonl = repo.build_records_path(bid)
        before = jsonl.read_bytes()
        monkeypatch.setattr(
            repo, "save_records",
            lambda *args, **kwargs: pytest.fail("the metadata rerun rewrote the whole record store"),
        )
        updated = manager.rerun_metadata(
            bid, "r1",
            {"provider": "ollama", "model": "test", "enrichment_mode": "fast", "families": ["discourse"]},
        )
        assert updated["record_id"] == "r1"
        stored = {row["record_id"]: row for row in repo.load_records(bid)}
        # The re-enrichment's own result — not merely the validation's derived
        # fields — is committed to the target row, and nowhere else.
        assert stored["r1"].get("discourse_role") == "analysis"
        assert stored["r2"].get("discourse_role") is None
        assert stored["r3"].get("discourse_role") is None
        assert stored["r2"]["record_revision"] == 1
        assert stored["r3"]["record_revision"] == 1
        assert jsonl.read_bytes() == before
        assert (repo.get_build(bid).get("records_projection") or {}).get("dirty") is True
    finally:
        manager._executor.shutdown(wait=True)
