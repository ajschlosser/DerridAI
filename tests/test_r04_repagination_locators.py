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

"""T04: repagination must never redirect a saved locator (finding R04).

Scenario (owner-verified, 2027-01-02): four distinct 80-word paragraphs at 300 words
per page pack as page1={alpha, beta, gamma}, page2={delta}. The saved locator
``p00002-b0001`` therefore means paragraph 4 (delta). Reconfirming 300 must change
nothing; calling the API at 80 words per page re-mints every positional block ID, so
``p00002-b0001`` would otherwise mean paragraph 2 (beta) — a silent redirection.

The contract under test: the superseded block map is preserved as an archive generation,
builds pin the generation their locators were minted against, an old locator resolves to
the paragraph it named (or is reported explicitly stale), reads alone never change the
corpus, and publication refuses a stale build in both modes with a visible reason.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app.corpus.corpus_record_restructure import (  # noqa: E402
    assert_active_source_unit_ownership,
    synchronize_record_source_projection,
)
from app.corpus.corpus_segmentation import (  # noqa: E402
    _construct_records,
    page_record_boundaries,
)

# A build manager schedules a metadata-exemplar projection drain, and drain
# failures land as build warnings. These tests pin authoritative build-file
# invariants — reads must leave build.json byte-identical — so the derived
# scheduling is isolated, matching the delta-write acceptance suite.
pytestmark = pytest.mark.usefixtures("isolated_metadata_projection")

PARAGRAPHS = ["alpha " * 80, "beta " * 80, "gamma " * 80, "delta " * 80]
TEXT = "\n\n".join(paragraph.strip() for paragraph in PARAGRAPHS)
# The locator that named paragraph 4 (delta) under the 300-words-per-page estimate.
DELTA_LOCATOR = "p00002-b0001"


def _repo(tmp_path: Path):
    from app.corpus import corpus_builder as cb

    return cb.PdfCorpusRepository(tmp_path / "repo")


def _manager(repo):
    from app.corpus import corpus_builder as cb

    return cb.PdfCorpusBuildManager(repo, max_workers=1)


def _scenario(tmp_path: Path):
    """T04 baseline: asset at 300 words/page plus a build pinned to that map.

    The build's records come from deterministic page segmentation (one record per
    estimated page, as the word-count policy prescribes) and its source-unit store is
    materialized explicitly — the state a build reaches after structural review.
    """
    repo = _repo(tmp_path)
    asset = repo.save_asset(TEXT.encode(), filename="notes.txt")
    asset_id = str(asset["asset_id"])
    build = repo.create_build({
        "asset_id": asset_id,
        "source_sha256": asset["sha256"],
        "source_filename": "notes.txt",
        "source_page_count": asset["page_count"],
        "source_block_count": asset["block_count"],
        "manifest": {"title": "Notes", "document_author": "Test Author"},
    })
    build_id = str(build["build_id"])
    blocks = [block for block in repo.load_blocks(asset_id) if not block.get("excluded_reason")]
    records = _construct_records(asset, blocks, page_record_boundaries(blocks))
    repo.save_records(build_id, records)
    repo.save_source_units(build_id, repo.load_source_units(build_id))
    return repo, asset, build, records


def _repaginate_via_reconfirmation(repo, asset_id: str) -> None:
    """T04's exact sequence: reconfirm 300, then call the API at 80."""
    repo.apply_page_estimate(asset_id, words_per_page=300, one_record_per_page=True)
    repo.apply_page_estimate(asset_id, words_per_page=80, one_record_per_page=True)


def _validation_view(repo, manager, build: dict):
    """The build's validation view, shaped exactly as _validate_record_states shapes it."""
    build_id = str(build["build_id"])
    blocks = [
        block for block in repo.load_blocks(str(build["asset_id"]))
        if not block.get("excluded_reason")
    ]
    records = repo.load_records(build_id)
    units = repo.source_units_for_validation(build_id)
    profile = manager._profile_of_build(repo.get_build(build_id))
    return manager.validate_records(
        blocks,
        records,
        {**profile, "_validation_source_units": units, "_check_corpus_conservation": True},
    )


def _block_rows_by_id(repo, asset_id: str) -> dict[str, dict]:
    return {str(block["block_id"]): block for block in repo.load_blocks(asset_id)}


# ---------------------------------------------------------------------------
# The asset-level repair: the old map is preserved, identity is stable.
# ---------------------------------------------------------------------------


