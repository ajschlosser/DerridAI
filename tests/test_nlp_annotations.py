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

"""Deterministic POS/NER candidates: exact spans, hints only, stale when the text changes."""

import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app import nlp_annotations as nlp  # noqa: E402
from app.metadata_schema_profiles import nonfiction_schema  # noqa: E402


class Ent:
    def __init__(self, text, label, start):
        self.text, self.label_, self.start_char, self.end_char = text, label, start, start + len(text)


class Tok:
    def __init__(self, text, pos, idx, *, is_stop=False):
        self.text, self.pos_, self.idx, self.is_stop = text, pos, idx, is_stop


def _doc(text):
    ents = [Ent("Rousseau", "PER", text.index("Rousseau")), Ent("Geneva", "GPE", text.index("Geneva"))]
    toks, cursor = [], 0
    for word in text.split(" "):
        toks.append(Tok(word, "PROPN" if word[0].isupper() else "VERB", cursor))
        cursor += len(word) + 1
    return NS(ents=ents, __iter__=None), toks


class FakeDoc:
    def __init__(self, text):
        self.ents, self._toks = _doc(text)[0].ents, _doc(text)[1]

    def __iter__(self):
        return iter(self._toks)


TEXT = "Rousseau left Geneva quietly"
SCHEMA = NS(fields=[
    NS(name="position_holder", pos_tags=[], ner_tags=["PERSON"]),
    NS(name="place", pos_tags=[], ner_tags=["LOC"]),
    NS(name="terms", pos_tags=["PROPN"], ner_tags=[]),
    NS(name="plain", pos_tags=[], ner_tags=[]),
])


@pytest.fixture()
def fake_pipeline(monkeypatch):
    monkeypatch.setattr(nlp, "load_pipeline", lambda language: (lambda text: FakeDoc(text)))


def test_candidates_are_exact_substrings_and_aliases_are_mapped(fake_pipeline):
    record = {"text": TEXT, "region_language": ["English"]}
    result = nlp.annotate_record(record, SCHEMA)
    assert result["status"] == "ok" and "plain" not in result["fields"]
    for candidates in result["fields"].values():
        for c in candidates:
            assert TEXT[c["start"]:c["end"]] == c["text"]
    assert [c["text"] for c in result["fields"]["position_holder"]] == ["Rousseau"]  # PER -> PERSON
    assert [c["text"] for c in result["fields"]["place"]] == ["Geneva"]  # GPE satisfies LOC
    assert [c["text"] for c in result["fields"]["terms"]] == ["Rousseau", "Geneva"]


def test_nonfiction_evidence_semantics_do_not_generate_lexical_value_candidates(fake_pipeline):
    record = {"text": TEXT, "region_language": ["English"]}
    result = nlp.annotate_record(record, nonfiction_schema())

    # Evidence type/item values require passage-level interpretation. Raw POS/NER
    # spans are useful for source/entity fields but should not be offered as possible
    # values for these two semantic evidence fields.
    assert "evidence_types" not in result["fields"]
    assert "evidence_items" not in result["fields"]
    assert "sources_cited" in result["fields"]


def test_hints_go_stale_when_the_text_changes(fake_pipeline):
    record = {"text": TEXT, "region_language": ["English"]}
    nlp.annotate_record(record, SCHEMA)
    assert nlp.prompt_hints(record, ["position_holder"]) == {"position_holder": ["Rousseau"]}
    record["text"] = TEXT + " again"
    assert nlp.prompt_hints(record, ["position_holder"]) == {}


