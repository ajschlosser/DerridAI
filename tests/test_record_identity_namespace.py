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

"""Record identity must namespace the source document (cELF remediation R01).

Why: Record keys derived from a cleaned filename prefix collide across documents
with equal stems (``Book.pdf`` and ``Book.txt`` both produced ``book-00001``), and
joins keyed by Record ID alone then let one document's evidence masquerade as
another's current support. The identity contract gives every Record a key that
carries its document namespace and keeps every join scope-aware.
How: generation, repository writes, memory support lookup and retrieval rank
fusion are each exercised with same-key, different-document fixtures plus
positive controls.
"""

from __future__ import annotations

import pytest
from app.corpus import corpus_build_manager as cbm
from app.corpus.corpus_models import PROFILE_VERSION, SCHEMA_VERSION
from app.corpus.corpus_segmentation import _construct_records
from app.research.research_memory import _evidence_records, _support_status


def _asset(asset_id: str, filename: str, **extra: object) -> dict:
    return {"asset_id": asset_id, "filename": filename, **extra}


def _blocks(prefix: str, count: int = 2) -> list[dict]:
    return [
        {"block_id": f"{prefix}-b{index}", "text": f"Sentence {index} of {prefix}.", "page": 1}
        for index in range(count)
    ]


# --- Generation: the record key carries the document namespace -----------------


def test_same_stem_documents_get_disjoint_record_ids() -> None:
    """Book.pdf and Book.txt segment into separately addressable Records."""
    pdf_records = _construct_records(_asset("pdf-aaa111222", "Book.pdf"), _blocks("pdf"), [])
    txt_records = _construct_records(_asset("pdf-bbb333444", "Book.txt"), _blocks("txt"), [])
    assert pdf_records and txt_records
    pdf_ids = {record["record_id"] for record in pdf_records}
    txt_ids = {record["record_id"] for record in txt_records}
    assert pdf_ids.isdisjoint(txt_ids)
    for record in pdf_records:
        assert record["source_document_id"] == "pdf-aaa111222"
    for record in txt_records:
        assert record["source_document_id"] == "pdf-bbb333444"


def test_non_latin_filenames_do_not_collapse_record_ids() -> None:
    """Accents stripped and fully non-Latin stems must not share one prefix key."""
    accented = _construct_records(_asset("pdf-ccc555666", "Édition.pdf"), _blocks("a"), [])
    casefolded = _construct_records(_asset("pdf-ddd777888", "édition.pdf"), _blocks("b"), [])
    latin1_fallback = _construct_records(_asset("pdf-eee999000", "Ärgös.pdf"), _blocks("c"), [])
    other_script = _construct_records(_asset("pdf-fff111222", "Ωμέγα.pdf"), _blocks("d"), [])
    ids = [
        records[0]["record_id"]
        for records in (accented, casefolded, latin1_fallback, other_script)
    ]
    assert len(set(ids)) == len(ids)


def test_record_id_carries_its_document_namespace() -> None:
    """Every generated key embeds the content-addressed asset identifier."""
    records = _construct_records(_asset("pdf-aaa111222", "Book.pdf"), _blocks("pdf", 3), [])
    assert records
    for index, record in enumerate(records, 1):
        assert str(record["record_id"]).startswith(f"pdf-aaa111222-{index:05d}")


def test_identical_segmentation_inputs_are_idempotent() -> None:
    """An exact retry allocates the same identities, so retries stay idempotent."""
    asset = _asset("pdf-aaa111222", "Book.pdf")
    blocks = _blocks("pdf")
    first = [record["record_id"] for record in _construct_records(asset, blocks, [])]
    second = [record["record_id"] for record in _construct_records(asset, blocks, [])]
    assert first and first == second


# --- Repository: divergent upserts are rejected, never overwritten -------------


def _build(repo: cbm.PdfCorpusRepository) -> dict:
    return repo.create_build({
        "asset_id": "pdf-test",
        "source_sha256": "abc",
        "source_filename": "test.pdf",
        "source_page_count": 1,
        "source_block_count": 2,
        "schema_version": SCHEMA_VERSION,
        "profile_id": PROFILE_VERSION,
        "profile_version": 1,
        "provider": "ollama",
        "model": "test",
        "request": {},
        "warnings": [],
    })


def test_update_record_rejects_a_divergent_source_document(tmp_path) -> None:
    """A patch claiming a different document for a stored key is refused intact."""
    repo = cbm.PdfCorpusRepository(tmp_path / "repo")
    build_id = _build(repo)["build_id"]
    repo.save_records(build_id, [
        {"record_id": "r1", "text": "original text", "source_document_id": "doc-a", "record_revision": 1},
    ])
    with pytest.raises(ValueError, match="source document"):
        repo.update_record(build_id, {
            "record_id": "r1", "text": "divergent text", "source_document_id": "doc-b", "record_revision": 1,
        })
    stored = repo.get_record(build_id, "r1")
    assert stored["text"] == "original text"
    assert stored["source_document_id"] == "doc-a"


