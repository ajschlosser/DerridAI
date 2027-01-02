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

"""Evidence-bound metadata exemplars for progressive enrichment."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

from app.metadata.metadata_exemplars import (
    budget_prompt_examples,
    build_correction_exemplars,
    build_metadata_exemplar,
    prompt_example,
    prompt_example_token_estimate,
)


def _resolved_blocks(blocks, block_ids=None):
    """The pinned-generation stand-in for the repository's block seam.

    The doubles here describe single-generation assets: the build's locators
    resolve against the one map the asset has, proven. The shape mirrors
    ``PdfCorpusRepository.load_blocks_for_build``.
    """
    resolved = list(blocks)
    if block_ids is not None:
        wanted = {str(block_id) for block_id in block_ids}
        resolved = [b for b in resolved if str(b.get("block_id") or "") in wanted]
    return resolved, {"pinned_generation": None, "current_generation": 1, "proven": True}


def blocks() -> dict[str, dict]:
    return {
        "b1": {"block_id": "b1", "page": 7, "text": "Derrida introduces the question of responsibility."},
        "b2": {
            "block_id": "b2",
            "page": 7,
            "text": "For Levinas, responsibility precedes the freedom of the subject.",
        },
        "b3": {"block_id": "b3", "page": 8, "text": "Derrida then complicates this formulation."},
    }


def reviewed_record(**overrides):
    record = {
        "record_id": "r1",
        "record_revision": 4,
        "source_document_id": "doc-1",
        "source_block_ids": ["b1", "b2", "b3"],
        "source_spans": [
            {"block_id": "b1", "page": 7},
            {"block_id": "b2", "page": 7, "bbox": [1, 2, 3, 4]},
            {"block_id": "b3", "page": 8},
        ],
        "text": (
            "Derrida introduces the question of responsibility. "
            "For Levinas, responsibility precedes the freedom of the subject. "
            "Derrida then complicates this formulation."
        ),
        "position_holder": "Levinas",
        "speaker": "Derrida",
        "discourse_role": "reported_position",
        "metadata_field_status": {
            "position_holder": {
                "status": "human_confirmed",
                "method": "human_review_of_llm_proposal",
            }
        },
        "metadata_evidence": {
            "position_holder": {
                "block_ids": ["b2"],
                "confidence": 0.94,
                "reason": "The proposition is explicitly introduced as Levinas's.",
            }
        },
    }
    record.update(overrides)
    return record


def test_build_metadata_exemplar_binds_field_to_exact_source_evidence():
    exemplar = build_metadata_exemplar(
        reviewed_record(),
        "position_holder",
        blocks(),
        schema_id="derrida",
        schema_version="v7",
    )

    assert exemplar is not None
    assert exemplar["field_name"] == "position_holder"
    assert exemplar["field_value"] == "Levinas"
    assert exemplar["record_revision"] == 4
    assert exemplar["evidence_text"] == blocks()["b2"]["text"]
    assert exemplar["context_text"] == "\n\n".join(
        blocks()[block_id]["text"] for block_id in ("b1", "b2", "b3")
    )
    assert exemplar["evidence_ref"]["block_ids"] == ["b2"]
    assert exemplar["evidence_ref"]["source_spans"] == [
        {"block_id": "b2", "page": 7, "bbox": [1, 2, 3, 4]}
    ]
    assert len(exemplar["evidence_ref"]["quote_hash"]) == 64
    assert exemplar["page_start"] == 7
    assert exemplar["page_end"] == 7


def test_exemplar_identity_changes_with_record_revision_or_evidence():
    original = build_metadata_exemplar(reviewed_record(), "position_holder", blocks())
    revised = build_metadata_exemplar(
        reviewed_record(record_revision=5),
        "position_holder",
        blocks(),
    )
    changed_blocks = blocks()
    changed_blocks["b2"] = {**changed_blocks["b2"], "text": "A changed source block."}
    changed_evidence = build_metadata_exemplar(
        reviewed_record(),
        "position_holder",
        changed_blocks,
    )

    assert original is not None and revised is not None and changed_evidence is not None
    assert original["metadata_exemplar_id"] != revised["metadata_exemplar_id"]
    assert original["metadata_exemplar_id"] != changed_evidence["metadata_exemplar_id"]


def test_unreviewed_or_stale_evidence_does_not_become_an_exemplar():
    unreviewed = reviewed_record(
        metadata_field_status={
            "position_holder": {"status": "model_inferred", "method": "llm"}
        }
    )
    human_correction_with_old_model_evidence = reviewed_record(
        position_holder="Derrida",
        metadata_field_status={
            "position_holder": {"status": "human_confirmed", "method": "human"}
        },
    )
    foreign_block = reviewed_record(
        metadata_evidence={
            "position_holder": {
                "block_ids": ["other-record-block"],
                "reviewed_by": "human",
            }
        }
    )

    assert build_metadata_exemplar(unreviewed, "position_holder", blocks()) is None
    assert (
        build_metadata_exemplar(
            human_correction_with_old_model_evidence,
            "position_holder",
            blocks(),
        )
        is None
    )
    assert build_metadata_exemplar(foreign_block, "position_holder", blocks()) is None


def test_explicit_human_evidence_allows_a_direct_human_value():
    record = reviewed_record(
        position_holder="Derrida",
        metadata_field_status={
            "position_holder": {"status": "human_confirmed", "method": "human"}
        },
        metadata_evidence={
            "position_holder": {
                "block_ids": ["b3"],
                "reviewed_by": "human",
                "reviewed_at": "2026-09-23T10:00:00Z",
            }
        },
    )

    exemplar = build_metadata_exemplar(record, "position_holder", blocks())

    assert exemplar is not None
    assert exemplar["field_value"] == "Derrida"
    assert exemplar["evidence_text"] == blocks()["b3"]["text"]
    assert exemplar["reviewed_at"] == "2026-09-23T10:00:00Z"


def test_confirmed_absence_requires_human_bound_evidence_and_renders_as_absence():
    record = reviewed_record(
        position_holder=None,
        metadata_field_status={
            "position_holder": {"status": "confirmed_absent", "method": "human"}
        },
        metadata_evidence={
            "position_holder": {
                "block_ids": ["b2"],
                "reviewed_by": "human",
                "reviewed_at": "2026-09-23T10:00:00Z",
            }
        },
    )

    exemplar = build_metadata_exemplar(record, "position_holder", blocks())

    assert exemplar is not None
    assert exemplar["kind"] == "absence"
    assert exemplar["field_value"] is None
    rendered = prompt_example(exemplar, similarity=0.91)
    assert rendered["kind"] == "absence"
    assert rendered["value"] is None
    assert rendered["evidence"] == blocks()["b2"]["text"]

    stale = reviewed_record(
        position_holder=None,
        metadata_field_status={
            "position_holder": {"status": "confirmed_absent", "method": "human"}
        },
    )
    assert build_metadata_exemplar(stale, "position_holder", blocks()) is None


def test_correction_exemplar_keeps_rejected_value_as_negative_only():
    record = reviewed_record(
        position_holder="Derrida",
        metadata_field_status={
            "position_holder": {"status": "human_confirmed", "method": "human"}
        },
        metadata_evidence={
            "position_holder": {
                "block_ids": ["b3"],
                "reviewed_by": "human",
            }
        },
        llm_rejections=[
            {
                "field": "position_holder",
                "rejected_value": "Levinas",
                "chosen_value": "Derrida",
                "model": "small-model",
                "at": "2026-09-23T10:00:00Z",
            }
        ],
    )

    corrections = build_correction_exemplars(record, blocks())

    assert len(corrections) == 1
    correction = corrections[0]
    assert correction["kind"] == "correction"
    assert correction["field_value"] == "Derrida"
    assert correction["rejected_value"] == "Levinas"
    rendered = prompt_example(correction, similarity=0.83)
    assert rendered["value"] == "Derrida"
    assert rendered["rejected_value"] == "Levinas"
    assert rendered["evidence"] == blocks()["b3"]["text"]
    assert rendered["similarity"] == 0.83



def test_editorial_memory_prefers_bound_evidence_over_whole_record_excerpt():
    from app.corpus.corpus_editorial_memory import EditorialMemoryMixin

    reviewed = reviewed_record(
        text=(
            "Unrelated setup about sovereignty and law. "
            "For Levinas, responsibility precedes the freedom of the subject. "
            "Unrelated closing discussion about institutions."
        )
    )
    current = {
        "record_id": "r2",
        "record_revision": 1,
        "text": "Levinas is presented as making responsibility prior to subjective freedom.",
        "metadata_field_status": {},
    }

    class Repo:
        def load_records(self, build_id):
            assert build_id == "build-1"
            return [reviewed, current]

        def get_build(self, build_id):
            assert build_id == "build-1"
            return {
                "asset_id": "asset-1",
                "schema_id": "derrida",
                "schema_version": "v7",
            }

        def load_blocks(self, asset_id):
            assert asset_id == "asset-1"
            return list(blocks().values())

        def load_blocks_for_build(self, build, block_ids=None):
            return _resolved_blocks(self.load_blocks(build.get("asset_id")), block_ids)

    class GlobalLearning:
        def conventions(self, *, exclude_build_id=""):
            return {}

    class Memory(EditorialMemoryMixin):
        repo = Repo()
        _global_learning = GlobalLearning()

        def _append_warning(self, build_id, message):
            raise AssertionError(f"Unexpected editorial-memory warning: {build_id}: {message}")

    memory = Memory()._editorial_memory(
        "build-1",
        current,
        exclude_record_id="r2",
    )
    example = memory["examples"]["position_holder"][0]

    assert example["evidence_bound"] is True
    assert example["record_revision"] == 4
    assert example["evidence"] == blocks()["b2"]["text"]
    assert example["excerpt"] == blocks()["b2"]["text"]
    assert "sovereignty" not in example["excerpt"]



def test_prompt_example_budget_caps_each_field_and_total_packet():
    examples = {
        "speaker": [
            {"record_id": f"s{index}", "value": "Derrida", "excerpt": "x" * 120}
            for index in range(6)
        ],
        "position_holder": [
            {"record_id": f"p{index}", "value": "Levinas", "excerpt": "y" * 120}
            for index in range(6)
        ],
        "stance": [
            {"record_id": f"t{index}", "value": "critical", "excerpt": "z" * 120}
            for index in range(6)
        ],
    }

    bounded = budget_prompt_examples(examples, token_budget=220)

    assert len(bounded.get("speaker", [])) <= 2
    assert len(bounded.get("position_holder", [])) <= 3
    assert len(bounded.get("stance", [])) <= 3
    assert prompt_example_token_estimate(bounded) <= 230


def test_prompt_example_budget_honors_configured_field_limit():
    examples = {
        "speaker": [
            {"record_id": f"s{index}", "value": f"Speaker {index}", "excerpt": "short"}
            for index in range(5)
        ]
    }

    expanded = budget_prompt_examples(
        examples,
        token_budget=1000,
        field_limits={"speaker": 4},
    )
    disabled = budget_prompt_examples(
        examples,
        token_budget=1000,
        field_limits={"speaker": 0},
    )

    assert len(expanded["speaker"]) == 4
    assert disabled == {}


def test_prompt_example_budget_round_robins_across_fields():
    examples = {
        "speaker": [{"record_id": "s", "value": "Derrida", "excerpt": "x" * 40}],
        "position_holder": [{"record_id": "p", "value": "Levinas", "excerpt": "y" * 40}],
        "stance": [{"record_id": "t", "value": "critical", "excerpt": "z" * 40}],
    }

    bounded = budget_prompt_examples(examples, token_budget=120)

    assert set(bounded) == {"position_holder", "speaker", "stance"}



def test_editorial_memory_semantic_retrieval_uses_bound_canonical_exemplars():
    from app.corpus.corpus_editorial_memory import EditorialMemoryMixin

    reviewed = reviewed_record()
    current = {
        "record_id": "r2",
        "record_revision": 1,
        "text": "Responsibility and alterity are discussed in relation to Levinas.",
        "language": "en",
        "metadata_field_status": {},
    }

    class Repo:
        def load_records(self, build_id):
            return [reviewed, current]

        def get_build(self, build_id):
            return {
                "asset_id": "asset-1",
                "schema": {
                    "id": "derrida",
                    "schema_version": "v7",
                    "fields": [
                        {
                            "name": "position_holder",
                            "field_id": "field.position_holder",
                            "group": "discourse",
                            "retrieval_profile": {
                                "enabled": True,
                                "max_items": 3,
                                "min_similarity": 0.73,
                                "include_corrections": True,
                                "include_confirmed_absence": True,
                            },
                        }
                    ],
                },
            }

        def load_blocks(self, asset_id):
            return list(blocks().values())

        def load_blocks_for_build(self, build, block_ids=None):
            return _resolved_blocks(self.load_blocks(build.get("asset_id")), block_ids)

    class GlobalLearning:
        def conventions(self, *, exclude_build_id=""):
            return {}

    class SemanticIndex:
        def __init__(self):
            self.calls = []

        def retrieve(self, **kwargs):
            self.calls.append(kwargs)
            assert kwargs["scope_id"] == "build-1"
            assert kwargs["schema_id"] == "derrida"
            assert kwargs["schema_version"] == "v7"
            assert kwargs["language"] == "en"
            assert kwargs["exclude_record_id"] == "r2"
            assert kwargs["field_limits"] == {"position_holder": 3}
            assert kwargs["field_min_similarity"] == {"position_holder": 0.73}
            assert kwargs["packet_char_budget"] == 4800
            assert kwargs["fetch_k"] == 16
            assert kwargs["semantic_weight"] == 0.8
            assert kwargs["lexical_weight"] == 0.2
            assert kwargs["mmr_lambda"] == 0.72
            assert kwargs["cross_encoder_enabled"] is None
            assert kwargs["cross_encoder_top_k"] == 8
            assert kwargs["cross_encoder_model"] == "cross-encoder/ms-marco-MiniLM-L-6-v2"
            assert kwargs["cross_encoder_timeout_seconds"] == 15.0
            assert len(kwargs["exemplars"]) == 1
            exemplar = kwargs["exemplars"][0]
            assert exemplar["evidence_text"] == blocks()["b2"]["text"]
            return {
                "ok": True,
                "examples": {
                    "position_holder": [prompt_example(exemplar, similarity=0.97)]
                },
                "telemetry": {
                    "query_ms": 8,
                    "search_ms": 3,
                    "select_ms": 1,
                    "examples_considered": 1,
                    "examples_used": 1,
                    "fields_served": ["position_holder"],
                },
            }

    class Memory(EditorialMemoryMixin):
        repo = Repo()
        _global_learning = GlobalLearning()
        _progressive_metadata_index = SemanticIndex()
        _progressive_metadata_warning_builds = set()

        def _append_warning(self, build_id, message):
            raise AssertionError(f"Unexpected warning: {message}")

    manager = Memory()
    memory = manager._editorial_memory(
        "build-1",
        current,
        exclude_record_id="r2",
    )

    assert len(manager._progressive_metadata_index.calls) == 1
    example = memory["examples"]["position_holder"][0]
    assert example["evidence_bound"] is True
    assert example["similarity"] == 0.97
    assert memory["progressive_retrieval"]["query_ms"] == 8
    assert memory["progressive_retrieval"]["pipeline_id"] == "metadata.precedents.current"
    assert memory["progressive_retrieval"]["pipeline_version"] == 1
    assert memory["progressive_retrieval"]["pipeline_hash"]
    assert memory["progressive_retrieval"]["pipeline_run_id"]
    assert memory["pipeline_trace"]["run_id"] == memory["progressive_retrieval"]["pipeline_run_id"]
    assert memory["pipeline_trace"]["pipeline_id"] == "metadata.precedents.current"
    assert {
        stage["stage_id"] for stage in memory["pipeline_trace"]["stages"]
    } == {
        "retrieve",
        "lexical_fallback",
        "scope",
        "hybrid",
        "rerank",
        "quotas",
        "mmr",
        "pack",
    }


def test_editorial_memory_can_disable_progressive_retrieval_for_ablation():
    from app.corpus.corpus_editorial_memory import EditorialMemoryMixin

    reviewed = reviewed_record()
    current = {
        "record_id": "r2",
        "text": "Levinas and responsibility.",
        "metadata_field_status": {},
    }

    class Repo:
        def load_records(self, build_id):
            return [reviewed, current]

        def get_build(self, build_id):
            return {
                "asset_id": "asset-1",
                "schema_id": "derrida",
                "schema_version": "v7",
            }

        def load_blocks(self, asset_id):
            return list(blocks().values())

        def load_blocks_for_build(self, build, block_ids=None):
            return _resolved_blocks(self.load_blocks(build.get("asset_id")), block_ids)

    class GlobalLearning:
        def conventions(self, *, exclude_build_id=""):
            return {}

    class MustNotRun:
        def retrieve(self, **kwargs):
            raise AssertionError("semantic retrieval should be disabled")

    class Memory(EditorialMemoryMixin):
        repo = Repo()
        _global_learning = GlobalLearning()
        _progressive_metadata_index = MustNotRun()

        def _append_warning(self, build_id, message):
            raise AssertionError(f"Unexpected warning: {message}")

    memory = Memory()._editorial_memory(
        "build-1",
        current,
        exclude_record_id="r2",
        use_progressive=False,
    )

    assert memory["progressive_retrieval"] == {}
    assert memory["examples"]["position_holder"][0]["evidence_bound"] is True



def test_editorial_memory_semantic_index_can_serve_evidence_bound_quotation_field():
    from app.corpus.corpus_editorial_memory import EditorialMemoryMixin

    reviewed = reviewed_record(
        quoted_speaker=["Levinas"],
        metadata_field_status={
            "quoted_speaker": {
                "status": "human_confirmed",
                "method": "human_review_of_llm_proposal",
            }
        },
        metadata_evidence={
            "quoted_speaker": {
                "block_ids": ["b2"],
                "confidence": 0.93,
                "reason": "The quoted position is explicitly attributed to Levinas.",
            }
        },
    )
    current = {
        "record_id": "r2",
        "record_revision": 1,
        "language": "en",
        "text": "The passage quotes Levinas on responsibility.",
        "metadata_field_status": {},
    }

    class Repo:
        def load_records(self, build_id):
            return [reviewed, current]

        def get_build(self, build_id):
            return {
                "asset_id": "asset-1",
                "schema_id": "derrida",
                "metadata_schema_version": "1.0.0",
            }

        def load_blocks(self, asset_id):
            return list(blocks().values())

        def load_blocks_for_build(self, build, block_ids=None):
            return _resolved_blocks(self.load_blocks(build.get("asset_id")), block_ids)

    class GlobalLearning:
        def conventions(self, *, exclude_build_id=""):
            return {}

    class SemanticIndex:
        def retrieve(self, **kwargs):
            assert "quoted_speaker" in kwargs["fields"]
            exemplar = next(
                item
                for item in kwargs["exemplars"]
                if item["field_name"] == "quoted_speaker"
            )
            return {
                "ok": True,
                "examples": {
                    "quoted_speaker": [prompt_example(exemplar, similarity=0.91)]
                },
                "telemetry": {
                    "query_ms": 3,
                    "search_ms": 2,
                    "select_ms": 1,
                    "examples_considered": 1,
                    "examples_used": 1,
                },
            }

    class Memory(EditorialMemoryMixin):
        repo = Repo()
        _global_learning = GlobalLearning()
        _progressive_metadata_index = SemanticIndex()

        def _append_warning(self, build_id, message):
            raise AssertionError(f"Unexpected editorial-memory warning: {message}")

    memory = Memory()._editorial_memory(
        "build-1",
        current,
        exclude_record_id="r2",
    )

    example = memory["examples"]["quoted_speaker"][0]
    assert example["evidence_bound"] is True
    assert example["value"] == ["Levinas"]
    assert example["evidence"] == blocks()["b2"]["text"]


def test_metadata_prompts_receive_only_examples_for_their_family(monkeypatch):
    import app.corpus.corpus_metadata_enrichment_execution as execution
    from app.corpus.corpus_metadata_enrichment_execution import (
        MetadataEnrichmentExecutionMixin,
    )
    from app.corpus.corpus_models import CORPUS_PROFILES, PROFILE_VERSION
    from app.metadata.metadata_schema import default_schema

    monkeypatch.setattr(execution, "adjudication_suggestions", lambda **kwargs: {})

    class Harness(MetadataEnrichmentExecutionMixin):
        pass

    record = {
        "record_id": "r-current",
        "text": 'Derrida writes "responsibility precedes freedom."',
        "source_block_ids": ["b1"],
        "metadata_field_status": {},
    }
    examples = {
        "speaker": [
            {
                "record_id": "r-speaker",
                "value": "Derrida",
                "excerpt": "SPEAKER_ONLY_PROGRESSIVE_MARKER",
            }
        ],
        "quoted_speaker": [
            {
                "record_id": "r-quote",
                "value": ["Levinas"],
                "excerpt": "QUOTATION_ONLY_PROGRESSIVE_MARKER",
            },
            {
                "record_id": "r-ambiguous-quote",
                "value": ["Levinas", "Heidegger"],
                "excerpt": "AMBIGUOUS_QUOTATION_CARDINALITY_MARKER",
            },
        ],
    }

    tasks, _, _ = Harness()._prepare_metadata_tasks(
        record,
        {},
        {"enrichment_mode": "deep", "semantic_indexing": True},
        dict(CORPUS_PROFILES[PROFILE_VERSION]),
        {},
        examples,
        "",
        "",
        None,
        schema=default_schema(),
    )
    prompts = {name: prompt for name, prompt, *_ in tasks}

    assert "SPEAKER_ONLY_PROGRESSIVE_MARKER" in prompts["discourse"]
    assert "QUOTATION_ONLY_PROGRESSIVE_MARKER" not in prompts["discourse"]
    assert "QUOTATION_ONLY_PROGRESSIVE_MARKER" in prompts["quotation"]
    assert '"value": "Levinas"' in prompts["quotation"]
    assert '"value": ["Levinas"]' not in prompts["quotation"]
    assert "AMBIGUOUS_QUOTATION_CARDINALITY_MARKER" not in prompts["quotation"]
    assert "SPEAKER_ONLY_PROGRESSIVE_MARKER" not in prompts["quotation"]


def test_editorial_memory_applies_group_retrieval_policy_to_locked_core_fields():
    from app.corpus.corpus_editorial_memory import EditorialMemoryMixin

    reviewed = reviewed_record(
        discourse_role="reported_position",
        metadata_field_status={
            "discourse_role": {
                "status": "human_confirmed",
                "method": "human_review_of_llm_proposal",
            }
        },
        metadata_evidence={
            "discourse_role": {
                "block_ids": ["b2"],
                "reviewed_by": "human",
                "reviewed_at": "2026-09-23T10:00:00Z",
            }
        },
    )
    current = {
        "record_id": "r2",
        "record_revision": 1,
        "text": "A similar reported position appears here.",
        "metadata_field_status": {},
    }

    class Repo:
        def load_records(self, build_id):
            return [reviewed, current]

        def get_build(self, build_id):
            return {
                "asset_id": "asset-1",
                "schema": {
                    "id": "derrida",
                    "schema_version": "v7",
                    "groups": [
                        {
                            "key": "discourse",
                            "retrieval_profile": {
                                "enabled": False,
                                "max_items": 6,
                                "min_similarity": 0.0,
                                "include_corrections": True,
                                "include_confirmed_absence": True,
                            },
                        }
                    ],
                    "fields": [],
                },
            }

        def load_blocks(self, asset_id):
            return list(blocks().values())

        def load_blocks_for_build(self, build, block_ids=None):
            return _resolved_blocks(self.load_blocks(build.get("asset_id")), block_ids)

    class GlobalLearning:
        def conventions(self, *, exclude_build_id=""):
            return {}

    class SemanticIndex:
        def retrieve(self, **kwargs):
            raise AssertionError("Disabled core-group retrieval must not issue a semantic query.")

    class Memory(EditorialMemoryMixin):
        repo = Repo()
        _global_learning = GlobalLearning()
        _progressive_metadata_index = SemanticIndex()
        _progressive_metadata_warning_builds = set()

        def _append_warning(self, build_id, message):
            raise AssertionError(f"Unexpected editorial-memory warning: {build_id}: {message}")

    memory = Memory()._editorial_memory("build-1", current, exclude_record_id="r2")

    assert "discourse_role" not in memory["examples"]
    assert "discourse_role" not in memory["conventions"]


def test_editorial_memory_disabled_field_does_not_leak_through_lexical_fallback():
    from app.corpus.corpus_editorial_memory import EditorialMemoryMixin

    reviewed = reviewed_record()
    current = {
        "record_id": "r2",
        "record_revision": 1,
        "text": "Levinas and responsibility.",
        "metadata_field_status": {},
    }

    class Repo:
        def load_records(self, build_id):
            return [reviewed, current]

        def get_build(self, build_id):
            return {
                "asset_id": "asset-1",
                "schema": {
                    "id": "derrida",
                    "schema_version": "v7",
                    "fields": [
                        {
                            "name": "position_holder",
                            "field_id": "field.position_holder",
                            "retrieval_profile": {
                                "enabled": False,
                                "use_for_metadata_enrichment": True,
                                "include_corrections": True,
                                "max_items": 6,
                                "min_similarity": 0.0,
                            },
                        }
                    ],
                },
            }

        def load_blocks(self, asset_id):
            return list(blocks().values())

        def load_blocks_for_build(self, build, block_ids=None):
            return _resolved_blocks(self.load_blocks(build.get("asset_id")), block_ids)

    class GlobalLearning:
        def conventions(self, *, exclude_build_id=""):
            return {}

    class SemanticIndex:
        def retrieve(self, **kwargs):
            raise AssertionError("Disabled metadata field must not reach semantic retrieval.")

    class Memory(EditorialMemoryMixin):
        repo = Repo()
        _global_learning = GlobalLearning()
        _progressive_metadata_index = SemanticIndex()
        _progressive_metadata_warning_builds = set()

        def _append_warning(self, build_id, message):
            raise AssertionError(f"Unexpected editorial-memory warning: {build_id}: {message}")

    memory = Memory()._editorial_memory("build-1", current, exclude_record_id="r2")

    assert "position_holder" not in memory["examples"]
    assert "position_holder" not in memory["conventions"]


def test_editorial_memory_excludes_corrections_when_field_policy_disables_them():
    from app.corpus.corpus_editorial_memory import EditorialMemoryMixin

    reviewed = reviewed_record(
        position_holder="Derrida",
        metadata_field_status={
            "position_holder": {"status": "human_confirmed", "method": "human"}
        },
        metadata_evidence={
            "position_holder": {
                "block_ids": ["b3"],
                "reviewed_by": "human",
                "reviewed_at": "2026-09-23T10:00:00Z",
            }
        },
        llm_rejections=[
            {
                "field": "position_holder",
                "rejected_value": "Levinas",
                "chosen_value": "Derrida",
                "model": "small-model",
                "at": "2026-09-23T10:00:00Z",
            }
        ],
    )
    current = {
        "record_id": "r2",
        "record_revision": 1,
        "text": "Derrida discusses responsibility.",
        "language": "en",
        "metadata_field_status": {},
    }

    class Repo:
        def load_records(self, build_id):
            return [reviewed, current]

        def get_build(self, build_id):
            return {
                "asset_id": "asset-1",
                "schema": {
                    "id": "derrida",
                    "schema_version": "v7",
                    "fields": [
                        {
                            "name": "position_holder",
                            "field_id": "field.position_holder",
                            "retrieval_profile": {
                                "enabled": True,
                                "use_for_metadata_enrichment": True,
                                "include_corrections": False,
                                "max_items": 6,
                                "min_similarity": 0.0,
                            },
                        }
                    ],
                },
            }

        def load_blocks(self, asset_id):
            return list(blocks().values())

        def load_blocks_for_build(self, build, block_ids=None):
            return _resolved_blocks(self.load_blocks(build.get("asset_id")), block_ids)

    class GlobalLearning:
        def conventions(self, *, exclude_build_id=""):
            return {}

    class SemanticIndex:
        def __init__(self):
            self.calls = []

        def retrieve(self, **kwargs):
            self.calls.append(kwargs)
            assert [item["kind"] for item in kwargs["exemplars"]] == ["positive"]
            return {"ok": True, "examples": {}, "telemetry": {"examples_used": 0}}

    semantic = SemanticIndex()

    class Memory(EditorialMemoryMixin):
        repo = Repo()
        _global_learning = GlobalLearning()
        _progressive_metadata_index = semantic
        _progressive_metadata_warning_builds = set()

        def _append_warning(self, build_id, message):
            raise AssertionError(f"Unexpected editorial-memory warning: {build_id}: {message}")

    Memory()._editorial_memory("build-1", current, exclude_record_id="r2")

    assert len(semantic.calls) == 1



def test_editorial_memory_honors_confirmed_absence_retrieval_policy():
    from app.corpus.corpus_editorial_memory import EditorialMemoryMixin

    reviewed = reviewed_record(
        position_holder=None,
        metadata_field_status={
            "position_holder": {"status": "confirmed_absent", "method": "human"}
        },
        metadata_evidence={
            "position_holder": {
                "block_ids": ["b2"],
                "reviewed_by": "human",
                "reviewed_at": "2026-09-23T10:00:00Z",
            }
        },
    )
    current = {
        "record_id": "r2",
        "record_revision": 1,
        "text": "Responsibility and alterity.",
        "language": "en",
        "metadata_field_status": {},
    }

    class Repo:
        def load_records(self, build_id):
            return [reviewed, current]

        def get_build(self, build_id):
            return {
                "asset_id": "asset-1",
                "schema": {
                    "id": "derrida",
                    "schema_version": "v7",
                    "fields": [
                        {
                            "name": "position_holder",
                            "field_id": "field.position_holder",
                            "retrieval_profile": {
                                "enabled": True,
                                "use_for_metadata_enrichment": True,
                                "include_corrections": True,
                                "include_confirmed_absence": False,
                                "max_items": 6,
                                "min_similarity": 0.0,
                            },
                        }
                    ],
                },
            }

        def load_blocks(self, asset_id):
            return list(blocks().values())

        def load_blocks_for_build(self, build, block_ids=None):
            return _resolved_blocks(self.load_blocks(build.get("asset_id")), block_ids)

    class GlobalLearning:
        def conventions(self, *, exclude_build_id=""):
            return {}

    class SemanticIndex:
        def retrieve(self, **kwargs):
            raise AssertionError("Confirmed absence disabled by field policy must not be retrieved.")

    class Memory(EditorialMemoryMixin):
        repo = Repo()
        _global_learning = GlobalLearning()
        _progressive_metadata_index = SemanticIndex()
        _progressive_metadata_warning_builds = set()

        def _append_warning(self, build_id, message):
            raise AssertionError(f"Unexpected editorial-memory warning: {build_id}: {message}")

    memory = Memory()._editorial_memory("build-1", current, exclude_record_id="r2")

    assert "position_holder" not in memory["examples"]



def test_editorial_memory_zero_precedent_limit_disables_field_examples():
    from app.corpus.corpus_editorial_memory import EditorialMemoryMixin

    reviewed = reviewed_record()
    current = {
        "record_id": "r2",
        "record_revision": 1,
        "text": "Levinas and responsibility.",
        "language": "en",
        "metadata_field_status": {},
    }

    class Repo:
        def load_records(self, build_id):
            return [reviewed, current]

        def get_build(self, build_id):
            return {
                "asset_id": "asset-1",
                "schema": {
                    "id": "derrida",
                    "schema_version": "v7",
                    "fields": [
                        {
                            "name": "position_holder",
                            "field_id": "field.position_holder",
                            "retrieval_profile": {
                                "enabled": True,
                                "use_for_metadata_enrichment": True,
                                "include_corrections": True,
                                "include_confirmed_absence": True,
                                "max_items": 0,
                                "min_similarity": 0.0,
                            },
                        }
                    ],
                },
            }

        def load_blocks(self, asset_id):
            return list(blocks().values())

        def load_blocks_for_build(self, build, block_ids=None):
            return _resolved_blocks(self.load_blocks(build.get("asset_id")), block_ids)

    class GlobalLearning:
        def conventions(self, *, exclude_build_id=""):
            return {}

    class SemanticIndex:
        def retrieve(self, **kwargs):
            raise AssertionError("A zero-precedent field should not issue a semantic query.")

    class Memory(EditorialMemoryMixin):
        repo = Repo()
        _global_learning = GlobalLearning()
        _progressive_metadata_index = SemanticIndex()
        _progressive_metadata_warning_builds = set()

        def _append_warning(self, build_id, message):
            raise AssertionError(f"Unexpected editorial-memory warning: {build_id}: {message}")

    memory = Memory()._editorial_memory("build-1", current, exclude_record_id="r2")

    assert "position_holder" not in memory["examples"]

def test_candidate_rows_normalizes_chroma_embeddings_without_numpy_ambiguity():
    """Chroma may wrap an ndarray-like embedding batch in a Python list."""
    from app.metadata.metadata_exemplar_retrieval import _candidate_rows

    class FakeNdArray:
        def __init__(self, data):
            self._data = data

        def tolist(self):
            return [item.tolist() if hasattr(item, "tolist") else item for item in self._data]

        def __len__(self):
            return len(self._data)

        def __getitem__(self, index):
            return self._data[index]

        def __bool__(self):
            if len(self._data) > 1:
                raise ValueError(
                    "The truth value of an array with more than one element is ambiguous. "
                    "Use a.any() or a.all()"
                )
            return bool(self._data)

    rows = _candidate_rows(
        {
            "ids": [["ex-1", "ex-2"]],
            "distances": [[0.1, 0.2]],
            "metadatas": [
                [
                    {"field_name": "position_holder"},
                    {"field_name": "position_holder"},
                ]
            ],
            "embeddings": [
                FakeNdArray(
                    [
                        FakeNdArray([0.1, 0.2, 0.3]),
                        FakeNdArray([0.4, 0.5, 0.6]),
                    ]
                )
            ],
        }
    )

    assert [row["id"] for row in rows] == ["ex-1", "ex-2"]
    assert rows[0]["embedding"] == [0.1, 0.2, 0.3]
    assert rows[1]["embedding"] == [0.4, 0.5, 0.6]
    assert all(isinstance(row["embedding"], list) for row in rows)