def test_readers_refuse_payloads_from_another_computation_identity(fake_pipeline):
    """The readers enforce the reuse gate's computation identity, not just its text binding.

    A payload written by a different engine generation or semantic-identity
    generation describes different analysis even when the annotation version
    and text binding match. Serving it as current would present stale surface
    forms; the readers must refuse it exactly as the gate refuses reuse.
    """
    record = {"text": TEXT, "region_language": ["English"]}
    nlp.annotate_record(record, SCHEMA)
    assert nlp.prompt_hints(record, ["position_holder"]) == {"position_holder": ["Rousseau"]}

    mutations = {
        "engine": "booknlp",
        "engine_version": "0.0.0-other-generation",
        "semantic_identity_version": nlp.SEMANTIC_IDENTITY_VERSION + 1,
    }
    for key, value in mutations.items():
        mutated = dict(record)
        mutated["nlp_candidates"] = {**record["nlp_candidates"], key: value}
        assert nlp.prompt_hints(mutated, ["position_holder"]) == {}, key
        assert nlp.current_field_candidates(mutated, {"position_holder"}) == {}, key


def test_structured_field_candidates_are_current_scoped_and_copied(fake_pipeline):
    record = {"text": TEXT, "region_language": ["English"]}
    result = nlp.annotate_record(record, SCHEMA)
    candidates = nlp.current_field_candidates(record, {"position_holder"})
    assert list(candidates) == ["position_holder"]
    assert candidates["position_holder"] == result["fields"]["position_holder"]

    candidates["position_holder"][0]["text"] = "mutated"
    assert record["nlp_candidates"]["fields"]["position_holder"][0]["text"] == "Rousseau"

    record["text"] = TEXT + " again"
    assert nlp.current_field_candidates(record, {"position_holder"}) == {}


def test_record_terms_are_exact_spans_computed_without_tagged_fields(fake_pipeline):
    record = {"text": TEXT, "region_language": ["English"]}
    result = nlp.annotate_record(record, NS(fields=[]))
    assert result["status"] == "ok" and result["fields"] == {}
    # Entities win over the PROPN run covering the same characters.
    assert [(t["text"], t["source"], t["tag"]) for t in result["terms"]] == [
        ("Rousseau", "ner", "PERSON"),
        ("Geneva", "ner", "GPE"),
    ]
    assert nlp.current_terms(record) == result["terms"]
    record["text"] = TEXT + " again"
    assert nlp.current_terms(record) is None


def test_annotations_current_gates_reuse_on_text_schema_and_language(fake_pipeline):
    record = {"text": TEXT, "region_language": ["English"]}
    nlp.annotate_record(record, SCHEMA)
    assert nlp.annotations_current(record, SCHEMA)

    record["text"] = TEXT + " again"
    assert not nlp.annotations_current(record, SCHEMA)
    record["text"] = TEXT

    retagged = NS(fields=[
        NS(name="position_holder", pos_tags=[], ner_tags=["PERSON", "ORG"]),
    ])
    assert not nlp.annotations_current(record, retagged)
    assert not nlp.annotations_current(record, SCHEMA, language="French")
    assert nlp.annotations_current(record, SCHEMA)


def test_unavailable_annotations_are_retried_never_reused(monkeypatch):
    monkeypatch.setattr(nlp, "load_pipeline", lambda language: None)
    record = {"text": TEXT, "region_language": ["English"]}
    result = nlp.annotate_record(record, SCHEMA)
    assert result["status"] == "unavailable"
    # A model that was missing at annotation time may be installed now.
    assert not nlp.annotations_current(record, SCHEMA)


def test_truncated_annotation_reports_its_partial_coverage(fake_pipeline):
    # 13-char units so the 20000-char cut lands mid-word, never on a space.
    record = {"text": "RousseauGeneva " * 1600, "region_language": ["English"]}
    assert len(record["text"]) > nlp.MAX_TEXT_CHARS
    result = nlp.annotate_record(record, SCHEMA)
    assert result["status"] == "ok"
    assert result["truncated"] is True
    summary = nlp.annotation_run_summary([result])
    assert summary["records_truncated"] == 1


