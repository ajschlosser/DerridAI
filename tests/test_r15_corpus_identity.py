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

"""Durable corpus identity for publications (cELF remediation R15).

Why: the audit (finding R15; owner rulings D16/D21; SPECIFICATION.md
CorpusPublication) found that a publication had no stable corpus identity, no
publication version, no retained manifest, and no guarantee that an interrupted
publication leaves the last valid release alone. Republishing without an edit
even dropped the previous publication pointer silently, and the bounded
20-entry history was the only record of superseded releases.

How: each test drives the real manager publish/edit seams. The scenarios are
T15's: publish twice without edits, edit and publish again, exceed the 20-entry
history, resolve every older snapshot from its own manifest, verify exact
compressed bytes against the detached digest, detect altered bytes, check the
approved site coverage independently, and confirm an interrupted publication
cannot supersede the last valid release.
"""

from __future__ import annotations

import io
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

import pytest
from app import site_publication
from app.celf_conformance import (
    PUBLICATION_SCHEMA_VERSION,
    build_conformance_claim_package,
)
from app.corpus import corpus_build_manager as corpus_build_manager_module
from app.corpus import corpus_builder as cb
from app.derridai_ledger import iter_jsonl_zst


def _install_corpus(repo: cb.PdfCorpusRepository):
    """Create an asset and a ready build with two accepted, publishable records.

    One record per Work, so the site-coverage check can select a subset.
    """
    asset = {
        "asset_id": "pdf-test", "sha256": "source-sha", "filename": "test.pdf",
        "page_count": 1, "block_count": 1, "ocr_pages": 0, "warnings": [],
        "metadata": {}, "pages": [],
    }
    cb._json_write(repo.asset_meta_path("pdf-test"), asset)
    repo.asset_blocks_path("pdf-test").write_text(
        json.dumps({"block_id": "b1", "page": 1, "bbox": [0, 0, 1, 1], "type": "paragraph",
                    "text": "Record text", "extraction_method": "native", "confidence": 1.0}) + "\n"
    )
    build = repo.create_build({
        "asset_id": "pdf-test", "source_sha256": "source-sha", "source_filename": "test.pdf",
        "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION,
        "profile_version": 8, "app_version": "0.60.0",
        "document_prompt_version": cb.DOCUMENT_PROMPT_VERSION,
        "segmentation_prompt_version": cb.SEGMENTATION_PROMPT_VERSION,
        "metadata_prompt_version": cb.METADATA_PROMPT_VERSION,
        "provider": "ollama", "model": "profile-model",
        "request": {"provider_profile_id": "primary",
                    "record_sizing": {"preferred_record_chars": 1750}},
        "manifest": {"title": "Test Book", "document_author": "Test Author"},
        "validation": {"valid": True},
    })
    records = [
        {
            "record_id": record_id, "record_revision": 1, "text": "Record text",
            "text_length": 11, "source_asset_id": "pdf-test", "source_block_ids": ["b1"],
            "source_spans": [{"block_id": "b1", "page": 1}], "work": work,
            "accepted": True, "review_disposition": "accepted", "needs_review": False,
            "region_type": "main_text", "primary_text": True, "discourse_role": "assertion",
            "metadata_complete": True, "metadata_incomplete_fields": [],
            "metadata_field_status": {
                "region_type": {"status": "human_confirmed"},
                "primary_text": {"status": "human_confirmed"},
                "discourse_role": {"status": "human_confirmed"},
            },
        }
        for record_id, work in (("r1", "Work A"), ("r2", "Work B"))
    ]
    repo.save_records(build["build_id"], records)
    build.update({
        "record_count": 2, "accepted_count": 2, "rejected_count": 0,
        "needs_review_count": 0, "validation": {"valid": True},
        "status": "ready", "stage": "ready", "progress": 0.98,
    })
    repo.save_build(build)
    return build


def _edit_record(manager: cb.PdfCorpusBuildManager, build_id: str) -> dict:
    """One real review edit, which demotes the current publication to history."""
    records = manager.repo.load_records(build_id)
    record = records[0]
    previous = dict(record)
    record["topics"] = [*(record.get("topics") or []), "edited"]
    manager._rewrite_targeted_record(build_id, record, previous)
    return manager.repo.get_build(build_id)


