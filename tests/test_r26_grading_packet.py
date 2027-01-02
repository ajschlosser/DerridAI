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

"""R26: the grading packet proves what the grader actually saw.

Why: the grader historically received a silently reduced excerpt — at most 40
evidence entries and 3,500 characters each — with no retained record of the
delivery, and the saved same-model flag compared model strings alone, so
manual, automatic, and saved grades could judge the same configuration
inconsistently.

How: build_grading_packet declares every bound, retains the exact delivered
substring per entry, lists every exclusion with position and reason, keeps
the authoritative references unchanged, and records grader contract/model/
provider without credentials. One shared identity relation serves all three
grading paths. T26 acceptance: decisive words beyond character 3,500 and on
entry 41, an uncut control, and equal results across manual, automatic, and
reopened grades for same/different/unknown provider identities.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest
from app import llm_tools
from app.chroma_codecs import encode_metadata
from app.chroma_response_cache import (
    GRADE_IDENTITY_DIFFERENT,
    GRADE_IDENTITY_SAME,
    GRADE_IDENTITY_UNKNOWN,
    GRADING_PACKET_CONTRACT,
    grade_identity_relation,
    resolve_model_identity,
)
from app.chroma_store import ChromaStore
from app.models import RAGGradeRequest

DECISIVE = "DECISIVE WORDING BEYOND THE LIMIT"


def _evidence(count: int, *, long_first: bool = False,
              decisive_last: bool = False) -> list[dict]:
    """Build ``count`` evidence items; the first can carry a deep cut and the
    41st (index 40) can carry the decisive words beyond the entry limit."""
    items = []
    for index in range(count):
        text = f"passage-{index} " * 10
        if long_first and index == 0:
            text = "x" * 3600 + DECISIVE
        if decisive_last and index == 40:
            text += DECISIVE
        items.append({
            "evidence_id": f"E{index}",
            "inline_citation": f"(Author {index}, 1)",
            "collection": "books",
            "record": {
                "record_id": f"rec-{index}",
                "work": f"Work {index}",
                "document_author": f"Author {index}",
                "text": text,
            },
        })
    return items


# --- Packet bounds, exclusions, and order ----------------------------------


def test_packet_declares_bounds_and_cuts_entry_41_and_beyond() -> None:
    packet = llm_tools.build_grading_packet(
        question="What follows from the passage?",
        answer="A source-bound answer.",
        evidence=_evidence(45, decisive_last=True),
        provider="ollama",
        model="grader-model",
    )

    assert packet["contract"] == GRADING_PACKET_CONTRACT
    assert packet["bounds"]["evidence_entry_limit"] == llm_tools.GRADE_EVIDENCE_ENTRY_LIMIT == 40
    assert packet["bounds"]["evidence_char_limit"] == llm_tools.GRADE_EVIDENCE_CHAR_LIMIT == 3500
    # Delivered order is the input order, bounded at the declared entry limit.
    assert [item["position"] for item in packet["evidence"]] == list(range(40))
    # Entry 41 (index 40) and every later entry are excluded, in order, with
    # the reason and the unchanged authoritative references.
    assert [item["position"] for item in packet["exclusions"]] == list(range(40, 45))
    for excluded in packet["exclusions"]:
        assert excluded["reason"] == "evidence_entry_limit"
        assert excluded["record_id"] == f"rec-{excluded['position']}"
        assert excluded["evidence_id"] == f"E{excluded['position']}"
    # The decisive words placed on entry 41 never reach the retained packet:
    # an exclusion carries references and the reason, never the excluded text.
    assert DECISIVE not in json.dumps(packet)


def test_packet_recovers_the_exact_delivered_substring_with_an_uncut_control() -> None:
    evidence = _evidence(3, long_first=True)
    evidence[1]["record"]["text"] = "short enough to survive intact"
    packet = llm_tools.build_grading_packet(
        question="Q", answer="A", evidence=evidence, provider="ollama", model="m",
    )

    first = packet["evidence"][0]
    source = evidence[0]["record"]["text"]
    # The decisive words sit beyond character 3,500: the delivered substring
    # is exactly the declared cut, and the cut itself is disclosed.
    assert first["delivered_text"] == source[:3500]
    assert DECISIVE not in first["delivered_text"]
    assert first["truncated"] is True
    assert first["cut_at_char"] == 3500
    assert first["delivered_chars"] == 3500
    assert first["source_chars"] == len(source)
    # Uncut control: an entry inside the bound is delivered whole.
    second = packet["evidence"][1]
    assert second["truncated"] is False
    assert second["cut_at_char"] is None
    assert second["delivered_text"] == evidence[1]["record"]["text"]
    assert second["delivered_chars"] == second["source_chars"]
    # Authoritative references are unchanged by the cut.
    assert first["record_id"] == "rec-0"
    assert first["work"] == "Work 0"
    assert first["inline_citation"] == "(Author 0, 1)"
    assert first["document_author"] == "Author 0"
    assert first["collection"] == "books"


def test_prompt_is_rendered_from_the_packet_and_its_digest_verifies_it() -> None:
    packet = llm_tools.build_grading_packet(
        question="Q?", answer="A.", evidence=_evidence(2, long_first=True),
        provider="ollama", model="m",
    )
    prompt = llm_tools.render_grading_prompt(packet)

    # The rendered prompt carries the exact delivered substring and drops the
    # undeclared tail; the packet digests the exact bytes delivered.
    assert packet["evidence"][0]["delivered_text"] in prompt
    assert DECISIVE not in prompt
    assert packet["evidence"][0]["delivered_text"] + DECISIVE not in prompt
    packet["prompt_sha256"] = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    assert packet["prompt_sha256"] == hashlib.sha256(
        llm_tools.render_grading_prompt(packet).encode("utf-8")
    ).hexdigest()
    assert packet["prompt_contract"] == llm_tools.GRADING_PROMPT_CONTRACT


# --- Grader contract, model, provider, and credentials ----------------------


def test_packet_records_grader_identity_without_credentials(monkeypatch) -> None:
    monkeypatch.setattr(llm_tools, "resolve_model_identity", lambda *a, **k: {
        "status": "mutable_name", "revision": None, "limitation": "name only",
    })
    packet = llm_tools.build_grading_packet(
        question="Q", answer="A", evidence=[],
        provider="openai", model="gpt-x", base_url="https://example.test/v1",
    )
    serialized = json.dumps(packet)
    assert "api_key" not in serialized
    assert packet["grader"]["provider"] == "openai"
    assert packet["grader"]["base_url"] == "https://example.test/v1"
    assert packet["grader"]["credentials_recorded"] is False
    assert packet["grader"]["model_identity"]["status"] == "mutable_name"


def test_model_identity_prefers_an_immutable_revision_when_discoverable(monkeypatch) -> None:
    import app.chroma_response_cache as cache_module

    monkeypatch.setattr(cache_module, "_ollama_model_revision", lambda *a, **k: "sha256:abc123")
    identity = resolve_model_identity("ollama", "llama:latest")
    assert identity == {
        "status": "immutable_revision",
        "revision": "sha256:abc123",
        "limitation": None,
    }

    monkeypatch.setattr(cache_module, "_ollama_model_revision", lambda *a, **k: None)
    identity = resolve_model_identity("ollama", "llama:latest")
    assert identity["status"] == "mutable_name"
    assert identity["revision"] is None
    assert identity["limitation"]  # the limitation is disclosed, not hidden

    unknown = resolve_model_identity("ollama", "")
    assert unknown["status"] == "unknown"
    assert unknown["limitation"]

    openai_identity = resolve_model_identity("openai", "gpt-x")
    assert openai_identity["status"] == "mutable_name"
    assert openai_identity["limitation"]


# --- Identity semantics: one vocabulary for all three grading paths ---------


@pytest.mark.parametrize(
    ("provider", "model", "generation_provider", "generation_model", "expected"),
    [
        ("ollama", "m", "ollama", "m", GRADE_IDENTITY_SAME),
        ("openai", "m", "openai", "m", GRADE_IDENTITY_SAME),
        # Equal model names on different known providers are not one identity.
        ("openai", "m", "ollama", "m", GRADE_IDENTITY_DIFFERENT),
        ("ollama", "m", "openai", "m", GRADE_IDENTITY_DIFFERENT),
        # Different models are different regardless of provider.
        ("ollama", "m1", "ollama", "m2", GRADE_IDENTITY_DIFFERENT),
        # Unknown identity stays distinct from different.
        ("ollama", None, "ollama", "m", GRADE_IDENTITY_UNKNOWN),
        ("ollama", "m", "ollama", None, GRADE_IDENTITY_UNKNOWN),
        ("ollama", "m", None, "m", GRADE_IDENTITY_UNKNOWN),
        (None, "m", "ollama", "m", GRADE_IDENTITY_UNKNOWN),
        (None, None, None, None, GRADE_IDENTITY_UNKNOWN),
    ],
)
def test_identity_relation_is_consistent(provider, model, generation_provider,
                                         generation_model, expected) -> None:
    assert grade_identity_relation(
        provider, model, generation_provider, generation_model
    ) == expected


# --- run_rag_grade: manual, automatic, and reopened/saved paths -------------


class _CapturingChat:
    """Stands in for the structured-completion call; captures the prompt."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def __call__(self, **kwargs):
        self.prompts.append(str(kwargs.get("prompt") or ""))
        return {"overall": {"score": 8, "analysis": "ok"}, "summary": "done"}