def test_gate_rejects_annotations_bound_to_another_model(fake_pipeline, monkeypatch):
    # A dedicated pack installed after a fallback-model annotation was
    # stored: the reuse gate must compare the effective model, so the
    # fallback result is recomputed instead of surviving the install.
    record = {"text": TEXT, "region_language": ["German"]}
    monkeypatch.setattr(
        nlp, "_model_name", lambda language: "xx_ent_wiki_sm (multilingual fallback)"
    )
    nlp.annotate_record(record, SCHEMA)
    assert nlp.annotations_current(record, SCHEMA)

    monkeypatch.setattr(nlp, "_model_name", lambda language: "spacy-de-deep (language pack)")
    assert not nlp.annotations_current(record, SCHEMA)
    nlp.annotate_record(record, SCHEMA)
    assert nlp.annotations_current(record, SCHEMA)
    assert record["nlp_candidates"]["model"] == "spacy-de-deep (language pack)"


def test_cold_model_resolution_mirrors_the_loader_priority(monkeypatch):
    """A cold lookup answers the model loading would select, not just the configured default.

    External review F3: the loader gives an installed managed pack precedence
    over the bundled default. A cold resolver that skipped the pack would key
    and gate layer reuse against a model the engine never actually runs.
    """
    from app import document_nlp_packs as packs

    monkeypatch.setattr(nlp, "_loaded_names", {})
    monkeypatch.delenv("SPACY_MODEL_EN", raising=False)

    # No pack installed: the bundled default is the first candidate.
    monkeypatch.setattr(packs, "installed_spacy_model", lambda language: None)
    assert nlp._model_name("en") == nlp.DEFAULT_MODELS["en"]

    # A managed pack installed: the pack outranks the bundled default.
    monkeypatch.setattr(
        packs,
        "installed_spacy_model",
        lambda language: ("/models/en", "managed-en-pack (language pack)"),
    )
    assert nlp._model_name("en") == "managed-en-pack (language pack)"

    # An explicit override outranks the pack.
    monkeypatch.setenv("SPACY_MODEL_EN", "explicit-override-model")
    assert nlp._model_name("en") == "explicit-override-model"


def test_pack_activation_invalidates_default_model_memo_candidates(monkeypatch):
    """The within-build memo follows the loader's real candidate priority.

    The reviewer's scenario: annotate under the bundled default, activate a
    managed English pack, then consult the memo before any model is loaded.
    The loader would now select the pack, so the stored default-model
    candidates are not the current computation and must recompute — and a
    later pack removal restores the default (external review F3).
    """
    from app import document_nlp_packs as packs

    monkeypatch.setattr(nlp, "load_pipeline", lambda language: (lambda text: FakeDoc(text)))
    monkeypatch.setattr(nlp, "_loaded_names", {})
    monkeypatch.delenv("SPACY_MODEL_EN", raising=False)
    monkeypatch.setattr(packs, "installed_spacy_model", lambda language: None)

    record = {"text": TEXT, "region_language": ["English"]}
    nlp.annotate_record(record, SCHEMA)
    assert record["nlp_candidates"]["model"] == nlp.DEFAULT_MODELS["en"]
    assert nlp.annotations_current(record, SCHEMA)

    # The managed pack is activated after the annotation was stored.
    monkeypatch.setattr(
        packs,
        "installed_spacy_model",
        lambda language: ("/models/en", "managed-en-pack (language pack)"),
    )
    assert not nlp.annotations_current(record, SCHEMA)
    nlp.annotate_record(record, SCHEMA)
    assert record["nlp_candidates"]["model"] == "managed-en-pack (language pack)"
    assert nlp.annotations_current(record, SCHEMA)

    # Removing the pack restores the bundled default as the effective model.
    monkeypatch.setattr(packs, "installed_spacy_model", lambda language: None)
    assert not nlp.annotations_current(record, SCHEMA)


