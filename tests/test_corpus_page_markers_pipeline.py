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

"""Corpus Builder page-marker choice runs its model call through the corpus_page_markers pipeline.

Why: which provider classifies candidate lines, how many attempts it gets, and when it escalates to
the review provider used to be hard-coded in ``_chat_json``. The pipeline now owns that choice; the
candidate listing, the prompt and the deterministic sequence verification stay ingestion code.
How: ``chat_complete`` is replaced by a scripted provider, so the tests compare the exact calls the
legacy chain and the pipeline make, and check the trace, the graceful degradation of ingestion and
the failure handling.

The ingestion-time chooser has no build to cancel: the legacy call carried no ``build_id`` and
never checked cancellation, and the pipeline path reproduces that exactly.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from app.corpus import corpus_build_manager as cbm
from app.corpus import corpus_builder as cb
from app.pipelines import manager as manager_module
from app.pipelines import store as store_module
from app.pipelines.corpus_page_markers import (
    PAGE_MARKER_FEATURE,
    compile_page_markers_pipeline,
)
from app.pipelines.defaults import built_in_assignment, built_in_pipeline
from app.pipelines.manager import pipeline_manager
from app.pipelines.service import PipelineService, pipeline_hash
from app.source import source_text

BUILT_IN = ("corpus.page_markers.current", 1)
REQUEST = {"provider": "ollama", "model": "primary-model"}
WITH_REVIEW = {**REQUEST, "_review_provider": {"provider": "ollama", "model": "review-model"}}
CANDIDATES = [
    {"id": 1, "text": "the argument continues", "before": "a heading", "after": "32"},
    {"id": 2, "text": "32", "before": "the argument continues", "after": "a closing line"},
    {"id": 3, "text": "- 33 -", "before": "a closing line", "after": "the next section"},
]
ANSWER = '{"page_marker_ids": [2, 3]}'
# Deterministic detection rejects this text ("too few candidates"), while the LLM candidate
# scan keeps four lines - enough for the model-assisted pass to run.
DEGRADE_TEXT = (
    "The argument opens here.\n"
    "32\n"
    "It continues across the page.\n"
    "vii\n"
    "The middle of the document is longer.\n"
    "9\n"
    "And it goes on to the conclusion."
)


@pytest.fixture
def traces(monkeypatch):
    saved = []
    monkeypatch.setattr(store_module.pipeline_store, "put_run", lambda trace: saved.append(trace) or trace)
    return saved


@pytest.fixture
def manager(tmp_path: Path):
    return cb.PdfCorpusBuildManager(cb.PdfCorpusRepository(tmp_path / "repo"), max_workers=1)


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
        "primary answers": {"primary-model": [ANSWER]},
        "review answers after primary retries": {"primary-model": ["no", "still no"], "review-model": [ANSWER]},
        "both fail": {"primary-model": ["no", "no"], "review-model": ["no", "no"]},
        "primary times out": {"primary-model": [TimeoutError("read timed out")], "review-model": [ANSWER]},
    }


def _choose(manager, request_):
    try:
        return manager.page_marker_chooser(request_)(CANDIDATES), None
    except ValueError as exc:
        return None, str(exc)


@pytest.mark.parametrize("scenario", sorted(_scenarios()))
@pytest.mark.parametrize("request_", [REQUEST, WITH_REVIEW], ids=["no-review", "review"])
def test_chooser_makes_the_legacy_chains_calls(monkeypatch, manager, traces, scenario, request_) -> None:
    replies = _scenarios()[scenario]
    pipeline_calls = _provider(monkeypatch, {model: list(items) for model, items in replies.items()})
    chosen, error = _choose(manager, request_)

    legacy_calls = _provider(monkeypatch, {model: list(items) for model, items in replies.items()})
    try:
        manager._chat_json(
            request_, pipeline_calls[0]["prompt"],
            response_model=cb.PageMarkerChoiceModel, max_tokens=1200,
            schema_name="page_marker_choice", attempts=2,
        )
        legacy_error = None
    except ValueError as exc:
        legacy_error = str(exc)

    assert pipeline_calls == legacy_calls
    assert pipeline_calls[0]["max_tokens"] == 1200
    assert error == legacy_error
    assert chosen == (None if legacy_error else [2, 3])
    # Every detection, answered or failed, is one trace.
    assert [trace.feature for trace in traces] == [PAGE_MARKER_FEATURE]


def test_built_in_compiles_and_is_assigned() -> None:
    pipeline = built_in_pipeline(*BUILT_IN)
    assert PipelineService().validate(pipeline).valid
    plan = compile_page_markers_pipeline(pipeline)
    assert (plan.entry.id, plan.fallback.id) == ("primary", "review")
    assignment = built_in_assignment(PAGE_MARKER_FEATURE)
    assert (assignment.pipeline_id, assignment.pipeline_version) == BUILT_IN
    assert pipeline_manager.runtime_support(pipeline) == {"supported": True, "adapter": PAGE_MARKER_FEATURE}


def test_review_provider_can_choose_first(monkeypatch, manager, traces) -> None:
    source = built_in_pipeline(*BUILT_IN)
    pipeline = source.model_copy(update={
        "pipeline_id": "corpus.page_markers.custom",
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
    calls = _provider(monkeypatch, {"review-model": [ANSWER]})
    chosen = manager.page_marker_chooser(WITH_REVIEW)(CANDIDATES)

    assert [call["model"] for call in calls] == ["review-model"]
    assert "ESCALATION REVIEW" not in str(calls[0]["prompt"])
    assert chosen == [2, 3]
    (trace,) = traces
    assert trace.pipeline_id == "corpus.page_markers.custom"


def test_unresolvable_pipeline_raises_without_a_model_call(monkeypatch, manager, traces) -> None:
    def broken(_feature):
        raise KeyError("corpus.page_markers.missing@9")

    monkeypatch.setattr(manager_module.pipeline_manager, "resolve", broken)
    calls = _provider(monkeypatch, {"primary-model": [ANSWER]})
    ask = manager.page_marker_chooser(REQUEST)

    with pytest.raises(RuntimeError) as excinfo:
        ask(CANDIDATES)

    assert calls == [] and traces == []
    assert "page marker choice pipeline is unavailable" in str(excinfo.value)


def test_ingestion_keeps_the_deterministic_result_when_the_pipeline_is_unresolvable(
    monkeypatch, tmp_path,
) -> None:
    def broken(_feature):
        raise KeyError("corpus.page_markers.missing@9")

    monkeypatch.setattr(manager_module.pipeline_manager, "resolve", broken)
    manager = cb.PdfCorpusBuildManager(cb.PdfCorpusRepository(tmp_path / "repo"), max_workers=1)
    detection_out: dict[str, object] = {}

    blocks, pages = source_text.prose_to_blocks(
        DEGRADE_TEXT, extraction_method="plain-text", detect_pages=True,
        detection_out=detection_out, page_llm=manager.page_marker_chooser(REQUEST),
    )

    assert detection_out.get("status") != "detected"
    assert "model-assisted detection failed" in str(detection_out.get("reason"))
    # Pages fall back to the word-count estimate; ingestion never stalls on the model.
    assert blocks and pages