# --- Stable identity across repeated publications ----------------------------


def test_publish_twice_without_edits_issues_versions_under_one_corpus(tmp_path: Path):
    """Two publications of one build share a stable corpus_id and chain versions."""
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    build = _install_corpus(repo)
    build_id = build["build_id"]

    first = manager.publish(build_id)
    second = manager.publish(build_id)

    assert first["corpus_id"] == second["corpus_id"]
    assert first["corpus_id"] == f"corpus-{build_id.removeprefix('build-')}"
    assert (first["publication_version"], second["publication_version"]) == (1, 2)
    assert first["predecessor"] is None
    assert second["predecessor"] == {
        "publication_id": first["publication_id"],
        "publication_version": 1,
    }
    # Both artifacts and both manifests survive; the superseded release is not
    # merely unpointed, it is resolvable from its own manifest.
    for publication in (first, second):
        manifest = manager.load_publication_manifest(publication["publication_id"])
        assert manifest["publication_id"] == publication["publication_id"]
        assert manifest["corpus_id"] == first["corpus_id"]
        assert repo.publication_path(publication["publication_id"]).is_file()
    # The live pointer is the newest publication; the older one moved to history.
    refreshed = repo.get_build(build_id)
    assert refreshed["publication"]["publication_id"] == second["publication_id"]
    assert [item["publication_id"] for item in refreshed["publication_history"]] == [
        first["publication_id"]
    ]
    assert refreshed["publication_version_count"] == 2


def test_edit_then_republish_keeps_the_chain_and_history(tmp_path: Path):
    """An edit demotes the live publication; republishing continues the version chain."""
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    build = _install_corpus(repo)
    build_id = build["build_id"]

    first = manager.publish(build_id)
    edited = _edit_record(manager, build_id)
    assert edited["publication"] is None
    assert edited["publication_status"] == "unpublished"
    assert [item["publication_id"] for item in edited["publication_history"]] == [
        first["publication_id"]
    ]

    second = manager.publish(build_id)
    assert second["publication_version"] == 2
    # The predecessor is the demoted release, found in history.
    assert second["predecessor"] == {
        "publication_id": first["publication_id"],
        "publication_version": 1,
    }
    refreshed = repo.get_build(build_id)
    assert refreshed["publication_version_count"] == 2


def test_older_snapshots_resolve_beyond_the_bounded_history(tmp_path: Path):
    """Beyond 20 entries the history truncates, but every manifest still resolves.

    T15: exceed the existing 20-entry edit history and resolve all older
    snapshots from their own manifests.
    """
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    build = _install_corpus(repo)
    build_id = build["build_id"]

    issued: list[dict] = []
    for cycle in range(22):
        publication = manager.publish(build_id)
        assert publication["publication_version"] == cycle + 1
        issued.append(publication)
        _edit_record(manager, build_id)

    refreshed = repo.get_build(build_id)
    history = refreshed["publication_history"]
    # The bounded history dropped the oldest entries...
    assert len(history) == 20
    assert history[0]["publication_id"] == issued[2]["publication_id"]
    # ...but every issued snapshot resolves from its own retained manifest.
    for expected_version, publication in enumerate(issued, start=1):
        manifest = manager.load_publication_manifest(publication["publication_id"])
        assert manifest["publication_version"] == expected_version
        assert manifest["corpus_id"] == publication["corpus_id"]
        assert manifest["build_id"] == build_id
        assert repo.publication_path(publication["publication_id"]).is_file()