def test_gate_rejects_after_engine_version_change(fake_pipeline, monkeypatch):
    record = {"text": TEXT, "region_language": ["English"]}
    monkeypatch.setattr(nlp, "_engine_version", lambda: "3.8.7")
    nlp.annotate_record(record, SCHEMA)
    assert nlp.annotations_current(record, SCHEMA)
    monkeypatch.setattr(nlp, "_engine_version", lambda: "3.9.0")
    assert not nlp.annotations_current(record, SCHEMA)


def test_gate_rejects_when_the_model_package_version_changes(fake_pipeline, monkeypatch):
    # Same reported model name, upgraded distribution: the annotation output
    # can differ, so the package version is part of the computation binding.
    record = {"text": TEXT, "region_language": ["English"]}
    monkeypatch.setattr(nlp, "_model_version", lambda name: "3.8.0")
    nlp.annotate_record(record, SCHEMA)
    assert nlp.annotations_current(record, SCHEMA)
    monkeypatch.setattr(nlp, "_model_version", lambda name: "3.9.0")
    assert not nlp.annotations_current(record, SCHEMA)


def test_gate_rejects_when_semantic_identity_version_changes(fake_pipeline, monkeypatch):
    # Term identity keys are derived under SEMANTIC_IDENTITY_VERSION; a
    # bump must not let old identity keys ride along as current.
    record = {"text": TEXT, "region_language": ["English"]}
    nlp.annotate_record(record, SCHEMA)
    assert nlp.annotations_current(record, SCHEMA)
    monkeypatch.setattr(nlp, "SEMANTIC_IDENTITY_VERSION", 99)
    assert not nlp.annotations_current(record, SCHEMA)


def test_gate_rejects_when_text_outgrows_the_annotated_prefix(fake_pipeline):
    # The digest covers only the first MAX_TEXT_CHARS. A grown tail keeps
    # the prefix digest, so length must bind too: without it a
    # truncated=False annotation is presented as complete coverage.
    # Exactly MAX_TEXT_CHARS, and it must contain the fixture's entity names.
    record = {"text": "Rousseau left Geneva quietly. " * 666 + "Rousseau left Geneva",
              "region_language": ["English"]}
    assert len(record["text"]) == nlp.MAX_TEXT_CHARS
    result = nlp.annotate_record(record, SCHEMA)
    assert result["truncated"] is False
    assert nlp.annotations_current(record, SCHEMA)

    record["text"] += "a"
    assert result["truncated"] is False  # the stored payload still claims full coverage
    assert not nlp.annotations_current(record, SCHEMA)


def test_readers_reject_legacy_versions_and_grown_text():
    # A pre-version payload (no version/length binding) must not be served
    # as current by the bounded readers.
    legacy = {
        "status": "ok",
        "text_sha256": nlp.text_digest(TEXT),
        "fields": {},
        "terms": [],
    }
    record = {"text": TEXT, "nlp_candidates": legacy}
    assert nlp.current_terms(record) is None
    assert nlp.current_field_candidates(record) == {}
    assert nlp.prompt_hints(record, ["position_holder"]) == {}

    # A versioned payload whose text grew past the annotated prefix: the
    # prefix digest still matches, the length binding must refuse.
    payload = {
        "status": "ok",
        "version": nlp.ANNOTATION_VERSION,
        "text_sha256": nlp.text_digest("mot " * 5000),
        "text_length": nlp.MAX_TEXT_CHARS,
        "fields": {},
        "terms": [],
    }
    record = {"text": "mot " * 5000 + "a", "nlp_candidates": payload}
    assert nlp.current_terms(record) is None
    assert nlp.current_field_candidates(record) == {}


def test_missing_model_is_reported_not_silently_empty(monkeypatch):
    monkeypatch.setattr(nlp, "load_pipeline", lambda language: None)
    record = {"text": TEXT, "region_language": ["fr"]}
    result = nlp.annotate_record(record, SCHEMA)
    assert result["status"] == "unavailable" and result["reason"] == "model_not_installed"
    assert nlp.prompt_hints(record, ["position_holder"]) == {}


