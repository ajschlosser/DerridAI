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

"""Editorial memory resolves build locators against the pinned block-map generation.

Why: after a repagination the live block map means different text under the same
positional block IDs. If editorial memory resolved a build's locators against
the live map, reviewed exemplars would bind to the wrong source text — a
provenance corruption the R04 generation contract exists to prevent.

How: a real asset + build (pinned to generation 1), a human-confirmed record
whose locators name a generation-1 block, then a repagination (generation 2,
generation 1 preserved in the archive). Memory must resolve the exemplar from
the archive (evidence text equals the generation-1 block), and a build whose
pin cannot be proven must fall back to record excerpts with a visible warning.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

from app.config import APP_VERSION
from app.corpus import corpus_builder as cb

PARAGRAPHS = ["alpha " * 80, "beta " * 80, "gamma " * 80, "delta " * 80]
TEXT = "\n\n".join(paragraph.strip() for paragraph in PARAGRAPHS)


def _scenario(tmp_path: Path, *, pinned: bool = True, repaginate: bool = True):
    """Asset + build pinned to the live generation, with one reviewed record.

    With ``repaginate`` the asset is repaginated after the pin, and the record's
    cited block is chosen so the live (new-generation) map either misses the id
    or carries different text under it — the cases where live resolution would
    silently corrupt the exemplar's evidence.
    """
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    asset = repo.save_asset(TEXT.encode(), filename="notes.txt")
    asset_id = str(asset["asset_id"])
    build = repo.create_build({
        "asset_id": asset_id,
        "source_sha256": asset["sha256"],
        "source_filename": "notes.txt",
        "source_page_count": asset["page_count"],
        "source_block_count": asset["block_count"],
        "schema_version": cb.SCHEMA_VERSION,
        "profile_id": cb.PROFILE_VERSION,
        "profile_version": 11,
        "app_version": APP_VERSION,
        "provider": "ollama",
        "model": "old-model",
        "request": {
            "provider": "ollama", "model": "old-model",
            "provider_profile_id": "old", "enrichment_mode": "fast",
        },
        "manifest": {"title": "Notes", "document_author": "Test Author"},
    })
    build_id = str(build["build_id"])
    if not pinned:
        # A build predating pinning: no generation declared, so after any
        # repagination its locators name a map it cannot prove.
        build.pop("block_map_generation", None)
        repo.save_build(build)
    blocks_gen1 = repo.load_blocks(asset_id)
    if repaginate:
        _repaginate(repo, asset_id)
        live = {str(block.get("block_id")): block for block in repo.load_blocks(asset_id)}
        cited = next(
            block
            for block in blocks_gen1
            if str(block.get("block_id")) not in live
            or live[str(block.get("block_id"))].get("text") != block.get("text")
        )
    else:
        cited = blocks_gen1[0]
    rows = [
        {
            "record_id": "r1", "text": str(cited["text"]),
            "discourse_role": "reported_position",
            "metadata_field_status": {"discourse_role": {"status": "human_confirmed"}},
            "source_block_ids": [str(cited["block_id"])],
            "metadata_evidence": {
                "discourse_role": {
                    "block_ids": [str(cited["block_id"])], "reviewed_by": "human",
                },
            },
        },
        {"record_id": "r2", "text": "Here the alpha proposition concerning sovereignty is developed.", "metadata_field_status": {}},
    ]
    repo.save_records(build_id, rows)
    return repo, build_id, asset_id, str(cited["block_id"]), str(cited["text"])


def _repaginate(repo, asset_id: str) -> None:
    """R04's sequence: reconfirm the estimate, then repaginate at a new density."""
    repo.apply_page_estimate(asset_id, words_per_page=300, one_record_per_page=True)
    repo.apply_page_estimate(asset_id, words_per_page=80, one_record_per_page=True)


def test_editorial_memory_resolves_exemplars_against_the_pinned_generation(tmp_path: Path):
    """A repaginated asset leaves the build's exemplars bound to the archived map."""
    repo, build_id, asset_id, cited_id, cited_text = _scenario(tmp_path)

    state = repo.build_block_map_state(repo.get_build(build_id))
    assert state["pinned_generation"] == 1
    assert state["current_generation"] > 1
    assert state["proven"] is True  # the pinned generation is preserved in the archive

    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    first_word = cited_text.split()[0]
    enriched = {"record_id": "r2", "text": f"Here a {first_word} proposition concerning sovereignty is developed."}
    memory = manager._editorial_memory(build_id, enriched, exclude_record_id="r2")

    examples = (memory.get("examples") or {}).get("discourse_role") or []
    assert examples, "the human-confirmed exemplar must survive repagination"
    # The evidence is the generation-1 block as archived (prompt examples carry a
    # truncated prefix of it). Live-map resolution would either miss the block id
    # or return different text under it.
    assert any(
        item.get("evidence_bound")
        and str(item.get("evidence") or "")
        and cited_text.startswith(str(item["evidence"]))
        and list(item.get("evidence_block_ids") or []) == [cited_id]
        for item in examples
    )


def test_unproven_build_falls_back_to_excerpts_with_a_visible_warning(tmp_path: Path):
    """Without a provable pin, no exemplar binds — and the build says so."""
    repo, build_id, asset_id, _cited_id, _cited_text = _scenario(tmp_path, pinned=False)

    state = repo.build_block_map_state(repo.get_build(build_id))
    assert state["proven"] is False

    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    first_word = _cited_text.split()[0]
    enriched = {"record_id": "r2", "text": f"Here a {first_word} proposition concerning sovereignty is developed."}
    memory = manager._editorial_memory(build_id, enriched, exclude_record_id="r2")

    examples = (memory.get("examples") or {}).get("discourse_role") or []
    # The record-excerpt fallback may still offer the record's text; what must
    # never happen is a block-bound exemplar from a map the build cannot prove.
    assert not any(item.get("evidence_bound") for item in examples)
    warnings = repo.get_build(build_id).get("warnings") or []
    assert any("block-map generation" in str(warning) for warning in warnings)


def test_load_blocks_for_build_contract(tmp_path: Path):
    """The repo seam resolves proven builds and never substitutes an unprovable map."""
    repo, build_id, asset_id, cited_id, _cited_text = _scenario(tmp_path, repaginate=False)
    build = repo.get_build(build_id)

    blocks, state = repo.load_blocks_for_build(build)
    assert state["proven"] is True
    assert [block["block_id"] for block in blocks] == [
        block["block_id"] for block in repo.load_blocks(asset_id)
    ]

    narrowed, _ = repo.load_blocks_for_build(build, [cited_id])
    assert [block["block_id"] for block in narrowed] == [cited_id]

    _repaginate(repo, asset_id)
    archived, state = repo.load_blocks_for_build(repo.get_build(build_id), [cited_id])
    assert state["proven"] is True
    assert len(archived) == 1  # the pinned generation's block, from the archive

    unpinned = dict(repo.get_build(build_id))
    unpinned.pop("block_map_generation", None)
    empty, state = repo.load_blocks_for_build(unpinned)
    assert state["proven"] is False
    assert empty == []
