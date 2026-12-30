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

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app import unit_policy as up  # noqa: E402

TEXT = "Dr. Derrida wrote Of Grammatology in 1967. It was not, however, the first. Was it? Yes! See p. 32 and fig. 3.5 for details."


def test_sentences_respect_abbreviations_and_conserve_text():
    parts = up.split_sentences(TEXT)
    assert len(parts) == 5
    assert "".join(parts) == TEXT
    assert parts[0].startswith("Dr. Derrida") and parts[0].strip().endswith("1967.")


def test_lines_and_windows_conserve_text():
    text = "line one\nline two\n\nline three"
    assert "".join(up.split_lines(text)).replace("\n", "") == text.replace("\n", "")
    windows = up.split_chars(TEXT, 60)
    assert "".join(windows) == TEXT and all(len(w) <= 60 for w in windows)


@pytest.mark.parametrize("policy", [{"mode": "sentence"}, {"mode": "line"}, {"mode": "chars", "chars": 80}])
def test_apply_keeps_locators_and_conserves_text(policy):
    blocks = [
        {"block_id": "p1-b1", "page": 3, "type": "paragraph", "text": TEXT + "\nAnother line follows here.", "speaker": "X", "bbox": [0, 0, 1, 1]},
        {"block_id": "p1-b2", "page": 3, "type": "heading", "text": "Chapter I. The Beginning."},
        {"block_id": "p1-b3", "page": 3, "type": "header_footer", "text": "32", "excluded_reason": "page_number"},
    ]
    derived, remap = up.apply_unit_policy(blocks, policy)
    kids = [b for b in derived if b.get("parent_block_id") == "p1-b1"]
    assert len(kids) > 1 and all(k["page"] == 3 and k["speaker"] == "X" for k in kids)
    assert " ".join(k["text"] for k in kids).split() == blocks[0]["text"].split()
    assert [b["block_id"] for b in derived if b["block_id"] in {"p1-b2", "p1-b3"}] == ["p1-b2", "p1-b3"]
    assert remap[0] == [k["block_id"] for k in kids]


def test_default_and_paragraph_leave_blocks_alone():
    blocks = [{"block_id": "a", "page": 1, "type": "paragraph", "text": TEXT}]
    for mode in ("default", "paragraph"):
        derived, _ = up.apply_unit_policy(blocks, {"mode": mode})
        assert derived == blocks


def test_policy_validation():
    with pytest.raises(ValueError):
        up.normalize_policy({"mode": "haiku"})
    with pytest.raises(ValueError):
        up.normalize_policy({"mode": "chars", "chars": 5})
    with pytest.raises(ValueError):
        up.normalize_policy({"mode": "chars"})
    assert up.normalize_policy({"mode": "chars", "chars": "300"}) == {"mode": "chars", "chars": 300}


def test_preview_reports_counts_and_samples():
    blocks = [{"block_id": "a", "page": 1, "type": "paragraph", "text": TEXT}]
    result = up.preview(blocks, {"mode": "sentence"})
    assert result["unit_count"] == 5 and result["source_block_count"] == 1
    assert result["sample"][0]["block_id"] == "a-u001"


def test_preview_samples_from_twenty_percent_in_when_there_is_room():
    blocks = [{"block_id": f"b{i:03d}", "page": 1, "type": "paragraph", "text": f"Paragraph {i}."} for i in range(100)]
    result = up.preview(blocks, {"mode": "default"})
    assert [u["block_id"] for u in result["sample"]][0] == "b020"
    short = up.preview(blocks[:7], {"mode": "default"})
    assert short["sample"][0]["block_id"] == "b000"


def test_repository_derives_a_sentence_asset_and_keeps_the_original(tmp_path):
    from app.corpus import corpus_builder as cb

    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    text = "\n\n".join([TEXT, "Second paragraph is short. It has two sentences."])
    original = repo.save_asset(text.encode(), filename="essay.txt")
    derived = repo.derive_asset_with_units(original["asset_id"], {"mode": "sentence"})
    assert derived["asset_id"] != original["asset_id"]
    assert derived["derived_from_asset_id"] == original["asset_id"]
    assert derived["sha256"] == original["sha256"]
    blocks = repo.load_blocks(derived["asset_id"])
    assert len(blocks) == 7 and derived["block_count"] == 7
    assert " ".join(b["text"] for b in blocks).split() == text.split()
    page_ids = [i for page in derived["pages"] for i in page["block_ids"]]
    assert page_ids == [b["block_id"] for b in blocks]
    # The original is unchanged, and asking for the default again returns it.
    assert len(repo.load_blocks(original["asset_id"])) == 2
    assert repo.derive_asset_with_units(derived["asset_id"], {"mode": "default"})["asset_id"] == original["asset_id"]
    # Idempotent: the same policy yields the same asset.
    assert repo.derive_asset_with_units(original["asset_id"], {"mode": "sentence"})["asset_id"] == derived["asset_id"]