def test_update_record_still_accepts_same_document_edits(tmp_path) -> None:
    """Positive control: an edit inside the same document commits normally."""
    repo = cbm.PdfCorpusRepository(tmp_path / "repo")
    build_id = _build(repo)["build_id"]
    repo.save_records(build_id, [
        {"record_id": "r1", "text": "original text", "source_document_id": "doc-a", "record_revision": 1},
    ])
    result = repo.update_record(build_id, {
        "record_id": "r1", "text": "corrected text", "source_document_id": "doc-a", "record_revision": 1,
    })
    assert result["text"] == "corrected text"
    assert repo.get_record(build_id, "r1")["text"] == "corrected text"


def test_save_records_rejects_duplicate_record_ids(tmp_path) -> None:
    """A wholesale write cannot smuggle two records under one key."""
    repo = cbm.PdfCorpusRepository(tmp_path / "repo")
    build_id = _build(repo)["build_id"]
    with pytest.raises(ValueError, match="record_id"):
        repo.save_records(build_id, [
            {"record_id": "r1", "text": "first", "source_document_id": "doc-a"},
            {"record_id": "r1", "text": "second", "source_document_id": "doc-a"},
        ])
    assert repo.load_records(build_id) == []


# --- Memory: support lookup never conflates documents --------------------------


def _evidence(evidence_id: str, record_id: str, document_id: str, revision: int) -> dict:
    return {
        "evidence_id": evidence_id,
        "record": {
            "record_id": record_id,
            "source_document_id": document_id,
            "record_revision": revision,
        },
    }


def test_memory_support_lookup_is_document_scoped() -> None:
    """Two documents sharing one Record ID each match their own evidence only."""
    evidence = [
        _evidence("e1", "shared-1", "doc-a", 3),
        _evidence("e2", "shared-1", "doc-b", 1),
    ]
    in_evidence = _evidence_records(evidence)
    support_a = {"record_id": "shared-1", "source_document_id": "doc-a", "record_revision": 3}
    status_a = _support_status(support_a, in_evidence)
    assert status_a["status"] == "in_current_evidence"
    assert status_a["evidence_id"] == "e1"
    support_b = {"record_id": "shared-1", "source_document_id": "doc-b", "record_revision": 1}
    status_b = _support_status(support_b, in_evidence)
    assert status_b["status"] == "in_current_evidence"
    assert status_b["evidence_id"] == "e2"


def test_ambiguous_record_id_without_scope_is_not_cited() -> None:
    """A support with no document scope never silently borrows one document's evidence."""
    evidence = [
        _evidence("e1", "shared-1", "doc-a", 3),
        _evidence("e2", "shared-1", "doc-b", 1),
    ]
    in_evidence = _evidence_records(evidence)
    support = {"record_id": "shared-1", "record_revision": 3}
    status = _support_status(support, in_evidence)
    assert status["status"] == "not_in_current_evidence"
    assert status.get("evidence_id") is None


def test_unscoped_support_resolves_when_exactly_one_document_matches() -> None:
    """Positive control: an unambiguous bare Record ID still resolves."""
    evidence = [_evidence("e1", "unique-1", "doc-a", 3)]
    in_evidence = _evidence_records(evidence)
    support = {"record_id": "unique-1", "record_revision": 3}
    status = _support_status(support, in_evidence)
    assert status["status"] == "in_current_evidence"
    assert status["evidence_id"] == "e1"


# --- Retrieval fusion: rank fusion keeps document scopes separate --------------


def _hit(record_id: str, document_id: str, collection: str, rank: int) -> dict:
    return {
        "record": {"record_id": record_id, "source_document_id": document_id, "text": "t"},
        "collection": collection,
        "search_rank": rank,
        "search_type": "semantic",
        "distance": 0.1,
    }


def test_fusion_keeps_same_id_under_different_documents_separate() -> None:
    """One Record ID under two documents yields two candidates, never one merged row."""
    from app.rag import _fuse_retrieval_hits

    hits = [
        _hit("shared-1", "doc-a", "en", 1),
        _hit("shared-1", "doc-b", "fr", 2),
    ]
    dedup, ambiguous = _fuse_retrieval_hits(hits, rrf_k=60.0)
    assert len(dedup) == 2
    assert ambiguous == {"shared-1"}
    scopes = {value["record"]["source_document_id"] for value in dedup.values()}
    assert scopes == {"doc-a", "doc-b"}


def test_fusion_merges_one_record_across_collections() -> None:
    """Positive control: the same document's Record fuses across retrieval routes."""
    from app.rag import _fuse_retrieval_hits

    hits = [
        _hit("r1", "doc-a", "en", 1),
        _hit("r1", "doc-a", "fr", 2),
    ]
    dedup, ambiguous = _fuse_retrieval_hits(hits, rrf_k=60.0)
    assert len(dedup) == 1
    assert not ambiguous
    row = next(iter(dedup.values()))
    assert len(row["retrieval_hits"]) == 2