class _FakeGradeStore:
    """Captures update_response_cache_grade calls (the manual/automatic seam)."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def update_response_cache_grade(self, record_id, grade, **kwargs):
        self.calls.append({"record_id": record_id, "grade": grade, **kwargs})
        return {"grades": [{**kwargs, "graded_at": "t"}], "updated_at": "t"}


@pytest.fixture
def captured_chat(monkeypatch):
    chat = _CapturingChat()
    monkeypatch.setattr(llm_tools, "structured_chat_complete", chat)
    monkeypatch.setattr(llm_tools, "resolve_model_identity", lambda *a, **k: {
        "status": "mutable_name", "revision": None, "limitation": "name only",
    })
    return chat


def _grade_body(**overrides) -> RAGGradeRequest:
    payload: dict[str, object] = {
        "question": "What follows from the passage?",
        "answer": "A source-bound answer.",
        "evidence": _evidence(3),
        "provider": "ollama",
        "model": "grader-model",
    }
    payload.update(overrides)
    return RAGGradeRequest.model_validate(payload)


def test_manual_grade_returns_the_packet_without_a_saved_record(captured_chat) -> None:
    result = llm_tools.run_rag_grade(_grade_body(), store=None)

    packet = result["grading_packet"]
    assert packet["contract"] == GRADING_PACKET_CONTRACT
    assert len(captured_chat.prompts) == 1
    # The delivered prompt is exactly what the packet describes.
    assert packet["evidence"][0]["delivered_text"] in captured_chat.prompts[0]
    # No generation identity was declared: unknown, never guessed.
    assert packet["identity"]["relation"] == GRADE_IDENTITY_UNKNOWN
    assert packet["identity"]["same_model_as_generation"] is False
    assert "warnings" not in packet


def test_automatic_grade_flags_self_grading_with_the_same_identity(captured_chat) -> None:
    store: Any = _FakeGradeStore()
    result = llm_tools.run_rag_grade(
        _grade_body(
            response_record_id="rag-response::job-1",
            generation_provider="ollama",
            generation_model="grader-model",
        ),
        store=store,
    )

    packet = result["grading_packet"]
    assert packet["identity"]["relation"] == GRADE_IDENTITY_SAME
    assert packet["identity"]["same_model_as_generation"] is True
    assert packet["warnings"]  # the warning accompanies the packet
    assert store.calls[0]["packet"]["contract"] == GRADING_PACKET_CONTRACT
    # The saved entry records the resolved grader model, not just the request.
    assert store.calls[0]["model"] == "grader-model"


def test_reopened_grade_uses_the_saved_generation_identity(captured_chat) -> None:
    # The batch/regrade path passes the saved response's own provider/model as
    # the generation identity; equal models on the same provider are a
    # self-grade, the same label on another provider is not.
    store: Any = _FakeGradeStore()
    same = llm_tools.run_rag_grade(
        _grade_body(
            response_record_id="rag-response::job-2",
            generation_provider="ollama",
            generation_model="grader-model",
        ),
        store=store,
    )
    different = llm_tools.run_rag_grade(
        _grade_body(
            response_record_id="rag-response::job-3",
            generation_provider="openai",
            generation_model="grader-model",
        ),
        store=store,
    )
    assert same["grading_packet"]["identity"]["relation"] == GRADE_IDENTITY_SAME
    assert different["grading_packet"]["identity"]["relation"] == GRADE_IDENTITY_DIFFERENT
    assert different["grading_packet"].get("warnings") is None


def test_unknown_generation_identity_is_consistent_across_paths(captured_chat) -> None:
    store: Any = _FakeGradeStore()
    for kwargs in (
        {},  # manual, nothing declared
        {"response_record_id": "rag-response::job-4"},  # saved, nothing declared
    ):
        result = llm_tools.run_rag_grade(_grade_body(**kwargs), store=store)
        assert result["grading_packet"]["identity"]["relation"] == GRADE_IDENTITY_UNKNOWN
        assert result["grading_packet"]["identity"]["same_model_as_generation"] is False


# --- The saved grade entry carries packet provenance ------------------------


class _GradeCollection:
    def __init__(self, record: dict, document: str = "answer") -> None:
        self.record = record
        self.document = document
        self.updates: list[dict] = []

    def get(self, *, ids=None, include=(), **kwargs):
        if ids is None:
            return {"ids": [], "documents": [], "metadatas": []}
        return {
            "ids": list(ids),
            "documents": [self.document],
            "metadatas": [encode_metadata(
                self.record, document_field="text", embedding_field="embedding"
            )],
        }

    def update(self, *, ids, metadatas):
        self.updates.append({"ids": list(ids), "metadatas": list(metadatas)})


def _store_with(collection) -> ChromaStore:
    store = object.__new__(ChromaStore)

    class _Client:
        def get_collection(self, *, name):
            assert name == "derridai_response_cache"
            return collection

    store._client = _Client()
    return store


def test_saved_grade_entry_retains_the_packet_and_relation() -> None:
    collection = _GradeCollection({
        "record_id": "rag-response::job-5",
        "question": "Q",
        "provider": "ollama",
        "model": "gen-model",
    })
    store = _store_with(collection)
    packet = llm_tools.build_grading_packet(
        question="Q", answer="A", evidence=[],
        provider="ollama", model="gen-model",
        generation_provider="ollama", generation_model="gen-model",
    )

    clean = store.update_response_cache_grade(
        "rag-response::job-5",
        {"overall": 8},
        provider="ollama",
        model="gen-model",
        generation_provider="ollama",
        generation_model="gen-model",
        packet=packet,
    )

    entry = clean["latest_grade"]
    assert entry["identity_relation"] == GRADE_IDENTITY_SAME
    assert entry["same_model_as_generation"] is True
    assert entry["packet"]["contract"] == GRADING_PACKET_CONTRACT
    assert clean["grades"][-1]["packet"]["contract"] == GRADING_PACKET_CONTRACT
    stored = collection.updates[0]["metadatas"][0]
    assert "grades" in stored


def test_saved_grade_falls_back_to_the_record_generation_identity() -> None:
    # A caller that omits the generation identity still compares against the
    # saved response's own provider/model (the pre-existing fallback).
    collection = _GradeCollection({
        "record_id": "rag-response::job-6",
        "question": "Q",
        "provider": "ollama",
        "model": "gen-model",
    })
    store = _store_with(collection)

    clean = store.update_response_cache_grade(
        "rag-response::job-6", {"overall": 7}, provider="ollama", model="gen-model",
    )

    entry = clean["latest_grade"]
    assert entry["generation_model"] == "gen-model"
    assert entry["identity_relation"] == GRADE_IDENTITY_SAME
    # No packet was supplied: the entry simply carries no packet.
    assert "packet" not in entry