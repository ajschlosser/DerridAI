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

"""Multi-pass metadata enrichment: conflict rules, learning, and safe concurrency.

Why: enrichment passes may be chained while a reviewer keeps working. Human
edits must never be lost, disagreements must be decided only when the model is
confident, and what reviewers teach one pass must reach the next.
How: `resolve_conflict`, `learn_from_review`, and `learn_from_pass` are pure; the manager tests
stub `_enrich_record` (no provider) and run the worker inline.
"""

from __future__ import annotations

import json
import sys
import threading
import types
from pathlib import Path
from typing import Any

import pytest

try:
    import chromadb  # type: ignore  # noqa: F401
except ModuleNotFoundError:
    sys.modules["chromadb"] = types.SimpleNamespace()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))
from app import enrichment_cycles as ec
from app.config import APP_VERSION
from app.corpus import corpus_builder as cb
from app.corpus.corpus_review_mutations import requeue_record_metadata


def test_enrichment_scope_can_target_explicit_records() -> None:
    rows = [
        {"record_id": "r1", "review_disposition": "pending"},
        {"record_id": "r2", "review_disposition": "accepted"},
        {"record_id": "r3", "review_disposition": "pending"},
    ]
    assert cb._enrichment_pass_indices(rows, "all", ["r2", "r3"]) == [1, 2]


def test_trash_quality_ratio_is_deterministic() -> None:
    rows = [
        {"record_id": "good", "text": "A sufficiently legible scholarly passage with normal words."},
        {"record_id": "bad", "text": "\ufffd\ufffd\nx\nx"},
    ]
    report = cb._trash_quality_report(rows)
    assert report["deterministic"] is True
    assert report["trash_record_count"] == 1
    assert report["exceeds_threshold"] is True


def test_trash_quality_counts_high_text_noise() -> None:
    rows = [
        {"record_id": "good", "text": "A sufficiently legible scholarly passage with normal words.",
         "text_noise": {"score": 8, "threshold": 45, "unusable": False}},
        {"record_id": "ocr", "text": "enough letters here to skip sparse-text heuristics on this row",
         "text_noise": {"score": 72, "threshold": 45, "unusable": True}},
    ]
    report = cb._trash_quality_report(rows)
    assert report["trash_record_count"] == 1
    assert "high_text_noise" in report["records"][0]["reasons"]
    assert report["median_noise"] == 40.0
    assert report["noise_unusable_threshold"] == 45


def test_trash_quality_survives_malformed_noise_threshold() -> None:
    """A non-numeric persisted threshold falls back to the default instead of crashing.

    The score parse already guards TypeError/ValueError and
    threshold_from_records guards the same way; the report must not raise on a
    corrupted text_noise dict.
    """
    rows = [
        {"record_id": "good", "text": "A sufficiently legible scholarly passage with normal words."},
        {"record_id": "noisy", "text": "enough letters here to skip sparse-text heuristics on this row",
         "text_noise": {"score": 80, "threshold": "corrupted"}},
    ]
    report = cb._trash_quality_report(rows)
    assert report["trash_record_count"] == 1
    assert "high_text_noise" in report["records"][0]["reasons"]



class InlineExecutor:
    """Runs submitted work immediately so worker behavior is deterministic."""

    def submit(self, fn, *args, **kwargs):
        fn(*args, **kwargs)


def make_manager(tmp_path: Path, rows: list[dict], *, real_validation: bool = False):
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    asset_id = "a"
    if real_validation:
        import fitz

        doc = fitz.open()
        doc.new_page().insert_text((72, 72), "A short source page.")
        asset_id = repo.save_asset(doc.tobytes(), filename="t.pdf", ocr_mode="off")["asset_id"]
    build = repo.create_build({
        "asset_id": asset_id, "source_sha256": "x", "source_filename": "x.pdf", "source_page_count": 1,
        "source_block_count": len(rows), "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION,
        "profile_version": 11, "app_version": APP_VERSION, "provider": "ollama", "model": "m",
        "request": {"provider": "ollama", "model": "m"}, "manifest": {"title": "Book"},
    })
    build["status"], build["stage"] = "awaiting_review", "review"
    repo.save_build(build)
    for i, row in enumerate(rows, 1):
        row.setdefault("record_id", f"r{i}")
        row.setdefault("text", f"record {i}")
        row.setdefault("metadata_field_status", {})
    repo.save_records(build["build_id"], rows)
    manager = cb.PdfCorpusBuildManager(repo)
    manager._executor = InlineExecutor()
    manager._validate_execution_budget = lambda request: None
    if not real_validation:
        # Whole-build validation needs the real source asset; it is not under test here.
        manager._reconcile_and_validate = lambda build_id: repo.get_build(build_id)
    return manager, repo, build["build_id"]


def proposal(record: dict, **fields) -> dict:
    """What a pass returns: the record with new values and per-field confidence."""
    out = dict(record)
    status = dict(out.get("metadata_field_status") or {})
    for field, (value, confidence) in fields.items():
        out[field] = value
        status[field] = {"status": "model_inferred", "method": "llm", "confidence": confidence}
    out["metadata_field_status"] = status
    return out


def test_resolve_conflict_decides_only_when_confidence_separates():
    """Human wins; a confident, clearly better proposal replaces; ties keep both."""
    human = {"status": "human_confirmed", "confidence": 0.2}
    assert ec.resolve_conflict(human, {"confidence": 0.99}) == "keep_existing"
    weak_old = {"status": "model_inferred", "confidence": 0.6}
    assert ec.resolve_conflict(weak_old, {"confidence": 0.9}) == "replace"
    assert ec.resolve_conflict({"status": "model_inferred", "confidence": 0.85}, {"confidence": 0.8}) == "keep_both"
    assert ec.resolve_conflict({"status": "model_inferred", "confidence": 0.9}, {"confidence": 0.5}) == "keep_existing"
    assert ec.resolve_conflict(weak_old, {"confidence": None}) == "keep_both"
    assert ec.resolve_conflict({"status": "unresolved"}, {"confidence": 0.8}) == "replace"


