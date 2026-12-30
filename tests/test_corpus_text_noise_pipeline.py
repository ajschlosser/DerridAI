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

"""Corpus Builder text-noise second reader runs its model calls through the corpus_text_noise pipeline.

Why: which provider re-scores a Record's legibility, how many attempts it gets, and when it
escalates to the review provider used to be hard-coded in ``_llm_text_noise_pass``. The pipeline
now owns that choice; the deterministic mid-band, the excerpt prompt and the fusion rule ("may
only raise the deterministic noise score") stay noise code. How: ``chat_complete`` is replaced by
a scripted provider, so the tests compare the exact calls the legacy chain and the pipeline make,
and check the one-pass trace, the per-Record identity, the warning behaviour and cancellation.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from app.corpus import corpus_build_manager as cbm
from app.corpus import corpus_builder as cb
from app.pipelines import manager as manager_module
from app.pipelines import store as store_module
from app.pipelines.corpus_text_noise import (
    TEXT_NOISE_FEATURE,
    compile_text_noise_pipeline,
)
from app.pipelines.defaults import built_in_assignment, built_in_pipeline
from app.pipelines.manager import pipeline_manager
from app.pipelines.service import PipelineService, pipeline_hash
from app.text_noise import (
    TEXT_NOISE_LLM_PROMPT,
    TEXT_NOISE_PROMPT_VERSION,
    fuse_record_noise,
    should_ask_llm,
)

BUILT_IN = ("corpus.text_noise.current", 1)
REQUEST = {"provider": "ollama", "model": "primary-model"}
WITH_REVIEW = {**REQUEST, "_review_provider": {"provider": "ollama", "model": "review-model"}}
THRESHOLD = 45.0
ANSWER = '{"noise": 70, "confidence": 0.9, "reason": "letter substitutions"}'
NOISE_TEXT = "Le texte OCR est gtrès bruité et illisible par endroits."
CLEAN_TEXT = "A perfectly readable philosophical sentence about being."


@pytest.fixture
def traces(monkeypatch):
    saved = []
    monkeypatch.setattr(store_module.pipeline_store, "put_run", lambda trace: saved.append(trace) or trace)
    return saved


@pytest.fixture
def manager(tmp_path: Path):
    return cb.PdfCorpusBuildManager(cb.PdfCorpusRepository(tmp_path / "repo"), max_workers=1)


def _build(manager) -> str:
    return manager.repo.create_build({
        "asset_id": "a", "source_sha256": "x", "source_filename": "x.txt", "source_page_count": 1,
        "source_block_count": 1, "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION,
        "profile_version": 7, "provider": "ollama", "model": "test", "request": {}, "warnings": [],
    })["build_id"]


def _records() -> list[dict[str, object]]:
    """r1 and r3 sit in the deterministic mid-band the pass asks about; r2 stays out of it."""
    return [
        {"record_id": "r1", "text": NOISE_TEXT,
         "text_noise": {"deterministic_score": 40.0, "score": 40.0, "reasons": [], "method": "deterministic"}},
        {"record_id": "r2", "text": CLEAN_TEXT,
         "text_noise": {"deterministic_score": 5.0, "score": 5.0, "reasons": [], "method": "deterministic"}},
        {"record_id": "r3", "text": NOISE_TEXT,
         "text_noise": {"deterministic_score": 55.0, "score": 55.0, "reasons": [], "method": "deterministic"}},
    ]


def _provider(monkeypatch, replies: dict[str, list[object]]):
    """Script each model's replies in order; an Exception instance is raised instead of returned."""
    calls: list[dict[str, object]] = []

    def fake_chat_complete(**kwargs):
        calls.append({"model": kwargs["model"], "prompt": kwargs["prompt"], "max_tokens": kwargs["max_tokens"]})
        reply = replies[kwargs["model"]].pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(cbm, "chat_complete", fake_chat_complete)
    return calls


def _scenarios() -> dict[str, dict[str, list[object]]]:
    return {
        "primary answers": {"primary-model": [ANSWER, ANSWER]},
        "review answers after primary retries": {
            "primary-model": ["no", "still no", ANSWER], "review-model": [ANSWER],
        },
        "both fail": {"primary-model": ["no", "no", "no", "no"], "review-model": ["no", "no"]},
        "primary times out": {
            "primary-model": [TimeoutError("read timed out"), ANSWER], "review-model": [ANSWER],
        },
    }