def test_reconfirming_the_estimate_is_not_a_topology_repair(tmp_path: Path):
    """Reconfirming 300 words per page changes nothing: no archive, no generation bump."""
    repo = _repo(tmp_path)
    asset = repo.save_asset(TEXT.encode(), filename="notes.txt")
    asset_id = str(asset["asset_id"])
    blocks_before = repo.asset_blocks_path(asset_id).read_bytes()

    repo.apply_page_estimate(asset_id, words_per_page=300, one_record_per_page=True)

    meta = json.loads(repo.asset_meta_path(asset_id).read_text(encoding="utf-8"))
    assert int(meta.get("block_map_generation") or 1) == 1
    assert not meta.get("block_map_history")
    assert not list((repo.root / "assets").glob(f"{asset_id}.blockmap.gen-*.json"))
    assert repo.asset_blocks_path(asset_id).read_bytes() == blocks_before


def test_repagination_preserves_the_superseded_map(tmp_path: Path):
    """A real repagination archives the old map and advances the generation (D02)."""
    repo = _repo(tmp_path)
    asset = repo.save_asset(TEXT.encode(), filename="notes.txt")
    asset_id = str(asset["asset_id"])
    old_rows = repo.load_blocks(asset_id)
    old_pages = json.loads(repo.asset_meta_path(asset_id).read_text(encoding="utf-8"))["pages"]
    assert [block["block_id"] for block in old_rows] == [
        "p00001-b0001", "p00001-b0002", "p00001-b0003", "p00002-b0001",
    ]

    revised = repo.apply_page_estimate(asset_id, words_per_page=80, one_record_per_page=True)

    assert revised["page_count"] == 4
    meta = json.loads(repo.asset_meta_path(asset_id).read_text(encoding="utf-8"))
    assert meta["block_map_generation"] == 2
    history = meta["block_map_history"]
    assert len(history) == 1
    assert history[0]["generation"] == 1
    assert history[0]["words_per_page"] == 80

    archive_path = repo.asset_block_map_archive_path(asset_id, 1)
    assert archive_path.exists()
    archive = json.loads(archive_path.read_text(encoding="utf-8"))
    # The old map is preserved exactly: old IDs, old text, old page structure.
    assert archive["blocks"] == old_rows
    assert archive["pages"] == old_pages
    digest = hashlib.sha256(
        json.dumps(archive["blocks"], ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    assert history[0]["blocks_sha256"] == digest
    by_id = {str(block["block_id"]): block for block in archive["blocks"]}
    assert by_id[DELTA_LOCATOR]["text"].startswith("delta")

    # The superseded map leaves with the asset.
    repo.delete_asset_files(asset_id)
    assert not list((repo.root / "assets").glob(f"{asset_id}.*"))


def test_paragraph_identity_is_pagination_invariant(tmp_path: Path):
    """The same paragraph keeps its source-relative index across paginations."""
    repo = _repo(tmp_path)
    asset = repo.save_asset(TEXT.encode(), filename="notes.txt")
    asset_id = str(asset["asset_id"])
    before = {
        str(block["block_id"]): int(block["paragraph_index"])
        for block in repo.load_blocks(asset_id)
    }
    assert before == {
        "p00001-b0001": 0, "p00001-b0002": 1, "p00001-b0003": 2, "p00002-b0001": 3,
    }

    repo.apply_page_estimate(asset_id, words_per_page=80, one_record_per_page=True)

    after_rows = {
        str(block["block_id"]): block for block in repo.load_blocks(asset_id)
    }
    after = {block_id: int(block["paragraph_index"]) for block_id, block in after_rows.items()}
    # delta moved from p00002-b0001 to p00004-b0001 but stayed paragraph 3 (0-based).
    assert after == {
        "p00001-b0001": 0, "p00002-b0001": 1, "p00003-b0001": 2, "p00004-b0001": 3,
    }
    assert after_rows["p00004-b0001"]["text"].startswith("delta")
    # The preserved archive proves the old ID named the same paragraph.
    archive = json.loads(
        repo.asset_block_map_archive_path(asset_id, 1).read_text(encoding="utf-8")
    )
    archived = {str(block["block_id"]): block for block in archive["blocks"]}
    assert archived[DELTA_LOCATOR]["paragraph_index"] == after_rows["p00004-b0001"]["paragraph_index"]
    assert archived[DELTA_LOCATOR]["text"] == after_rows["p00004-b0001"]["text"]


# ---------------------------------------------------------------------------
# The build-level enforcement: the old locator resolves to the minted paragraph.
# ---------------------------------------------------------------------------


def test_old_build_locator_resolves_to_the_paragraph_it_was_minted_against(tmp_path: Path):
    """After repagination the old build still resolves delta — never beta."""
    repo, asset, build, records = _scenario(tmp_path)
    asset_id = str(asset["asset_id"])
    build_id = str(build["build_id"])
    manager = _manager(repo)

    # Before repagination the build validates against its own map.
    before = _validation_view(repo, manager, build)
    assert before["valid"] is True, before["validation_issues"]

    _repaginate_via_reconfirmation(repo, asset_id)

    units = repo.load_source_units(build_id)
    by_id = {str(unit["source_unit_id"]): unit for unit in units}
    # No unintended active duplicates, unused units, loss or reordering.
    assert sorted(by_id) == ["p00001-b0001", "p00001-b0002", "p00001-b0003", "p00002-b0001"]
    assert all(unit.get("active") for unit in units)
    assert [unit["text"].split()[0] for unit in units] == ["alpha", "beta", "gamma", "delta"]
    # The saved locator still means paragraph 4 (delta), against the old pagination.
    delta_unit = by_id[DELTA_LOCATOR]
    assert delta_unit["text"].startswith("delta")
    assert not delta_unit["text"].startswith("beta")
    assert delta_unit["page"] == 2
    assert delta_unit.get("block_map_generation") == 1
    assert not delta_unit.get("stale_source_map")
    # The records are untouched: same text, same bindings.
    stored_records = repo.load_records(build_id)
    assert [(record["record_id"], record["text"]) for record in stored_records] == [
        (record["record_id"], record["text"]) for record in records
    ]

    # The validation view reports the build's map as superseded — explicitly,
    # never as a silent fidelity/coverage story against the new map.
    view = _validation_view(repo, manager, build)
    assert view["valid"] is False
    assert view["source_valid"] is False
    assert view["text_fidelity_errors"] == []
    assert view["source_order_errors"] == []
    stale = view["stale_source_map"]
    assert stale["build_block_map_generation"] == 1
    assert stale["asset_block_map_generation"] == 2
    assert stale["proven"] is True
    codes = {str(issue["code"]) for issue in view["validation_issues"]}
    assert "source_stale_map" in codes
    assert view["source_reference_errors"]


def test_validation_view_before_repagination_stays_clean_after_reconfirmation(tmp_path: Path):
    """Reconfirming the same estimate must not mark a healthy build stale."""
    repo, asset, build, _records = _scenario(tmp_path)
    asset_id = str(asset["asset_id"])
    manager = _manager(repo)

    repo.apply_page_estimate(asset_id, words_per_page=300, one_record_per_page=True)

    view = _validation_view(repo, manager, build)
    assert view["valid"] is True, view["validation_issues"]
    assert not view.get("stale_source_map")
    build_after = repo.get_build(str(build["build_id"]))
    assert (build_after.get("validation") or {}).get("stale_source_map") is None


def test_unprovable_map_reports_stale_instead_of_redirecting(tmp_path: Path):
    """A lost archive or an unpinned build reports stale; it never substitutes text."""
    repo, asset, build, records = _scenario(tmp_path)
    asset_id = str(asset["asset_id"])
    build_id = str(build["build_id"])
    manager = _manager(repo)
    _repaginate_via_reconfirmation(repo, asset_id)

    # Lose the archived map: resolution becomes unprovable.
    repo.asset_block_map_archive_path(asset_id, 1).unlink()

    state = repo.build_block_map_state(repo.get_build(build_id))
    assert state["proven"] is False
    units = repo.load_source_units(build_id)
    assert units and all(unit.get("stale_source_map") for unit in units)
    # The rows' own preserved text survives; nothing is merged from the new map.
    delta_unit = next(
        unit for unit in units if str(unit["source_unit_id"]) == DELTA_LOCATOR
    )
    assert delta_unit["text"].startswith("delta")
    # Deriving record extractions from unprovable units must not run: the preserved
    # extraction text stays untouched instead of being overwritten with "" .
    candidate = json.loads(json.dumps(records))
    synchronize_record_source_projection(candidate, units)
    assert [record["text"] for record in candidate] == [record["text"] for record in records]
    assert all(not record.get("source_extracted_text") for record in candidate)

    view = _validation_view(repo, manager, build)
    assert view["valid"] is False
    assert view["stale_source_map"]["proven"] is False
    assert {str(issue["code"]) for issue in view["validation_issues"]} >= {"source_stale_map"}

    # An unpinned build on a repaginated asset cannot prove which map it names.
    unpinned = json.loads(repo.build_path(build_id).read_text(encoding="utf-8"))
    unpinned.pop("block_map_generation", None)
    repo.save_build(unpinned)
    state = repo.build_block_map_state(repo.get_build(build_id))
    assert state["proven"] is False
    view = _validation_view(repo, manager, build)
    assert view["valid"] is False
    assert "source_stale_map" in {
        str(issue["code"]) for issue in view["validation_issues"]
    }


def test_tampered_archive_is_unprovable(tmp_path: Path):
    """A digest mismatch on the preserved map downgrades resolution to stale."""
    repo, asset, build, _records = _scenario(tmp_path)
    asset_id = str(asset["asset_id"])
    build_id = str(build["build_id"])
    _repaginate_via_reconfirmation(repo, asset_id)

    archive_path = repo.asset_block_map_archive_path(asset_id, 1)
    archive = json.loads(archive_path.read_text(encoding="utf-8"))
    archive["blocks"][0]["text"] = "tampered"
    archive_path.write_text(json.dumps(archive, ensure_ascii=False), encoding="utf-8")

    state = repo.build_block_map_state(repo.get_build(build_id))
    assert state["proven"] is False
    units = repo.load_source_units(build_id)
    assert units and all(unit.get("stale_source_map") for unit in units)


# ---------------------------------------------------------------------------
# Read-only guarantee: a migrating read cannot change the corpus.
# ---------------------------------------------------------------------------


def test_migrating_read_cannot_change_the_old_build(tmp_path: Path):
    """Reads after repagination leave every authoritative build file byte-identical."""
    repo, asset, build, _records = _scenario(tmp_path)
    asset_id = str(asset["asset_id"])
    build_id = str(build["build_id"])
    manager = _manager(repo)
    _repaginate_via_reconfirmation(repo, asset_id)

    watched = {
        "build.json": repo.build_path(build_id).read_bytes(),
        "records.jsonl": repo.build_records_path(build_id).read_bytes(),
        "source_units.jsonl": repo.build_source_units_path(build_id).read_bytes(),
    }
    records_before = repo.load_records(build_id)

    # A migrating read: everything a reader touches after the repagination.
    repo.get_build(build_id)
    repo.load_records(build_id)
    repo.load_source_units(build_id)
    repo.source_units_for_validation(build_id)
    repo.load_blocks(asset_id)
    repo.block_map_generation(asset_id)
    repo.build_block_map_state(repo.get_build(build_id))
    _validation_view(repo, manager, build)

    assert repo.load_records(build_id) == records_before
    assert repo.build_path(build_id).read_bytes() == watched["build.json"]
    assert repo.build_records_path(build_id).read_bytes() == watched["records.jsonl"]
    assert repo.build_source_units_path(build_id).read_bytes() == watched["source_units.jsonl"]

    # A build without a unit store must not gain one through reads either.
    bare = repo.create_build({"asset_id": asset_id, "source_filename": "notes.txt"})
    bare_id = str(bare["build_id"])
    repo.load_source_units(bare_id)
    repo.source_units_for_validation(bare_id)
    assert not repo.build_source_units_path(bare_id).exists()


# ---------------------------------------------------------------------------
# Restart and fresh-build consistency.
# ---------------------------------------------------------------------------


def test_restart_resolves_against_the_pinned_map(tmp_path: Path):
    """A fresh repository instance resolves the old build from persisted state alone."""
    repo, asset, build, _records = _scenario(tmp_path)
    asset_id = str(asset["asset_id"])
    build_id = str(build["build_id"])
    _repaginate_via_reconfirmation(repo, asset_id)

    restarted = _repo(tmp_path)  # same root, new instance
    pinned = json.loads(restarted.build_path(build_id).read_text(encoding="utf-8"))
    assert pinned["block_map_generation"] == 1

    units = restarted.load_source_units(build_id)
    delta_unit = next(
        unit for unit in units if str(unit["source_unit_id"]) == DELTA_LOCATOR
    )
    assert delta_unit["text"].startswith("delta")
    assert delta_unit.get("block_map_generation") == 1

    manager = _manager(restarted)
    view = _validation_view(restarted, manager, restarted.get_build(build_id))
    assert view["valid"] is False
    assert view["stale_source_map"]["build_block_map_generation"] == 1
    assert view["stale_source_map"]["asset_block_map_generation"] == 2

    # A build created after the restart pins the current generation.
    fresh = restarted.create_build({"asset_id": asset_id, "source_filename": "notes.txt"})
    assert fresh["block_map_generation"] == 2


def test_derived_asset_starts_its_own_map_lineage(tmp_path: Path):
    """A unit-derived asset is a new map: generation 1, no inherited history."""
    repo = _repo(tmp_path)
    asset = repo.save_asset(TEXT.encode(), filename="notes.txt")
    asset_id = str(asset["asset_id"])
    repo.apply_page_estimate(asset_id, words_per_page=80, one_record_per_page=True)
    origin_meta = json.loads(repo.asset_meta_path(asset_id).read_text(encoding="utf-8"))
    assert origin_meta["block_map_generation"] == 2

    derived = repo.derive_asset_with_units(asset_id, {"mode": "chars", "chars": 120})
    derived_id = str(derived["asset_id"])
    assert derived_id != asset_id
    meta = json.loads(repo.asset_meta_path(derived_id).read_text(encoding="utf-8"))
    assert meta["block_map_generation"] == 1
    assert meta["block_map_history"] == []
    children = [block for block in repo.load_blocks(derived_id) if block.get("parent_block_id")]
    assert children
    # Split children are sub-paragraph fragments: the paragraph identity is not
    # theirs to claim.
    assert all("paragraph_index" not in block for block in children)

    # The origin's own lineage is untouched and still resolves for new builds.
    build = repo.create_build({"asset_id": asset_id, "source_filename": "notes.txt"})
    state = repo.build_block_map_state(repo.get_build(str(build["build_id"])))
    assert state["pinned_generation"] == 2
    assert state["proven"] is True


def test_fresh_build_after_repagination_is_consistent(tmp_path: Path):
    """A build minted against the new map segments, validates and publishes cleanly."""
    repo = _repo(tmp_path)
    asset = repo.save_asset(TEXT.encode(), filename="notes.txt")
    asset_id = str(asset["asset_id"])
    repo.apply_page_estimate(asset_id, words_per_page=80, one_record_per_page=True)

    build = repo.create_build({
        "asset_id": asset_id,
        "source_sha256": asset["sha256"],
        "source_filename": "notes.txt",
        "source_page_count": 4,
        "source_block_count": 4,
        "manifest": {"title": "Repaginated Notes", "document_author": "Test Author"},
    })
    build_id = str(build["build_id"])
    blocks = [block for block in repo.load_blocks(asset_id) if not block.get("excluded_reason")]
    records = _construct_records(asset, blocks, page_record_boundaries(blocks))
    repo.save_records(build_id, records)
    repo.save_source_units(build_id, repo.load_source_units(build_id))

    # Segmentation: one record per page, no loss, no reordering, no duplicates.
    assert len(records) == 4
    assert [record["page_start"] for record in records] == [1, 2, 3, 4]
    assert [record["text"].split()[0] for record in records] == ["alpha", "beta", "gamma", "delta"]
    joined = "".join("".join(record["text"].split()) for record in records)
    assert joined == "".join("".join(TEXT.split()))
    seen: list[str] = []
    for record in records:
        seen.extend(str(value) for value in record["source_block_ids"])
    assert seen == ["p00001-b0001", "p00002-b0001", "p00003-b0001", "p00004-b0001"]
    assert len(set(seen)) == 4

    units = repo.load_source_units(build_id)
    assert_active_source_unit_ownership(records, units)
    assert all(unit.get("block_map_generation") == 2 for unit in units)
    assert not any(unit.get("stale_source_map") for unit in units)

    manager = _manager(repo)
    view = _validation_view(repo, manager, build)
    assert view["valid"] is True, view["validation_issues"]
    assert not view.get("stale_source_map")
    # The original paragraph-4 locator under the NEW map names delta again.
    by_id = _block_rows_by_id(repo, asset_id)
    assert by_id["p00004-b0001"]["text"].startswith("delta")


def test_publication_modes_refuse_stale_build_and_publish_fresh(tmp_path: Path):
    """Both publish modes refuse the stale build with a visible reason; a fresh
    build minted against the current map publishes in both modes."""
    repo, asset, build, _records = _scenario(tmp_path)
    asset_id = str(asset["asset_id"])
    build_id = str(build["build_id"])
    manager = _manager(repo)
    _repaginate_via_reconfirmation(repo, asset_id)

    # The repagination itself invalidated the build's cached validation verdict.
    marked = repo.get_build(build_id)
    marker_issues = (marked.get("validation") or {}).get("validation_issues") or []
    assert "source_stale_map" in {str(issue["code"]) for issue in marker_issues}

    with pytest.raises(ValueError) as strict_refusal:
        manager.publish(build_id)
    assert "source_stale_map" in str(strict_refusal.value)

    ready = repo.get_build(build_id)
    ready["status"] = "ready"
    ready["stage"] = "ready"
    repo.save_build(ready)
    with pytest.raises(ValueError) as autonomous_refusal:
        manager.publish(build_id, accept_unreviewed=True)
    assert "source_stale_map" in str(autonomous_refusal.value)
    # Nothing was published: no publication file exists for the stale build.
    assert not list((repo.root / "publications").glob(f"*{build_id.removeprefix('build-')}*"))

    # A fresh build against the current map publishes in both modes, and its
    # published locators resolve to the right paragraphs under the new map.
    from app.corpus import corpus_builder as cb

    fresh = repo.create_build({
        "asset_id": asset_id,
        "source_sha256": asset["sha256"],
        "source_filename": "notes.txt",
        "source_page_count": 4,
        "source_block_count": 4,
        "schema_version": cb.SCHEMA_VERSION,
        "profile_id": cb.PROFILE_VERSION,
        "manifest": {"title": "Repaginated Notes", "document_author": "Test Author"},
    })
    fresh_id = str(fresh["build_id"])
    blocks = [block for block in repo.load_blocks(asset_id) if not block.get("excluded_reason")]
    records = _construct_records(asset, blocks, page_record_boundaries(blocks))
    publishable = []
    for record, word in zip(records, ["alpha", "beta", "gamma", "delta"]):
        assert record["text"].startswith(word)
        publishable.append({
            **record,
            "accepted": True,
            "review_disposition": "accepted",
            "needs_review": False,
            "region_type": "main_text",
            "primary_text": True,
            "discourse_role": "assertion",
            "metadata_complete": True,
            "metadata_incomplete_fields": [],
            "metadata_field_status": {
                "region_type": {"status": "human_confirmed"},
                "primary_text": {"status": "human_confirmed"},
                "discourse_role": {"status": "human_confirmed"},
            },
        })
    repo.save_records(fresh_id, publishable)
    repo.save_source_units(fresh_id, repo.load_source_units(fresh_id))
    # Real validation through the canonical path, then the build is marked ready.
    validated = manager._rewrite_and_validate(fresh_id, json.loads(json.dumps(publishable)))
    assert (validated.get("validation") or {}).get("valid") is True, (
        validated.get("validation") or {}
    ).get("validation_issues")
    ready_fresh = repo.get_build(fresh_id)
    ready_fresh.update({"status": "ready", "stage": "ready", "progress": 1.0})
    repo.save_build(ready_fresh)

    strict_publication = manager.publish(fresh_id)
    assert strict_publication["review_mode"] == "reviewed"
    rows = _published_rows(repo, strict_publication["publication_id"])
    assert {str(row["record_id"]) for row in rows} == {
        str(record["record_id"]) for record in publishable
    }
    by_id = _block_rows_by_id(repo, asset_id)
    for row in rows:
        span_ids = [str(span.get("block_id")) for span in row.get("source_spans") or []]
        assert span_ids
        first_word = str(by_id[span_ids[0]]["text"]).split()[0]
        assert str(row["text"]).startswith(first_word)

    autonomous_publication = manager.publish(fresh_id, accept_unreviewed=True)
    assert autonomous_publication["publication_id"] != strict_publication["publication_id"]
    assert _published_rows(repo, autonomous_publication["publication_id"])


def _published_rows(repo, publication_id: str) -> list[dict]:
    from app.derridai_ledger import iter_jsonl_zst

    return list(iter_jsonl_zst(repo.publication_path(publication_id), rehydrate_evidence=False))