def test_learn_from_review_counts_only_reviewer_decisions():
    """Accepted/rejected tallies come from human-resolved disputes and additions."""
    rows = [
        {"record_id": "a", "stance": "critical", "metadata_disputes": [{"field": "stance", "existing": "neutral", "proposed": "critical"}],
         "metadata_field_status": {"stance": {"status": "human_confirmed"}}},
        {"record_id": "b", "stance": "neutral", "metadata_disputes": [{"field": "stance", "existing": "neutral", "proposed": "critical"}],
         "metadata_field_status": {"stance": {"status": "human_override"}}},
        {"record_id": "c", "stance": "x", "metadata_disputes": [{"field": "stance", "existing": "y", "proposed": "x"}],
         "metadata_field_status": {"stance": {"status": "unresolved"}}},
    ]
    learned = ec.learn_from_review(rows)
    assert learned["field_stats"] == {"stance": {"accepted": 1, "rejected": 1}}
    assert learned["rejected_examples"]["stance"] == [{"record_id": "b", "rejected_value": "critical", "chosen_value": "neutral"}]


def test_learn_from_pass_uses_unreviewed_inferences_and_defers_to_reviewers():
    """A later pass can learn from the last one before any reviewer has judged those fields."""
    rows = [
        {"record_id": "rec-a", "discourse_role": "analysis", "speaker": "Derrida",
         "metadata_field_status": {
             "discourse_role": {"status": "model_inferred", "confidence": 0.9},
             "speaker": {"status": "model_inferred", "confidence": 0.88},
         }},
        {"record_id": "rec-b", "discourse_role": "analysis", "speaker": "Derrida",
         "metadata_field_status": {
             "discourse_role": {"status": "model_inferred", "confidence": 0.8},
             "speaker": {"status": "model_inferred", "confidence": 0.91},
         }},
        {"record_id": "rec-c", "discourse_role": "commentary", "stance": "critical",
         "metadata_field_status": {
             "discourse_role": {"status": "model_inferred", "confidence": 0.4},
             "stance": {"status": "human_confirmed"},
         },
         "metadata_disputes": [{"field": "stance", "existing": "neutral", "proposed": "critical"}]},
        {"record_id": "rec-d", "metadata_disputes": [{"field": "region_type", "existing": "main_text", "proposed": "note"}]},
    ]
    learned = ec.learn_from_pass(rows)
    assert learned["field_stats"] == {"stance": {"accepted": 1, "rejected": 0}}
    assert "stance" not in learned["prior_pass"]["inferred_conventions"]
    assert learned["prior_pass"]["inferred_conventions"]["discourse_role"]["value"] == "analysis"
    assert learned["prior_pass"]["inferred_conventions"]["discourse_role"]["records"] == 2
    assert learned["prior_pass"]["inferred_conventions"]["speaker"]["value"] == "Derrida"
    assert learned["prior_pass"]["disputed_fields"]["region_type"] == 1
    assert "commentary" != learned["prior_pass"]["inferred_conventions"]["discourse_role"]["value"]
    blocked = rows + [{
        "record_id": "e", "discourse_role": "reported_position",
        "metadata_field_status": {"discourse_role": {"status": "human_confirmed"}},
    }]
    assert "discourse_role" not in ec.learn_from_pass(blocked)["prior_pass"]["inferred_conventions"]


def _pass_learning_rows():
    """Rows exercising every input learn_from_pass reads, in legacy shape."""
    return [
        {"record_id": "r1", "text": "First passage.", "language": "en",
         "discourse_role": "analysis", "stance": "critical",
         "metadata_field_status": {
             "discourse_role": {"status": "model_inferred", "method": "llm", "confidence": 0.9},
             "stance": {"status": "model_inferred", "method": "llm", "confidence": 0.8},
         }},
        {"record_id": "r2", "text": "Second passage.",
         "discourse_role": "analysis", "speaker": "Derrida",
         "metadata_field_status": {
             "discourse_role": {"status": "model_inferred", "method": "llm", "confidence": 0.7},
             "speaker": {"status": "model_inferred", "method": "llm", "confidence": 0.95},
         }},
        {"record_id": "r3", "text": "Third passage.",
         "stance": "neutral", "position_holder": "Derrida",
         "metadata_field_status": {
             "stance": {"status": "human_confirmed", "method": "human_review"},
             "position_holder": {"status": "human_confirmed", "method": "human_review"},
         },
         "llm_rejections": [{"field": "region_type", "rejected_value": "note", "chosen_value": "main_text"}],
         "metadata_disputes": [{"field": "position_holder", "existing": "n/a", "proposed": "Derrida"}],
         "metadata_enrichment_history": [{"added_fields": ["region_type"]}],
         },
        {"record_id": "r4", "text": "Fourth passage.", "discourse_role": "commentary",
         "metadata_field_status": {"discourse_role": {"status": "model_inferred", "method": "llm", "confidence": 0.5}}},
    ]


def test_cached_pass_learning_matches_direct_for_every_exclusion():
    """The cached fold is output-identical to a direct pass for any excluded Record.

    Exclusion is how a task keeps its own decisions out of its own prompt context,
    so every subset must agree, not just the full corpus.
    """
    rows = _pass_learning_rows()
    full = ec.learn_from_pass([dict(row) for row in rows])
    # The fixture must exercise the paths being compared, or this test is vacuous.
    assert full["field_stats"]["position_holder"] == {"accepted": 1, "rejected": 0}
    assert full["rejected_examples"]["region_type"][0]["record_id"] == "r3"
    discourse = full["prior_pass"]["inferred_conventions"]["discourse_role"]
    assert (discourse["value"], discourse["records"]) == ("analysis", 2)
    assert abs(discourse["mean_confidence"] - 0.8) < 1e-9
    assert full["prior_pass"]["disputed_fields"] == {"position_holder": 1}

    cache = ec.PassLearningContributionCache()
    for excluded in [""] + [row["record_id"] for row in rows]:
        subset = [dict(row) for row in rows if not excluded or row["record_id"] != excluded]
        assert ec.cached_pass_learning(subset, cache=cache, context_key="ctx") == ec.learn_from_pass(
            [dict(row) for row in subset]
        )