def test_unsupported_language_and_untagged_schemas_are_skipped():
    assert nlp.annotate_record({"text": TEXT, "region_language": ["Klingon"]}, SCHEMA)["reason"] == "language_not_supported"
    assert nlp.annotate_record({"text": " "}, NS(fields=[NS(name="x", pos_tags=[], ner_tags=[])]))["status"] == "skipped"
    assert nlp.language_code("Français") == "fr" and nlp.language_code("en-US") == "en"


def test_english_french_and_latin_have_bundled_default_models():
    assert nlp.DEFAULT_MODELS == {
        "en": "en_core_web_sm",
        "fr": "fr_core_news_sm",
        "la": "la_core_web_sm",
    }


@pytest.mark.parametrize("hobbes_label", ["PERSON", "GPE"])
def test_person_candidates_follow_provider_tags_not_capitalization(monkeypatch, hobbes_label):
    text = "Rousseau argues, against Hobbes, that Geneva is not Paris."
    doc = FakeDoc(text)
    doc.ents = [
        Ent("Rousseau", "PERSON", text.index("Rousseau")),
        Ent("Hobbes", hobbes_label, text.index("Hobbes")),
        Ent("Geneva", "GPE", text.index("Geneva")),
    ]
    monkeypatch.setattr(nlp, "load_pipeline", lambda language: lambda text: doc)
    result = nlp.annotate_record({"text": text, "region_language": ["English"]}, SCHEMA)
    names = [candidate["text"] for candidate in result["fields"]["position_holder"]]
    assert names == (["Rousseau", "Hobbes"] if hobbes_label == "PERSON" else ["Rousseau"])


def test_real_spacy_pipeline_when_installed(monkeypatch):
    spacy = pytest.importorskip("spacy")
    try:
        pipeline = spacy.load(nlp.DEFAULT_MODELS["en"], exclude=["parser"])
    except OSError:
        pytest.skip("English model not installed")
    monkeypatch.setattr(nlp, "load_pipeline", lambda language: pipeline)
    record = {"text": "Rousseau argues, against Hobbes, that Geneva is not Paris.", "region_language": ["English"]}
    result = nlp.annotate_record(record, SCHEMA)
    expected = [
        {"start": ent.start_char, "end": ent.end_char, "text": ent.text, "source": "ner", "tag": "PERSON"}
        for ent in pipeline(record["text"]).ents if ent.label_ == "PERSON"
    ]
    assert expected and result["status"] == "ok"
    assert result["fields"]["position_holder"] == expected



def test_pos_candidates_drop_function_word_only_runs(monkeypatch):
    class StopDoc:
        ents = []

        def __iter__(self):
            return iter([
                Tok("the", "DET", 0, is_stop=True),
                Tok("argument", "NOUN", 4, is_stop=False),
            ])

    monkeypatch.setattr(nlp, "load_pipeline", lambda language: (lambda text: StopDoc()))
    schema = NS(fields=[NS(name="label", pos_tags=["DET"], ner_tags=[])])
    record = {"text": "the argument", "region_language": ["English"]}
    result = nlp.annotate_record(record, schema)
    assert "label" not in result["fields"]


def test_annotation_run_summary_names_spacy_model_and_language(fake_pipeline, monkeypatch):
    monkeypatch.setattr(nlp, "_engine_version", lambda: "3.8.7")
    records = [
        {"text": TEXT, "region_language": ["Français"]},
        {"text": TEXT, "region_language": ["Français"]},
    ]
    results = [nlp.annotate_record(record, SCHEMA) for record in records]
    summary = nlp.annotation_run_summary(results)
    assert summary["status"] == "ok"
    assert summary["engine"] == "spacy"
    assert summary["engine_version"] == "3.8.7"
    assert summary["languages"] == ["fr"]
    assert summary["records_annotated"] == 2