def test_manifest_retains_identity_versions_time_predecessor_and_references(tmp_path: Path):
    """The retained manifest carries the full durable record (R15 action)."""
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    build = _install_corpus(repo)
    build_id = build["build_id"]

    first = manager.publish(build_id)
    second = manager.publish(build_id)
    manifest = manager.load_publication_manifest(second["publication_id"])

    assert manifest["manifest_schema"] == "derridai-publication-manifest-v1"
    assert manifest["corpus_id"] == first["corpus_id"]
    assert manifest["build_id"] == build_id
    assert manifest["asset_id"] == "pdf-test"
    assert manifest["publication_id"] == second["publication_id"]
    assert manifest["publication_version"] == 2
    assert manifest["predecessor"] == {
        "publication_id": first["publication_id"],
        "publication_version": 1,
    }
    assert manifest["created_at"] == second["created_at"]
    assert manifest["specification_version"] == "1.0"
    # The formerly dead constant is now the quoted publication-format contract.
    assert manifest["publication_format"] == PUBLICATION_SCHEMA_VERSION
    references = manifest["content_references"]
    assert references["archive_filename"].endswith(".jsonl.zst")
    assert references["integrity_filename"].endswith(".sha512")
    assert references["manifest_filename"].endswith(".manifest.json")
    assert references["compression"] == "zstd"
    assert references["media_type"] == "application/zstd"
    assert references["compressed_bytes"] > 0
    assert references["uncompressed_bytes"] > 0
    # Digests are labelled by algorithm, scope and representation.
    labels = {
        (entry["algorithm"], entry["scope"], entry["representation"])
        for entry in manifest["digests"]
    }
    assert labels == {
        ("sha256", "content", "jsonl"),
        ("sha512", "content", "jsonl"),
        ("sha256", "archive", "jsonl.zst"),
        ("sha512", "archive", "jsonl.zst"),
    }
    # The scoped conformance report rides with the manifest (R16 surface).
    assert manifest["celf_conformance"]["report_schema"] == "derridai-celf-conformance-report-v1"
    # The claim package rides beside it (R16 remainder): the evidence travels
    # with the artifact, so a reviewer holding only the sidecar can verify
    # which claims were permitted without recomputing anything.
    package = manifest["celf_claim_package"]
    assert package["schema"] == "derridai-celf-claim-package-v1"
    assert package["reference_report"] == manifest["celf_conformance"]
    recomputed = build_conformance_claim_package(manifest["celf_conformance"])
    assert (
        package["lossless_mapping"]["reference_report_digest"]
        == recomputed["lossless_mapping"]["reference_report_digest"]
    )
    full_claim = next(
        entry for entry in package["candidate_claims"] if entry["claim_id"] == "full-conformance"
    )
    assert full_claim["status"] == "deferred"


def test_publication_dict_projects_labeled_digests_and_identity(tmp_path: Path):
    """The publication payload carries identity and the labeled digest array."""
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    build = _install_corpus(repo)
    publication = manager.publish(build["build_id"])

    assert publication["corpus_id"].startswith("corpus-")
    assert publication["publication_version"] == 1
    assert publication["manifest_filename"].endswith(".manifest.json")
    digests = {(entry["algorithm"], entry["scope"]): entry["hex"] for entry in publication["digests"]}
    # The flat keys are projections of the labeled entries, not rivals.
    assert digests[("sha256", "content")] == publication["sha256"]
    assert digests[("sha512", "content")] == publication["content_sha512"]
    assert digests[("sha256", "archive")] == publication["archive_sha256"]
    assert digests[("sha512", "archive")] == publication["sha512"]
    assert publication["sha512"] == publication["archive_sha512"]


# --- Detached digest verification --------------------------------------------