def test_a_record_never_teaches_its_own_prompt_via_pass_learning():
    rows = _pass_learning_rows()
    cache = ec.PassLearningContributionCache()
    for row in rows:
        subset = [dict(other) for other in rows if other["record_id"] != row["record_id"]]
        learned = ec.cached_pass_learning(subset, cache=cache, context_key="ctx")
        for examples in (learned.get("rejected_examples") or {}).values():
            assert all(example["record_id"] != row["record_id"] for example in examples)


def test_pass_learning_record_fingerprint_tracks_consumed_state_only():
    base = {
        "record_id": "r1", "text": "A passage.", "language": "en", "record_revision": 1,
        "stance": "critical", "metadata_field_status": {}, "field_assertions": {},
        "current_field_assertions": {},
    }
    fingerprint = ec.pass_learning_record_fingerprint(base)
    mutations = [
        lambda row: row.update(text="A different passage."),
        lambda row: row.update(stance="neutral"),
        lambda row: row.update(record_revision=2),
        lambda row: row.update(language="fr"),
        lambda row: row.update(document_intelligence={"record_text_sha256": "abc", "entities": []}),
        lambda row: row["metadata_field_status"].update(stance={"status": "human_confirmed"}),
        lambda row: row.update(field_assertions={"derridai.stance": [{"assertion_id": "a1"}]}),
        lambda row: row.update(llm_rejections=[{"field": "x"}]),
        lambda row: row.update(metadata_disputes=[{"field": "x"}]),
        lambda row: row.update(metadata_decisions=[{"field": "x"}]),
        lambda row: row.update(metadata_enrichment_history=[{"added_fields": ["x"]}]),
    ]
    for mutate in mutations:
        row = json.loads(json.dumps(base))
        mutate(row)
        assert ec.pass_learning_record_fingerprint(row) != fingerprint
    # Heavy keys pass learning never reads must not invalidate a contribution.
    for key, value in [
        ("nlp_candidates", {"terms": [{"text": "y"}]}),
        ("source_extracted_text", "raw extraction"),
        ("source_spans", [{"start": 0}]),
        ("editorial_memory_used", {"convention_fields": ["stance"]}),
        ("metadata_execution_ledger", {"events": [1]}),
        ("text_touchup_proposal", {"proposals": []}),
    ]:
        row = json.loads(json.dumps(base))
        row[key] = value
        assert ec.pass_learning_record_fingerprint(row) == fingerprint


def test_cached_pass_learning_invalidates_changed_records_only():
    rows = _pass_learning_rows()
    cache = ec.PassLearningContributionCache()
    warm = ec.cached_pass_learning([dict(row) for row in rows], cache=cache, context_key="ctx")
    assert len(cache) == len(rows)
    assert warm["prior_pass"]["inferred_conventions"]["discourse_role"]["value"] == "analysis"

    changed = [dict(row) for row in rows]
    changed[1]["discourse_role"] = "reported_position"
    changed[1]["metadata_field_status"] = {
        "discourse_role": {"status": "model_inferred", "method": "llm", "confidence": 0.99}
    }
    noisy = [dict(row) for row in changed]
    noisy[2]["nlp_candidates"] = {"terms": [{"text": "unrelated"}]}
    noisy[2]["editorial_memory_used"] = {"convention_fields": ["stance"]}
    noisy[3]["text"] = "A completely rewritten fourth passage."
    out = ec.cached_pass_learning(noisy, cache=cache, context_key="ctx")
    # The changed values propagate; unread heavy-key noise does not invalidate.
    assert "discourse_role" not in out["prior_pass"]["inferred_conventions"]
    assert out == ec.learn_from_pass([dict(row) for row in noisy])
    assert len(cache) == len(rows) + 2  # r2 and r4 re-fingerprinted; r1 and r3 reused


def test_gold_records_skip_tallies_but_still_judge_and_infer():
    gold_ids = [rid for rid in (f"gold-{i}" for i in range(1024)) if ec.is_gold(rid)][:2]
    assert len(gold_ids) == 2
    base = _pass_learning_rows()
    gold_a = {**base[0], "record_id": gold_ids[0]}
    gold_a["metadata_field_status"] = {
        "discourse_role": {"status": "model_inferred", "method": "llm", "confidence": 0.9},
        "stance": {"status": "human_confirmed", "method": "human_review"},
    }
    gold_b = {**base[1], "record_id": gold_ids[1]}
    gold_b["metadata_field_status"] = {
        "discourse_role": {"status": "model_inferred", "method": "llm", "confidence": 0.7},
        "stance": {"status": "model_inferred", "method": "llm", "confidence": 0.9},
    }
    rows = [gold_a, gold_b, base[3]]
    learned = ec.learn_from_pass([dict(row) for row in rows])
    # Gold Records never enter reviewer tallies...
    assert learned["field_stats"] == {}
    # ...but their inferences still count, and their human decisions still judge.
    conventions = learned["prior_pass"]["inferred_conventions"]
    assert conventions["discourse_role"]["records"] == 2
    assert "stance" not in conventions  # judged by gold_a's human_confirmed stance


def test_contribution_cache_evicts_beyond_its_bound():
    rows = _pass_learning_rows()
    cache = ec.PassLearningContributionCache(max_entries=2)
    ec.cached_pass_learning([dict(row) for row in rows[:2]], cache=cache, context_key="ctx")
    assert len(cache) == 2
    first = ec.pass_learning_record_fingerprint(rows[0])
    ec.cached_pass_learning([dict(row) for row in rows[2:]], cache=cache, context_key="ctx")
    assert len(cache) == 2
    assert cache.get("ctx", first) is None