def _band_score(record: dict[str, object]) -> float:
    current = record.get("text_noise") or {}
    try:
        return float(current.get("deterministic_score") or current.get("score") or 0)
    except (TypeError, ValueError):
        return 0.0


@pytest.mark.parametrize("scenario", sorted(_scenarios()))
@pytest.mark.parametrize("request_", [REQUEST, WITH_REVIEW], ids=["no-review", "review"])
def test_pass_makes_the_legacy_chains_calls(monkeypatch, manager, traces, scenario, request_) -> None:
    replies = _scenarios()[scenario]
    pipeline_calls = _provider(monkeypatch, {model: list(items) for model, items in replies.items()})
    build_id = _build(manager)
    records = _records()
    manager._llm_text_noise_pass(build_id, records, request_, THRESHOLD)

    # Replay the pre-slice loop: the same band, prompts and legacy _chat_json chain.
    legacy_calls = _provider(monkeypatch, {model: list(items) for model, items in replies.items()})
    legacy_records = _records()
    legacy_warnings: list[str] = []
    for record in legacy_records:
        if not should_ask_llm(_band_score(record)):
            continue
        prompt = f"{TEXT_NOISE_LLM_PROMPT}\n\nTEXT:\n{str(record.get('text') or '')[:500]}"
        try:
            parsed = manager._chat_json(
                request_, prompt, response_model=cb.TextNoiseLlmResult, max_tokens=256,
                schema_name="derridai_text_noise", build_id=build_id, attempts=2,
            )
        except ValueError as exc:
            legacy_warnings.append(
                f"{record.get('record_id')}: text-noise LLM pass failed ({exc}); deterministic score kept."
            )
            continue
        record["text_noise"] = fuse_record_noise(
            record["text_noise"], None, llm_score=parsed.get("noise"),
            llm_confidence=parsed.get("confidence"), threshold=THRESHOLD,
        )
        record["text_noise"]["prompt_version"] = TEXT_NOISE_PROMPT_VERSION
        if parsed.get("reason"):
            record["text_noise"]["llm_reason"] = str(parsed.get("reason") or "")[:500]

    assert pipeline_calls == legacy_calls
    assert pipeline_calls[0]["max_tokens"] == 256
    assert (manager.repo.get_build(build_id).get("warnings") or []) == legacy_warnings
    for pipeline_record, legacy_record in zip(records, legacy_records):
        fused = dict(pipeline_record["text_noise"])
        identity = fused.pop("pipeline", None)
        assert fused == legacy_record["text_noise"]
        # Only records the band asked about carry the pass identity, and only
        # when the pass ended without a failed Record (mixed outcomes are
        # covered by the dedicated tests).
        if not legacy_warnings and should_ask_llm(_band_score(legacy_record)):
            assert identity and identity["trace_id"]
    # The whole pass is one trace, answered or failed.
    assert [trace.feature for trace in traces] == [TEXT_NOISE_FEATURE]


def test_built_in_compiles_and_is_assigned() -> None:
    pipeline = built_in_pipeline(*BUILT_IN)
    assert PipelineService().validate(pipeline).valid
    plan = compile_text_noise_pipeline(pipeline)
    assert (plan.entry.id, plan.fallback.id) == ("primary", "review")
    assignment = built_in_assignment(TEXT_NOISE_FEATURE)
    assert (assignment.pipeline_id, assignment.pipeline_version) == BUILT_IN
    assert pipeline_manager.runtime_support(pipeline) == {"supported": True, "adapter": TEXT_NOISE_FEATURE}