def test_verification_passes_on_exact_bytes_and_detects_altered_bytes(tmp_path: Path):
    """verify_publication checks the exact compressed and decompressed bytes."""
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    build = _install_corpus(repo)
    build_id = build["build_id"]

    publication = manager.publish(build_id)
    report = manager.verify_publication(publication["publication_id"])
    assert report["verified"] is True
    assert report["errors"] == []
    assert report["corpus_id"] == publication["corpus_id"]
    assert report["publication_version"] == 1
    assert report["integrity_sidecar"]["present"] is True
    assert report["integrity_sidecar"]["matches"] is True
    assert all(entry["matches"] for entry in report["digests"])
    assert len(report["digests"]) == 4

    # Replace the archive with different valid bytes: every scope's digest and
    # the detached sidecar must disagree, and verification must say so. An
    # edit first, so the second publication's content genuinely differs.
    _edit_record(manager, build_id)
    other = manager.publish(build_id)
    archive = repo.publication_path(publication["publication_id"])
    archive.write_bytes(repo.publication_path(other["publication_id"]).read_bytes())
    tampered = manager.verify_publication(publication["publication_id"])
    assert tampered["verified"] is False
    assert tampered["integrity_sidecar"]["matches"] is False
    mismatched = {(entry["algorithm"], entry["scope"]) for entry in tampered["digests"] if not entry["matches"]}
    assert mismatched == {
        ("sha256", "content"), ("sha512", "content"),
        ("sha256", "archive"), ("sha512", "archive"),
    }
    assert len(tampered["errors"]) >= 5