def _record_sizes(blocks, policy):
    from app.corpus.corpus_segmentation import _normalize_topology

    boundaries, _, _ = _normalize_topology(blocks, [], policy)
    cuts = {b["after_block_id"] for b in boundaries}
    sizes, current, count = [], 0, 0
    for block in blocks:
        current += len(block["text"]) + (2 if count else 0)
        count += 1
        if block["block_id"] in cuts:
            sizes.append(current)
            current = count = 0
    if count:
        sizes.append(current)
    return sizes


def test_small_records_need_small_units():
    """A 100-character target is only reachable when the units are that small.

    With whole paragraphs the segmenter can only cut between them, so each paragraph is a record far over the
    target (a unit is never cut; it used to be worse, with all of them merged into one record); dividing the source
    into sentences or windows lets it honour the target.
    """
    para = ("The trace is neither present nor absent, and it cannot be reduced to either. " * 4
            + "Hospitality names the welcome of the other before any question. " * 4).strip()
    blocks = [{"block_id": f"b{i}", "page": 1, "type": "paragraph", "text": para} for i in range(6)]
    policy = {"preferred_record_chars": 100, "record_length_tolerance": 10, "long_record_chars": 150, "absolute_record_chars": 200}
    assert _record_sizes(blocks, policy) == [len(para)] * 6
    sentences, _ = up.apply_unit_policy(blocks, {"mode": "sentence"})
    sizes = _record_sizes(sentences, policy)
    assert len(sizes) > 20 and max(sizes) <= 150
    windows, _ = up.apply_unit_policy(blocks, {"mode": "chars", "chars": 100})
    sizes = _record_sizes(windows, policy)
    assert len(sizes) > 30 and 80 <= sorted(sizes)[len(sizes) // 2] <= 110


def test_automatic_units_divide_only_paragraphs_longer_than_the_limit():
    long = "One claim is made here. Another follows it closely. A third one closes the paragraph."
    blocks = [
        {"block_id": "a", "page": 1, "type": "paragraph", "text": "Short enough."},
        {"block_id": "b", "page": 1, "type": "paragraph", "text": long},
        {"block_id": "h", "page": 1, "type": "heading", "text": long},
    ]
    out, _ = up.apply_unit_policy(blocks, {"mode": "auto", "max_chars": 60})
    assert [b["block_id"] for b in out] == ["a", "b-u001", "b-u002", "b-u003", "h"]
    assert "".join(b["text"] + " " for b in out[1:4]).split() == long.split()
    with pytest.raises(ValueError):
        up.normalize_policy({"mode": "auto"})


def test_a_build_on_extracted_units_gets_automatic_units_but_a_chosen_policy_is_kept(tmp_path, monkeypatch):
    """Record size is authoritative: paragraphs too long for the requested records are divided when the build starts.

    Why: records are made of whole units, so with paragraph units a 250-character build could only produce
    paragraph-sized records. A source still on its extracted units is divided automatically (the original is kept and
    named); a unit policy the reviewer chose explicitly is respected.
    """
    from app.corpus import corpus_builder as cb

    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    long = " ".join(f"Sentence number {n} makes one small claim about hospitality." for n in range(12))
    original = repo.save_asset(("Short opening.\n\n" + long).encode(), filename="essay.txt")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    monkeypatch.setattr(manager._executor, "submit", lambda *args, **kwargs: None)
    sizing = {"preferred_record_chars": 150, "record_length_tolerance": 30, "long_record_chars": 300, "absolute_record_chars": 550}

    build = manager.create({"asset_id": original["asset_id"], "provider": "ollama", "model": "m", "record_sizing": sizing})
    assert build["asset_id"] != original["asset_id"]
    assert build["automatic_units"]["source_asset_id"] == original["asset_id"]
    assert build["automatic_units"]["max_chars"] == 300
    assert build["request"]["asset_id"] == build["asset_id"]
    assert max(len(b["text"]) for b in repo.load_blocks(build["asset_id"])) <= 300

    chosen = repo.derive_asset_with_units(original["asset_id"], {"mode": "paragraph"})
    kept = manager.create({"asset_id": chosen["asset_id"], "provider": "ollama", "model": "m", "record_sizing": sizing})
    assert kept["asset_id"] == chosen["asset_id"] and not kept.get("automatic_units")