def test_concurrent_cached_pass_learning_is_consistent():
    rows = _pass_learning_rows()
    cache = ec.PassLearningContributionCache()
    expected = ec.learn_from_pass([dict(row) for row in rows])
    results: list[dict[str, Any]] = []
    results_lock = threading.Lock()

    def work():
        local: list[dict[str, Any]] = []
        for _ in range(8):
            local.append(ec.cached_pass_learning([dict(row) for row in rows], cache=cache, context_key="ctx"))
        with results_lock:
            results.extend(local)

    threads = [threading.Thread(target=work) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == 48
    assert all(result == expected for result in results)


def test_rejected_example_cap_keeps_global_scan_order():
    """The four-example cap must pick the first four in global scan order.

    Per-record capping inside the contribution plus the fold's cap only agrees
    with the aggregate's single global cap when each record's list is a prefix of
    its global subsequence. A future fold "cleanup" that reorders contributions
    or caps in one place only must not silently change prompt content.
    """
    def rejection(value: str) -> dict:
        return {"field": "stance", "rejected_value": value}

    count_patterns = [
        [6, 3], [3, 6], [1, 1, 1, 1, 1, 1], [4, 4], [5], [0, 7],
        [7, 0], [2, 2, 2], [10], [4, 1, 4], [1, 4, 1], [6, 6],
    ]
    for counts in count_patterns:
        records: list[dict[str, Any]] = []
        cursor = 0
        for index, count in enumerate(counts):
            records.append({
                "record_id": f"r{index}",
                "text": f"t{index}",
                "llm_rejections": [rejection(f"v{cursor + offset}") for offset in range(count)],
            })
            cursor += count
        direct = ec.learn_from_pass([dict(row) for row in records])
        cached = ec.cached_pass_learning(
            [dict(row) for row in records],
            cache=ec.PassLearningContributionCache(),
            context_key=f"cap-{counts}",
        )
        assert cached == direct
        examples = direct["rejected_examples"]["stance"]
        # Values are numbered in global scan order, so the kept four are v0..v3
        # for every pattern (all totals are >= 4).
        assert [example["rejected_value"] for example in examples] == ["v0", "v1", "v2", "v3"]


def test_best_value_tie_breaks_and_field_sort_order():
    """Tied buckets pick the first-inserted value; tied fields keep insertion order.

    ``max`` returns the first maximum and the field sort is stable, so dict
    insertion order (row order x per-record contribution order) decides prompt
    content. These are the most refactor-sensitive equivalences in the fold.
    """
    rows = [
        {"record_id": f"a{index}", "text": "t", "stance": value,
         "metadata_field_status": {"stance": {"status": "model_inferred", "confidence": 0.9}}}
        for index, value in enumerate(["alpha", "beta", "alpha", "beta"])
    ]
    direct = ec.learn_from_pass([dict(row) for row in rows])
    cached = ec.cached_pass_learning(
        [dict(row) for row in rows],
        cache=ec.PassLearningContributionCache(),
        context_key="tie-values",
    )
    assert cached == direct
    stance = direct["prior_pass"]["inferred_conventions"]["stance"]
    assert stance["value"] == "alpha"  # first-inserted wins the (2, 2) tie
    assert stance["records"] == 2

    tied_rows = [
        {"record_id": f"b{index}", "text": "t", "stance": "same", "speaker": "same",
         "metadata_field_status": {
             "stance": {"status": "model_inferred", "confidence": 0.8},
             "speaker": {"status": "model_inferred", "confidence": 0.8}}}
        for index in range(2)
    ]
    direct_tied = ec.learn_from_pass([dict(row) for row in tied_rows])
    cached_tied = ec.cached_pass_learning(
        [dict(row) for row in tied_rows],
        cache=ec.PassLearningContributionCache(),
        context_key="tie-fields",
    )
    assert cached_tied == direct_tied
    # PASS_LEARNING_FIELDS order (speaker before stance) drives insertion order;
    # the stable field sort must preserve it on equal record counts.
    assert list(direct_tied["prior_pass"]["inferred_conventions"]) == ["speaker", "stance"]


def test_mutating_cached_output_cannot_corrupt_later_hits():
    """The fold copies examples; a consumer's in-place edits stay local."""
    rows = _pass_learning_rows()
    cache = ec.PassLearningContributionCache()
    first = ec.cached_pass_learning([dict(row) for row in rows], cache=cache, context_key="mutate")
    assert first["rejected_examples"], "fixture must carry a rejected example"
    for examples in first["rejected_examples"].values():
        for example in examples:
            example["rejected_value"] = "MUTATED"
    second = ec.cached_pass_learning([dict(row) for row in rows], cache=cache, context_key="mutate")
    assert second == ec.learn_from_pass([dict(row) for row in rows])


def test_fingerprint_memo_reuses_unchanged_records_and_recomputes_written_ones(monkeypatch):
    """The memo skips fingerprint work only when the write token proves nothing changed.

    An enrichment task fingerprints every Record it folds; across a book-length
    build that is quadratic even when every contribution is cached. The write
    token is the change signal: equal means no committed write since the entry,
    so the fingerprint is reused; changed means exactly that Record recomputes.
    """
    rows = _pass_learning_rows()
    computed: list[str] = []
    original = ec.pass_learning_record_fingerprint

    def counting(record):
        computed.append(str(record.get("record_id")))
        return original(record)

    monkeypatch.setattr(ec, "pass_learning_record_fingerprint", counting)
    memo = ec.RecordFingerprintMemo()
    tokens = {row["record_id"]: 3 for row in rows}

    first = ec.cached_pass_learning(
        [dict(row) for row in rows], cache=ec.PassLearningContributionCache(),
        context_key="memo", fingerprint_memo=memo,
        write_tokens=tokens, write_tokens_after=tokens,
    )
    assert computed == ["r1", "r2", "r3", "r4"]
    assert len(memo) == 4

    computed.clear()
    second = ec.cached_pass_learning(
        [dict(row) for row in rows], cache=ec.PassLearningContributionCache(),
        context_key="memo", fingerprint_memo=memo,
        write_tokens=tokens, write_tokens_after=tokens,
    )
    assert computed == []  # unchanged Records: no fingerprint work at all
    assert second == first

    tokens["r2"] = 4  # a committed write to exactly one Record
    computed.clear()
    third = ec.cached_pass_learning(
        [dict(row) for row in rows], cache=ec.PassLearningContributionCache(),
        context_key="memo", fingerprint_memo=memo,
        write_tokens=tokens, write_tokens_after=tokens,
    )
    assert computed == ["r2"]
    assert third == first  # same content: the same aggregate


def test_fingerprint_memo_never_hits_or_stores_across_an_unstable_window(monkeypatch):
    """A write landing between the two token snapshots voids the whole window.

    The loaded row's true counter is ambiguous between the snapshots, so the
    task recomputes and stores nothing: an entry whose token still matches
    the stale pre-write snapshot is not reused for post-write content, and a
    fingerprint computed from ambiguous content can never enter the memo.
    """
    rows = _pass_learning_rows()
    computed: list[str] = []
    original = ec.pass_learning_record_fingerprint

    def counting(record):
        computed.append(str(record.get("record_id")))
        return original(record)

    monkeypatch.setattr(ec, "pass_learning_record_fingerprint", counting)
    memo = ec.RecordFingerprintMemo()
    stable = {row["record_id"]: 3 for row in rows}
    ec.cached_pass_learning(
        [dict(row) for row in rows], cache=ec.PassLearningContributionCache(),
        context_key="unstable", fingerprint_memo=memo,
        write_tokens=stable, write_tokens_after=stable,
    )
    assert len(memo) == 4
    computed.clear()

    # r2 was written between the snapshots: token 3 before, 4 after.
    after = dict(stable)
    after["r2"] = 4
    ec.cached_pass_learning(
        [dict(row) for row in rows], cache=ec.PassLearningContributionCache(),
        context_key="unstable", fingerprint_memo=memo,
        write_tokens=stable, write_tokens_after=after,
    )
    # r2 recomputes even though its memo entry still matches the pre-write
    # snapshot, and nothing new is stored for it.
    assert computed == ["r2"]
    assert memo.get("r2", 4) is None
    assert memo.get("r2", 3) is not None  # the stable entry survives intact
    assert len(memo) == 4


def test_fingerprint_memo_requires_both_token_snapshots(monkeypatch):
    """A caller passing only one snapshot gets no memo behavior at all.

    The two-snapshot window is the safety condition; a single snapshot
    cannot prove the loaded row matches its token, so the memo stays out of
    the way entirely instead of half-guarding.
    """
    rows = _pass_learning_rows()
    computed: list[str] = []
    original = ec.pass_learning_record_fingerprint

    def counting(record):
        computed.append(str(record.get("record_id")))
        return original(record)

    monkeypatch.setattr(ec, "pass_learning_record_fingerprint", counting)
    memo = ec.RecordFingerprintMemo()
    tokens = {row["record_id"]: 3 for row in rows}
    ec.cached_pass_learning(
        [dict(row) for row in rows], cache=ec.PassLearningContributionCache(),
        context_key="single", fingerprint_memo=memo, write_tokens=tokens,
    )
    assert computed == ["r1", "r2", "r3", "r4"]
    assert len(memo) == 0


def test_cached_pass_learning_with_memo_matches_direct_for_every_exclusion():
    """Memoized fingerprints keep the aggregate identical to the direct pass."""
    rows = _pass_learning_rows()
    cache = ec.PassLearningContributionCache()
    memo = ec.RecordFingerprintMemo()
    tokens = {row["record_id"]: 7 for row in rows}
    for excluded in [""] + [row["record_id"] for row in rows]:
        subset = [dict(row) for row in rows if not excluded or row["record_id"] != excluded]
        subset_tokens = {row["record_id"]: tokens[row["record_id"]] for row in subset}
        assert ec.cached_pass_learning(
            subset, cache=cache, context_key="memo-oracle",
            fingerprint_memo=memo, write_tokens=subset_tokens,
        ) == ec.learn_from_pass([dict(row) for row in subset])
    # A Record missing from the token snapshot falls back to computing.
    partial = {rid: tok for rid, tok in tokens.items() if rid != "r3"}
    assert ec.cached_pass_learning(
        [dict(row) for row in rows], cache=ec.PassLearningContributionCache(),
        context_key="memo-oracle", fingerprint_memo=memo, write_tokens=partial,
    ) == ec.learn_from_pass([dict(row) for row in rows])


def test_fingerprint_memo_bounds_its_entries_and_never_matches_a_stale_token():
    memo = ec.RecordFingerprintMemo(max_entries=2)
    memo.put("a", 1, "fa")
    memo.put("b", 1, "fb")
    assert memo.get("a", 1) == "fa"
    memo.put("c", 1, "fc")  # the least recently used entry goes
    assert memo.get("b", 1) is None
    assert memo.get("a", 1) == "fa"
    assert memo.get("c", 1) == "fc"
    # A changed token never returns an entry, even when the id matches.
    memo.put("d", 5, "fd")
    assert memo.get("d", 6) is None
    assert memo.get("d", 5) == "fd"
    assert len(memo) <= 2


def test_global_store_promotes_only_generalizable_conventions_seen_in_several_builds(tmp_path: Path):
    """Names stay local; a role convention needs two builds with two confirmations each."""
    store = ec.GlobalLearningStore(tmp_path / "g.json")
    role = {"value": "analysis", "confirmed_records": 3}
    store.observe("b1", {"discourse_role": role, "speaker": {"value": "Derrida", "confirmed_records": 9}})
    assert store.conventions() == {}
    store.observe("b2", {"discourse_role": {"value": "analysis", "confirmed_records": 2}})
    promoted = store.conventions()
    assert promoted == {"discourse_role": {"value": "analysis", "confirmed_records": 5, "scope": "global"}}
    assert "speaker" not in promoted
    assert store.conventions(exclude_build_id="b2") == {}


def test_record_wall_clock_event_is_emitted_after_durable_merge(
    tmp_path: Path,
    monkeypatch,
):
    manager, repo, build_id = make_manager(tmp_path, [{"record_id": "timed"}])
    observed_persisted_values: list[str] = []
    original_append = manager._ledger.append

    def fake_enrich(record, manifest, request, **kwargs):
        return proposal(record, stance=("critical", 0.9))

    def observing_append(kind, **kwargs):
        if kind == "record_run":
            stored = repo.get_record(build_id, str(kwargs.get("record_id") or ""))
            observed_persisted_values.append(str(stored.get("stance") or ""))
        return original_append(kind, **kwargs)

    manager._enrich_record = fake_enrich
    monkeypatch.setattr(manager._ledger, "append", observing_append)
    manager.rerun_metadata_enrichment(
        build_id,
        {
            "families": ["discourse"],
            "scope": "all",
            "model": "m",
            "provider": "ollama",
        },
    )

    rows = [
        row
        for row in manager._ledger.events()
        if row.get("kind") == "record_run"
        and row.get("record_id") == "timed"
    ]
    assert len(rows) == 1
    assert rows[0]["elapsed_ms"] >= 0
    assert rows[0]["outcome"] == "enriched"
    assert rows[0]["families"] == ["discourse"]
    assert observed_persisted_values == ["critical"]


def test_review_stays_editable_while_a_pass_runs(tmp_path: Path):
    manager, repo, build_id = make_manager(tmp_path, [{}])
    build = repo.get_build(build_id)
    build.update(status="running", stage="metadata_enrichment_rerun")
    repo.save_build(build)
    assert manager._assert_human_review_available(build_id)["stage"] == "metadata_enrichment_rerun"


def test_pass_preserves_edits_made_while_it_runs(tmp_path: Path):
    """A reviewer edit to another record during the pass survives the pass's writes."""
    manager, repo, build_id = make_manager(tmp_path, [{}, {}])

    def fake_enrich(record, manifest, request, **kwargs):
        if record["record_id"] == "r1":
            live = repo.load_records(build_id)
            live[1]["speaker"] = "typed by human"
            live[1]["metadata_field_status"]["speaker"] = {"status": "human_override"}
            repo.save_records(build_id, live)
        return proposal(record, stance=("critical", 0.9))

    manager._enrich_record = fake_enrich
    manager.rerun_metadata_enrichment(build_id, {"families": ["discourse"], "scope": "all"})
    rows = {row["record_id"]: row for row in repo.load_records(build_id)}
    assert rows["r2"]["speaker"] == "typed by human"
    assert rows["r2"]["metadata_field_status"]["speaker"]["status"] == "human_override"
    assert rows["r1"]["stance"] == "critical"
    assert repo.get_build(build_id)["status"] == "awaiting_review"


def test_protected_and_agreement_feedback_is_retained_without_reopening(tmp_path: Path):
    """Human-owned disagreement and model agreement are informational only."""
    manager, repo, build_id = make_manager(tmp_path, [{
        "review_disposition": "accepted",
        "accepted": True,
        "speaker": "Jacques Derrida",
        "stance": "critical",
        "metadata_field_status": {
            "speaker": {"status": "human_confirmed"},
            "stance": {"status": "model_inferred", "method": "llm", "confidence": 0.8},
        },
    }])
    manager._enrich_record = lambda record, manifest, request, **kw: proposal(
        record, speaker=("Another author", 0.92), stance=("critical", 0.91),
    )
    manager.rerun_metadata_enrichment(build_id, {"families": ["discourse"], "scope": "all", "model": "test-model"})
    current = repo.load_records(build_id)[0]
    events = current["metadata_enrichment_history"][-1]["informational"]
    assert current["speaker"] == "Jacques Derrida"
    assert current["review_disposition"] == "accepted"
    assert not current.get("needs_review")
    assert {event["kind"] for event in events} == {"protected_suggestion", "agreement"}
    assert repo.get_build(build_id)["metadata_operation"]["records_reopened"] == 0


def test_boundary_mutation_only_requeues_records_that_have_started_enrichment():
    queued = {
        "metadata_enrichment_state": "queued",
        "metadata_stage_status": {"discourse": "queued", "quotation": "queued", "indexing": "queued"},
    }
    completed = {
        "metadata_enrichment_state": "complete",
        "metadata_enrichment_finished": True,
        "metadata_stage_status": {"discourse": "complete", "quotation": "skipped", "indexing": "skipped"},
    }
    assert requeue_record_metadata(queued, "changed") is False
    assert "metadata_requeue_requested" not in queued
    assert requeue_record_metadata(completed, "changed") is True
    assert completed["metadata_requeue_requested"] is True


def test_chain_replaces_confidently_keeps_both_when_unsure_and_stops_when_converged(tmp_path: Path):
    """Pass 1 decides confident conflicts; pass 2 sees nothing new and ends the chain."""
    rows = [
        {"stance": "neutral", "review_disposition": "accepted", "accepted": True, "metadata_field_status": {"stance": {"status": "model_inferred", "confidence": 0.5}}},
        {"stance": "neutral", "review_disposition": "accepted", "accepted": True, "metadata_field_status": {"stance": {"status": "model_inferred", "confidence": 0.8}}},
        {"stance": "neutral", "metadata_field_status": {"stance": {"status": "human_confirmed"}}},
    ]
    manager, repo, build_id = make_manager(tmp_path, rows)
    confidences = {"r1": 0.9, "r2": 0.82, "r3": 0.99}
    manager._enrich_record = lambda record, manifest, request, **kw: proposal(record, stance=("critical", confidences[record["record_id"]]))
    manager.rerun_metadata_enrichment(build_id, {"families": ["discourse"], "scope": "all", "passes": 5})
    by_id = {row["record_id"]: row for row in repo.load_records(build_id)}
    assert by_id["r1"]["stance"] == "critical"
    assert by_id["r2"]["stance"] == "neutral" and len(by_id["r2"]["metadata_disputes"]) == 1
    assert by_id["r3"]["stance"] == "neutral" and not by_id["r3"].get("metadata_disputes")
    op = repo.get_build(build_id)["metadata_operation"]
    assert op["passes_completed"] == 2 and op["converged"] is True
    assert op["state"] == "completed", op.get("error")
    assert op["records_reopened"] == 2


def test_review_action_during_a_pass_does_not_end_the_running_state(tmp_path: Path):
    """Every review action revalidates the build; that must not flip a running pass to review.

    Why: found in a live run. The build went to awaiting_review at the reviewer's first
    edit, so the UI lost the run and a second pass could start alongside the first.
    """
    manager, repo, build_id = make_manager(tmp_path, [{}, {}], real_validation=True)
    seen: dict = {}

    def fake_enrich(record, manifest, request, **kwargs):
        if record["record_id"] == "r1" and not seen:
            manager.metadata_decision(build_id, "r2", "stance", "chosen by reviewer")
            during = repo.get_build(build_id)
            seen["status"], seen["stage"] = during["status"], during["stage"]
            with pytest.raises(ValueError, match="active corpus operation"):
                manager.rerun_metadata_enrichment(build_id, {"families": ["discourse"], "scope": "all"})
        return proposal(record, stance=("critical", 0.9))

    manager._enrich_record = fake_enrich
    manager.rerun_metadata_enrichment(build_id, {"families": ["discourse"], "scope": "all"})
    assert seen == {"status": "running", "stage": "metadata_enrichment_rerun"}
    rows = {row["record_id"]: row for row in repo.load_records(build_id)}
    assert rows["r2"]["stance"] == "chosen by reviewer"
    assert repo.get_build(build_id)["status"] == "awaiting_review"


def test_same_value_treats_restatements_as_agreement_and_real_changes_as_disagreement():
    """Found live: a 0.9917 vs 0.99 wobble and a one-item list difference are not disagreements."""
    assert ec.same_value("Critical", " critical ")
    assert ec.same_value(0.9917, 0.99)
    assert ec.same_value(["a", "b", "c", "d"], ["A", "b", "c", "d", "e"])
    assert not ec.same_value("critical", "affirmative")
    assert not ec.same_value(0.5, 0.9)
    assert not ec.same_value(["a", "b"], ["c", "d"])
    assert not ec.same_value(["a"], "a")


def test_pass_ignores_confidence_telemetry_and_near_duplicate_lists(tmp_path: Path):
    """Neither a self-reported confidence nor a near-identical topic list raises a dispute."""
    rows = [{
        "semantic_classification_confidence": 0.9917, "topics": ["hospitality", "ethics", "borders", "asylum"],
        "metadata_field_status": {"topics": {"status": "model_inferred", "confidence": 1.0}, "semantic_classification_confidence": {"status": "model_inferred"}},
    }]
    manager, repo, build_id = make_manager(tmp_path, rows)
    manager._enrich_record = lambda record, manifest, request, **kw: proposal(
        record, topics=(["hospitality", "ethics", "borders", "asylum", "law"], 1.0), semantic_classification_confidence=(0.6, 1.0), stance=("critical", 0.9),
    )
    manager.rerun_metadata_enrichment(build_id, {"families": ["discourse", "indexing"], "scope": "all"})
    row = repo.load_records(build_id)[0]
    assert row["semantic_classification_confidence"] == 0.9917
    assert row["topics"] == ["hospitality", "ethics", "borders", "asylum"]
    assert not row.get("metadata_disputes")
    assert row["stance"] == "critical"


def test_next_pass_reads_last_pass_inferences_without_reviewing_records(tmp_path: Path):
    """Starting another pass does not require accepting records; it sees last-pass conventions."""
    rows = [
        {"discourse_role": "analysis", "metadata_field_status": {"discourse_role": {"status": "model_inferred", "confidence": 0.9}}},
        {"discourse_role": "analysis", "metadata_field_status": {"discourse_role": {"status": "model_inferred", "confidence": 0.86}}},
        {"discourse_role": "analysis", "review_disposition": "pending", "metadata_field_status": {"discourse_role": {"status": "model_inferred", "confidence": 0.84}}},
    ]
    manager, repo, build_id = make_manager(tmp_path, rows)
    seen: list[dict] = []

    def fake_enrich(record, manifest, request, **kwargs):
        seen.append(manager._editorial_memory(build_id, record, exclude_record_id=str(record.get("record_id") or "")))
        return proposal(record, stance=("critical", 0.9))

    manager._enrich_record = fake_enrich
    manager.rerun_metadata_enrichment(build_id, {"families": ["discourse"], "scope": "all"})
    conventions = [memory["pass_learning"]["prior_pass"]["inferred_conventions"] for memory in seen]
    assert any(item.get("discourse_role", {}).get("value") == "analysis" for item in conventions)
    dispositions = [str(row.get("review_disposition") or "pending") for row in repo.load_records(build_id)]
    assert "accepted" not in dispositions[:2]
    assert repo.get_build(build_id)["status"] == "awaiting_review"


def test_rerun_records_wall_clock_after_durable_merge(tmp_path: Path):
    manager, repo, build_id = make_manager(tmp_path, [{}])

    def fake_enrich(record, manifest, request, **kwargs):
        return proposal(record, stance=("critical", 0.9))

    manager._enrich_record = fake_enrich
    manager.rerun_metadata_enrichment(
        build_id,
        {"families": ["discourse"], "scope": "all"},
    )

    stored = repo.get_record(build_id, "r1")
    assert stored["stance"] == "critical"
    events = [
        row
        for row in manager._ledger.events()
        if row.get("kind") == "record_run"
        and row.get("build_id") == build_id
        and row.get("record_id") == "r1"
    ]
    assert len(events) == 1
    event = events[0]
    assert event["outcome"] == "enriched"
    assert event["families"] == ["discourse"]
    assert event["pass_number"] == 1
    assert event["elapsed_ms"] >= 0


def test_initial_enrichment_operation_marks_the_first_pass_complete():
    op = cb._initial_enrichment_operation("build-abc123def", [{}, {}], started_at="t0")
    assert op["kind"] == "metadata_enrichment"
    assert op["state"] == "completed"
    assert op["passes_completed"] == 1
    assert op["records_processed"] == 2
    assert op["started_at"] == "t0"

def test_updated_existing_dispute_counts_as_a_change_and_keeps_pass_provenance(tmp_path: Path):
    live = {
        "record_id": "r1", "text": "record 1", "stance": "neutral",
        "metadata_field_status": {
            "stance": {"status": "unresolved", "method": "llm", "confidence": 0.70, "value_source": "llm", "verification_status": "pending_review"}
        },
    }
    manager, repo, build_id = make_manager(tmp_path, [live])
    current = repo.load_records(build_id)[0]

    first = proposal(current, stance=("critical", 0.75))
    first["metadata_field_status"]["stance"].update(value_source="llm", verification_status="pending_review")
    one = manager._merge_enrichment_candidate(
        current, first, ["discourse"], "run-x", {"model": "m1"},
        manager._profile_for(build_id), schema=manager._schema_for(build_id), pass_number=1,
    )
    assert one["outcome"] == "disputed"

    second = proposal(current, stance=("qualified", 0.78))
    second["metadata_field_status"]["stance"].update(value_source="llm", verification_status="pending_review")
    two = manager._merge_enrichment_candidate(
        current, second, ["discourse"], "run-x", {"model": "m2"},
        manager._profile_for(build_id), schema=manager._schema_for(build_id), pass_number=2,
    )
    assert two["outcome"] == "disputed"
    assert two["disputed"] == 1
    dispute = current["metadata_disputes"][0]
    assert [item["value"] for item in dispute["candidates"]] == ["neutral", "critical", "qualified"]
    assert dispute["candidates"][-1]["model"] == "m2"
    assert dispute["candidates"][-1]["pass"] == 2
    assert current["metadata_enrichment_history"][-1]["pass"] == 2


def test_settled_enrichment_reason_is_not_left_as_a_fake_blocker():
    record = {
        "needs_review": True,
        "review_reason": "Metadata enrichment added, replaced, or disputed metadata; review the highlighted changes.",
        "metadata_incomplete_fields": [],
        "metadata_review_fields": [],
        "metadata_disputes": [{"field": "stance", "resolved_at": "now"}],
    }
    cb._settle_enrichment_review_reason(record)
    assert record["review_reason"] == "Pending human review."


def test_pending_llm_proposals_are_preserved_as_dispute_candidates(tmp_path: Path):
    # PR #81 disputes must preserve PR #83's populated-but-unverified proposal.
    live = {
        "record_id": "r1",
        "text": "record 1",
        "stance": "neutral",
        "metadata_field_status": {
            "stance": {
                "status": "unresolved",
                "method": "llm",
                "confidence": None,
                "value_source": "llm",
                "verification_status": "pending_review",
                "proposed_value": "neutral",
            }
        },
    }
    manager, repo, build_id = make_manager(tmp_path, [live])
    current = repo.load_records(build_id)[0]

    candidate = dict(current)
    candidate["stance"] = "critical"
    candidate["metadata_field_status"] = {
        **dict(current.get("metadata_field_status") or {}),
        "stance": {
            "status": "unresolved",
            "method": "llm",
            "confidence": 0.4,
            "value_source": "llm",
            "verification_status": "pending_review",
            "proposed_value": "critical",
        },
    }

    result = manager._merge_enrichment_candidate(
        current,
        candidate,
        ["discourse"],
        "run-2",
        {"provider": "ollama", "model": "m"},
        manager._profile_for(build_id),
        schema=manager._schema_for(build_id),
        pass_number=2,
    )

    assert result["outcome"] == "disputed"
    assert current["stance"] == "neutral"
    dispute = current["metadata_disputes"][0]
    assert dispute["existing"] == "neutral"
    assert dispute["proposed"] == "critical"
    assert [item["value"] for item in dispute["candidates"]] == ["neutral", "critical"]
    assert dispute["candidates"][0]["source"] == "llm"
    assert dispute["candidates"][0]["verification_status"] == "pending_review"
    assert dispute["candidates"][1]["source"] == "llm"
    assert dispute["candidates"][1]["run_id"] == "run-2"
    assert dispute["candidates"][1]["pass"] == 2
    assert dispute["candidates"][1]["verification_status"] == "pending_review"
    assert dispute["candidates"][1]["confidence"] == 0.4


def test_dispute_candidate_model_does_not_leak_into_later_informational_events(tmp_path: Path):
    """A keep_both dispute's per-candidate model must stay local to that candidate.

    The informational agreement/duplicate events report the run's request model.
    When the request carries no model, a dispute candidate whose own status names
    a model must not leak it into a later field's agreement event: the shared
    ``model_name`` was being reassigned while building the dispute candidate.
    """
    live = {
        "record_id": "r1",
        "text": "record 1",
        "stance": "neutral",
        "quoted_author": "Derrida",
        "metadata_field_status": {
            "stance": {
                "status": "unresolved", "method": "llm", "confidence": 0.5,
                "value_source": "llm", "verification_status": "pending_review",
            },
            "quoted_author": {"status": "model_inferred", "method": "llm", "confidence": 0.9},
        },
    }
    manager, repo, build_id = make_manager(tmp_path, [live])
    current = repo.load_records(build_id)[0]

    candidate = dict(current)
    candidate["stance"] = "critical"
    candidate["quoted_author"] = "Derrida"  # unchanged -> an agreement event
    candidate["metadata_field_status"] = {
        "stance": {
            "status": "unresolved", "method": "llm", "confidence": 0.5,
            "value_source": "llm", "verification_status": "pending_review",
            "model": "model-X",
        },
        "quoted_author": {"status": "model_inferred", "method": "llm", "confidence": 0.9},
    }

    # Family order is deterministic: discourse (stance, the dispute) is merged
    # before quotation (quoted_author, the agreement). The request has no model.
    result = manager._merge_enrichment_candidate(
        current,
        candidate,
        ["discourse", "quotation"],
        "run-leak",
        {"provider": "ollama"},
        manager._profile_for(build_id),
        schema=manager._schema_for(build_id),
        pass_number=1,
    )

    assert result["outcome"] == "disputed"
    # The dispute candidate keeps its own model.
    dispute = current["metadata_disputes"][0]
    assert dispute["candidates"][1]["model"] == "model-X"
    # The later agreement event reports the request's model (absent -> None),
    # not the dispute candidate's leaked "model-X".
    informational = current["metadata_enrichment_history"][-1]["informational"]
    agreement = next(e for e in informational if e["field"] == "quoted_author")
    assert agreement["kind"] == "agreement"
    assert agreement["model"] is None