def test_altered_archive_byte_is_detected(tmp_path: Path):
    """A single flipped byte is detected, whether as corruption or a mismatch."""
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    build = _install_corpus(repo)
    publication = manager.publish(build["build_id"])
    archive = repo.publication_path(publication["publication_id"])
    raw = bytearray(archive.read_bytes())
    raw[len(raw) // 2] ^= 0xFF
    archive.write_bytes(bytes(raw))
    try:
        report = manager.verify_publication(publication["publication_id"])
    except Exception:
        # Decompression failed outright: the alteration is still detected.
        return
    assert report["verified"] is False
    assert report["errors"]


def test_missing_manifest_is_a_clear_refusal(tmp_path: Path):
    """An unresolvable publication stays visibly unresolvable (no substitution)."""
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    build = _install_corpus(repo)
    manager.publish(build["build_id"])
    with pytest.raises(ValueError, match="No retained publication manifest"):
        manager.load_publication_manifest("publication-does-not-exist")


# --- Interrupted publication --------------------------------------------------


def test_interrupted_publication_cannot_supersede_the_last_valid_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A failure while writing artifacts leaves the previous release intact."""
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    build = _install_corpus(repo)
    build_id = build["build_id"]

    first = manager.publish(build_id)
    first_bytes = repo.publication_path(first["publication_id"]).read_bytes()
    first_manifest = manager.load_publication_manifest(first["publication_id"])

    real_write = corpus_build_manager_module.write_jsonl_zst

    def interrupted(*args, **kwargs):
        # The archive write itself fails: nothing is committed.
        raise RuntimeError("simulated interruption during publication")

    monkeypatch.setattr(corpus_build_manager_module, "write_jsonl_zst", interrupted)
    with pytest.raises(RuntimeError, match="simulated interruption"):
        manager.publish(build_id)

    refreshed = repo.get_build(build_id)
    assert refreshed["publication"]["publication_id"] == first["publication_id"]
    assert refreshed["publication_status"] == "published"
    assert repo.publication_path(first["publication_id"]).read_bytes() == first_bytes
    assert manager.load_publication_manifest(first["publication_id"]) == first_manifest
    # The failed attempt consumed its reserved version but left no artifacts
    # of its own: only the first release's three files exist.
    assert refreshed["publication_version_count"] == 2
    allowed = {
        f"{first['publication_id']}.jsonl.zst",
        f"{first['publication_id']}.jsonl.zst.sha512",
        f"{first['publication_id']}.manifest.json",
    }
    assert {path.name for path in (repo.root / "publications").iterdir()} == allowed

    # A retry issues the next version; the failed attempt's version is a gap,
    # never reused.
    monkeypatch.setattr(corpus_build_manager_module, "write_jsonl_zst", real_write)
    retry = manager.publish(build_id)
    assert retry["publication_version"] == 3
    assert retry["predecessor"] == {
        "publication_id": first["publication_id"],
        "publication_version": 1,
    }
    assert manager.verify_publication(retry["publication_id"])["verified"] is True


def test_failure_after_archive_write_cleans_up_orphan_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """If the archive lands but a later step fails, the orphan is removed."""
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    build = _install_corpus(repo)
    build_id = build["build_id"]

    first = manager.publish(build_id)
    first_bytes = repo.publication_path(first["publication_id"]).read_bytes()

    real_write = corpus_build_manager_module.write_jsonl_zst

    def fail_after_write(*args, **kwargs):
        real_write(*args, **kwargs)
        raise RuntimeError("simulated interruption after the archive write")

    monkeypatch.setattr(corpus_build_manager_module, "write_jsonl_zst", fail_after_write)
    with pytest.raises(RuntimeError, match="after the archive write"):
        manager.publish(build_id)

    refreshed = repo.get_build(build_id)
    assert refreshed["publication"]["publication_id"] == first["publication_id"]
    assert repo.publication_path(first["publication_id"]).read_bytes() == first_bytes
    # The orphan archive of the failed attempt is gone; the previous release
    # (same directory) is untouched.
    orphaned = [
        path for path in (repo.root / "publications").iterdir()
        if path.name.endswith(".jsonl.zst")
        and not path.name.startswith(first["publication_id"])
    ]
    assert orphaned == []


# --- Site coverage checked independently (D21) --------------------------------


def test_site_coverage_is_checked_independently_of_the_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The site's declared coverage matches the archive's records for its works.

    D21: a static site is a derivative projection, not a release. The check
    reads the archive bytes and the site bundle independently and compares
    them; the site manifest must also declare the projection and the possible
    coverage difference (R16 wording).
    """
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    build = _install_corpus(repo)
    publication = manager.publish(build["build_id"])

    archive_rows = list(
        iter_jsonl_zst(repo.publication_path(publication["publication_id"]), rehydrate_evidence=False)
    )
    archive_by_id = {str(row["record_id"]): str(row.get("work") or "") for row in archive_rows}
    assert archive_by_id == {"r1": "Work A", "r2": "Work B"}

    # The site is built from the corpus store; serve the same records the
    # archive holds, as the real store sync would.
    monkeypatch.setattr(
        site_publication,
        "ensure_runtime",
        lambda: {
            "engine": b"export const engine = 1;",
            "license": b"Apache License fixture",
            "wasm_factory": b"export default function factory() {}",
            "wasm": b"\x00asm" + bytes(range(64)) * 4,
        },
    )
    store_records = [dict(row) for row in archive_rows]
    monkeypatch.setattr(
        site_publication.store,
        "export_site_projection",
        lambda store_name, works: {
            "store": {"name": store_name, "filter_fields": ["work"]},
            "records": [
                {"record": record, "embedding": None}
                for record in store_records
                if str(record.get("work") or "") in works
            ],
        },
    )
    bundle = site_publication.build_site_bundle(
        store_name="derrida", works=["Work A"], title="Coverage Site",
    )
    with zipfile.ZipFile(io.BytesIO(bundle.payload)) as archive:
        runtime = archive.read("derridai-site.js").decode("utf-8")
    payload = runtime[len(f"globalThis.{site_publication.PACKAGE_GLOBAL}="):].split(";\n", 1)[0]
    package = json.loads(payload)
    manifest = package["manifest"]
    site_record_ids = {
        str(row["record_id"])
        for chunk in package["chunks"]
        for row in json.loads(
            __import__("base64").b64decode(chunk["records_b64"])
        )
    }

    # Independent comparison: the site covers exactly the archive's records
    # for the selected work, and declares that coverage honestly.
    expected = {rid for rid, work in archive_by_id.items() if work == "Work A"}
    assert site_record_ids == expected
    assert manifest["corpus_id"] == "derrida"
    assert manifest["publication_version"] == 1
    works_summary = {item["work"]: item["record_count"] for item in manifest["works"]}
    archive_work_counts: dict[str, int] = {}
    for work in archive_by_id.values():
        archive_work_counts[work] = archive_work_counts.get(work, 0) + 1
    assert works_summary == {"Work A": archive_work_counts["Work A"]}
    conformance = manifest["celf_conformance"]
    assert conformance["full_conformance"] is False
    assert any("derivative projections" in text for text in conformance["limitations"])
    assert any("selected works" in text for text in conformance["limitations"])