def test_review_provider_can_re_score_first(monkeypatch, manager, traces) -> None:
    source = built_in_pipeline(*BUILT_IN)
    pipeline = source.model_copy(update={
        "pipeline_id": "corpus.text_noise.custom",
        "built_in": False,
        "stages": [
            source.stages[0].model_copy(update={
                "config": {"provider_role": "review", "attempts": 1}, "on_error": None, "on_timeout": None,
            }),
            source.stages[1].model_copy(update={"enabled": False}),
        ],
    })
    monkeypatch.setattr(
        manager_module.pipeline_manager, "resolve",
        lambda _feature: {"pipeline": pipeline.model_dump(mode="json"), "pipeline_hash": pipeline_hash(pipeline)},
    )
    calls = _provider(monkeypatch, {"review-model": [ANSWER, ANSWER]})
    build_id = _build(manager)
    records = _records()
    manager._llm_text_noise_pass(build_id, records, WITH_REVIEW, THRESHOLD)

    assert [call["model"] for call in calls] == ["review-model", "review-model"]
    assert "ESCALATION REVIEW" not in str(calls[0]["prompt"])
    assert records[0]["text_noise"]["pipeline"]["pipeline_id"] == "corpus.text_noise.custom"


def test_unresolvable_pipeline_keeps_every_score_and_warns_once(monkeypatch, manager, traces) -> None:
    def broken(_feature):
        raise KeyError("corpus.text_noise.missing@9")

    monkeypatch.setattr(manager_module.pipeline_manager, "resolve", broken)
    calls = _provider(monkeypatch, {"primary-model": [ANSWER]})
    build_id = _build(manager)
    records = _records()

    manager._llm_text_noise_pass(build_id, records, REQUEST, THRESHOLD)

    assert calls == [] and traces == []
    warnings = manager.repo.get_build(build_id).get("warnings") or []
    assert len(warnings) == 1
    assert "Text-noise second reader skipped" in warnings[0]
    assert "pipeline is unavailable" in warnings[0]
    for record in records:
        noise = record["text_noise"]
        assert noise["score"] == noise["deterministic_score"]
        assert "pipeline" not in noise


def test_a_failed_record_keeps_its_score_and_the_pass_continues(monkeypatch, manager, traces) -> None:
    # r1 exhausts both providers (two attempts each); r3 is answered by the primary.
    calls = _provider(monkeypatch, {"primary-model": ["no", "no", ANSWER], "review-model": ["no", "no"]})
    build_id = _build(manager)
    records = _records()

    manager._llm_text_noise_pass(build_id, records, WITH_REVIEW, THRESHOLD)

    warnings = manager.repo.get_build(build_id).get("warnings") or []
    assert len(warnings) == 1 and warnings[0].startswith("r1: text-noise LLM pass failed")
    # r1: two primary attempts, then two review attempts; r3: answered by the primary.
    assert [call["model"] for call in calls] == [
        "primary-model", "primary-model", "review-model", "review-model", "primary-model",
    ]
    assert records[0]["text_noise"]["score"] == 40.0
    assert records[2]["text_noise"]["llm_score"] == 70
    assert "pipeline" in records[2]["text_noise"]
    assert [trace.feature for trace in traces] == [TEXT_NOISE_FEATURE]


def test_cancelled_pass_records_a_cancelled_trace(monkeypatch, manager, traces) -> None:
    calls = _provider(monkeypatch, {"primary-model": [ANSWER]})
    build_id = _build(manager)
    # Checks before the first provider attempt of the pass.
    monkeypatch.setattr(manager, "_cancelled", lambda _build_id: True)

    with pytest.raises(InterruptedError):
        manager._llm_text_noise_pass(build_id, _records(), REQUEST, THRESHOLD)

    assert calls == []
    assert [trace.status for trace in traces] == ["cancelled"]


def test_fused_scores_carry_the_pass_identity_and_the_trace_holds_no_source_text(
    monkeypatch, manager, traces,
) -> None:
    _provider(monkeypatch, {"primary-model": [ANSWER, ANSWER]})
    build_id = _build(manager)
    records = _records()
    manager._llm_text_noise_pass(build_id, records, REQUEST, THRESHOLD)

    (trace,) = traces
    for record in (records[0], records[2]):
        identity = record["text_noise"]["pipeline"]
        assert identity["trace_id"] == trace.run_id
        assert identity["pipeline_id"] == BUILT_IN[0]
        assert identity["stages"] == [
            {"stage_id": "primary", "provider_role": "primary", "status": "completed"},
        ]
    blob = trace.model_dump_json()
    assert NOISE_TEXT not in blob and CLEAN_TEXT not in blob and ANSWER not in blob
