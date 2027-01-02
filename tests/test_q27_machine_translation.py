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

"""Q27 / T35: machine-translated documentary evidence carries its disclosure.

The suite pins the surfaces the finding and owner ruling D20 require:

- the disclosure contract (``corpus_models``): a closed method vocabulary on
  the document manifest, clear refusal of out-of-vocabulary values,
  Record-level resolution, and renderers that never invent a method or an
  attribution — a missing method stays unknown;
- consumer visibility (``rag``): the disclosure rides the deterministic
  evidence envelope and the evidence items, so evidence selection cannot drop
  a known machine-translation label, and a prompt metadata policy cannot
  switch it off;
- separation: derived query translation (the French research query) and the
  interface locale run independently of the documentary disclosure, and
  neither may feed it;
- the chain (worker K): the disclosure survives import → segmentation →
  metadata review → citation — manifest inheritance into every Record, the
  review-path field lists, the schema declaration behind the document-metadata
  patch, and the citation rendering that carries the disclosure (D20).

The companion changes the wave-5-J report listed outside its file ownership
have landed (segmentation inheritance line, ``corpus_metadata`` field lists,
``metadata_schema.DOCUMENT_FIELDS``, ``corpus_citations`` rendering); each hop
below is pinned by a test. The work-wide reviewer path (``work_metadata``)
already flowed before the chain landed and stays pinned.
"""
from __future__ import annotations

import pytest
from app.corpus.corpus_models import (
    TRANSLATION_METHODS,
    DocumentManifestModel,
    normalize_translation_method,
    translation_disclosure,
    translation_disclosure_text,
)
from app.field_assertions import (
    confirm_absence,
    create_inherited_assertion,
    current_assertion_by_name,
)
from app.models import PdfAssetMetadataPatch, RAGPromptMetadataPolicy, RAGRunRequest
from app.rag import _context_string, run_rag_pipeline
from pydantic import ValidationError


def _base_record(**overrides) -> dict:
    record = {
        "record_id": "book-00001",
        "work": "De la grammatologie",
        "document_author": "Jacques Derrida",
        "text": "Il n'y a pas de hors-texte.",
        "document_language": ["fr"],
    }
    record.update(overrides)
    return record


def _declared_record(**declared) -> dict:
    """A Record whose documentary fields arrive as inherited assertions.

    ``create_inherited_assertion`` is the mechanism the segmentation step uses
    for manifest inheritance, so the fixture has the shape the evidence path
    really receives.
    """
    record = _base_record()
    for field, value in declared.items():
        create_inherited_assertion(record, field, value, reason="Test fixture declaration.")
    return record


# --- The disclosure contract: declared states --------------------------------


def test_manifest_accepts_each_identified_method_and_round_trips():
    for method in TRANSLATION_METHODS:
        manifest = DocumentManifestModel.model_validate(
            {"title": "De la grammatologie", "translation_method": method}
        )
        assert manifest.translation_method == method
        # The dumped form is what the build persists and revalidates.
        dumped = manifest.model_dump(mode="json")
        assert dumped["translation_method"] == method
        assert DocumentManifestModel.model_validate(dumped).translation_method == method


def test_manifest_refuses_out_of_vocabulary_method():
    # A translation flag alone cannot identify the method, and an invented or
    # mistyped one is a validation failure at the manifest boundary — never a
    # silent drop and never a guess.
    for bad in ("gpt-4o-mini", "Google Translate", "perhaps", True, 42):
        with pytest.raises(ValidationError):
            DocumentManifestModel.model_validate({"translation_method": bad})


def test_missing_method_stays_unknown_and_is_never_invented():
    manifest = DocumentManifestModel.model_validate({"title": "T"})
    assert manifest.translation_method is None
    assert normalize_translation_method(None) is None
    assert normalize_translation_method("   ") is None
    with pytest.raises(ValueError, match="original"):
        normalize_translation_method("robot")

    # A translation declared with no method stays unknown end to end.
    disclosure = translation_disclosure(_declared_record(document_is_translation=True))
    assert disclosure["status"] == "unknown"
    assert disclosure["method"] is None
    assert translation_disclosure_text(disclosure) == "Translation declared; method unknown."


def test_undeclared_translation_status_adds_no_disclosure():
    # Omitted is not a state: a Record that declares nothing about translation
    # renders no disclosure instead of asserting "original" or "unknown".
    disclosure = translation_disclosure(_base_record())
    assert disclosure["declared"] is False
    assert disclosure["status"] is None
    assert translation_disclosure_text(disclosure) == ""


def test_original_declaration_resolves():
    declared = translation_disclosure(_declared_record(translation_method="original"))
    assert declared["status"] == "original"
    assert (
        translation_disclosure_text(declared)
        == "Text in its original language; not a translation."
    )
    # The flag alone can identify originality (not a method): "not a
    # translation" is a declaration, so it resolves to the original state.
    flagged = translation_disclosure(_declared_record(document_is_translation=False))
    assert flagged["status"] == "original"
    assert flagged["method"] is None


def test_human_translation_names_only_declared_attribution():
    disclosure = translation_disclosure(_declared_record(
        translation_method="human_translation",
        translator="Marion Brault",
        original_title="De la grammatologie",
        original_language=["fr"],
    ))
    text = translation_disclosure_text(disclosure)
    assert "Human translation." in text
    assert "Translated by Marion Brault." in text
    assert "Original: De la grammatologie." in text
    assert "Original language: fr." in text
    # With no translator declared, none is invented.
    bare = translation_disclosure(_declared_record(translation_method="human_translation"))
    assert "Translated by" not in translation_disclosure_text(bare)


def test_known_machine_translation_keeps_label_and_invents_no_attribution():
    record = _declared_record(
        translation_method="machine_translation",
        original_language="fr",
    )
    disclosure = translation_disclosure(record)
    assert disclosure["method"] == "machine_translation"
    assert disclosure["status"] == "machine_translation"
    text = translation_disclosure_text(disclosure)
    assert text.startswith("Machine-translated text; not the author's original wording.")
    assert "Original language: fr." in text
    # No translator was declared: the disclosure must not invent one, and the
    # work's authorship stays with the original author.
    assert disclosure["translator"] == ""
    assert "Translated by" not in text
    assert record["document_author"] == "Jacques Derrida"


# --- Excluded representations stay visible ------------------------------------


def test_contradictory_declarations_surface_as_visible_issues():
    original_but_translated = translation_disclosure(_declared_record(
        translation_method="original",
        document_is_translation=True,
    ))
    assert original_but_translated["issues"]
    # Both declarations stay faithful; the contradiction is reported, not
    # silently resolved by picking a winner.
    assert original_but_translated["method"] == "original"
    assert original_but_translated["translation_flag"] is True
    assert "Disclosure review needed" in translation_disclosure_text(original_but_translated)

    machine_but_not_translated = translation_disclosure(_declared_record(
        translation_method="machine_translation",
        document_is_translation=False,
    ))
    assert machine_but_not_translated["issues"]
    assert machine_but_not_translated["translation_flag"] is False


def test_out_of_contract_method_value_is_surfaced_not_silently_normalized():
    disclosure = translation_disclosure({"translation_method": "gpt-4o-mini"})
    assert disclosure["method"] is None
    assert disclosure["declared"] is True
    assert any("outside the disclosure vocabulary" in issue for issue in disclosure["issues"])
    # The renderer shows the refusal instead of a method sentence.
    text = translation_disclosure_text(disclosure)
    assert "outside the disclosure vocabulary" in text
    assert "Machine-translated" not in text


def test_excluded_representation_cannot_silently_enter_evidence():
    # The Record still enters evidence — dropping it would hide scholarly
    # content — but its out-of-contract declaration is visible, never silent.
    record = _base_record(translation_method="google-translate")
    context, _, evidence = _context_string(
        [{"record": record, "collection": "corpus"}],
        record_char_limit=12000,
        total_char_limit=120000,
    )
    assert "outside the disclosure vocabulary" in context
    assert translation_disclosure(evidence[0]["record"])["method"] is None


# --- Record-level resolution order -------------------------------------------


def test_record_resolution_prefers_the_selected_assertion():
    # A top-level projection and a selected assertion disagree: the selected
    # FieldAssertion is authoritative.
    record = _base_record(translation_method="machine_translation")
    create_inherited_assertion(record, "translation_method", "human_translation", reason="Fixture.")
    assert translation_disclosure(record)["method"] == "human_translation"
    assert current_assertion_by_name(record, "translation_method") is not None

    # A reviewer-confirmed absence resolves to no declared value.
    confirmed = _base_record(translation_method="machine_translation")
    confirm_absence(confirmed, "translation_method", reason="Fixture.")
    assert translation_disclosure(confirmed)["method"] is None

    # No assertion bucket: the top-level projection is the fallback.
    assert (
        translation_disclosure(_base_record(translation_method="machine_translation"))["method"]
        == "machine_translation"
    )


def test_work_wide_reviewer_declaration_flows_to_records_today():
    # The generic work-metadata path of the real segmentation step carries a
    # reviewer's work-wide declaration into every Record without any edit to
    # the inheritance list (the manifest top-level companion is a separate,
    # reported one-liner).
    from app.corpus.corpus_segmentation import _apply_manifest_metadata

    record = _base_record()
    _apply_manifest_metadata(record, {
        "work_metadata": {"translation_method": "machine_translation"},
    })
    disclosure = translation_disclosure(record)
    assert disclosure["method"] == "machine_translation"
    assert disclosure["status"] == "machine_translation"


def test_document_metadata_patch_accepts_the_declared_method():
    # The DOCUMENT_FIELDS declaration (worker K) opened the review boundary:
    # the document-metadata patch accepts the method, and the manifest model
    # validates it against the closed vocabulary on the way through.
    from app.corpus.corpus_manifest_workflow import _validated_document_metadata

    assert _validated_document_metadata({"translation_method": "machine_translation"}) == {
        "translation_method": "machine_translation",
    }


# --- Consumer visibility: the evidence envelope -------------------------------


def test_machine_translation_label_survives_evidence_selection():
    record = _declared_record(
        translation_method="machine_translation",
        original_language="fr",
    )
    context, _, evidence = _context_string(
        [{"record": record, "collection": "corpus"}],
        record_char_limit=12000,
        total_char_limit=120000,
    )
    assert (
        "translation_disclosure=Machine-translated text; not the author's original wording. "
        "Original language: fr."
    ) in context
    item = evidence[0]
    # The disclosure is a pure function of the Record, so the item's attached
    # Record resolves to exactly what the envelope stated.
    assert translation_disclosure(item["record"])["method"] == "machine_translation"
    # The label round-trips with the Record: authorship is unchanged and no
    # translator was invented.
    assert item["record"]["document_author"] == "Jacques Derrida"
    assert "Derrida" in item["full_citation"]
    assert "trans." not in item["full_citation"]


def test_disclosure_cannot_be_switched_off_by_prompt_metadata_policy():
    record = _declared_record(translation_method="machine_translation")
    policy = RAGPromptMetadataPolicy(evidence=[], context=[], record=[])
    context, _, _ = _context_string(
        [{"record": record, "collection": "corpus"}],
        record_char_limit=12000,
        total_char_limit=120000,
        prompt_metadata=policy,
    )
    assert "translation_disclosure=Machine-translated" in context


def test_record_without_declaration_has_no_disclosure_line():
    context, _, _ = _context_string(
        [{"record": _base_record(), "collection": "corpus"}],
        record_char_limit=12000,
        total_char_limit=120000,
    )
    assert "translation_disclosure=" not in context


# --- Separation: derived query translation vs documentary disclosure ----------


class _FrenchCorpusStore:
    """Minimal lexical store: one French collection holding one Record."""

    def __init__(self, record: dict):
        self._record = record
        self.received_query = ""

    def list_stores(self):
        return [{
            "name": "corpus",
            "count": 1,
            "collection_role": "general",
            "language_codes": ["fr"],
        }]

    def lexical_search(self, name, query, limit):
        assert name == "corpus"
        self.received_query = query
        return [{
            "id": "row-1",
            "record": self._record,
            "distance": None,
            "relevance": 0.8,
        }]


def _french_dry_run(monkeypatch, record: dict) -> dict:
    store = _FrenchCorpusStore(record)

    def fake_decomposition(**kwargs):
        # The derived French query the QUERY_TEMPLATE contract requires, even
        # when the original prompt is English.
        return {
            "prompt_query": "What is the trace?",
            "prompt_query_fr": "Qu'est-ce que la trace ?",
            "response_language": "fr",
        }

    monkeypatch.setattr("app.rag.structured_chat_complete", fake_decomposition)
    request = RAGRunRequest(
        prompt="What is the trace?",
        pipeline_id="research.current",
        pipeline_version=1,
        source_collection="corpus",
        locales=["fr"],
        search_types=["lexical"],
        k=1,
        fetch_k=1,
        reranker="none",
        query_decomposition=True,
        model="test-model",
    )
    return run_rag_pipeline(request, store, stop_after_context=True)


def test_translated_query_runs_independently_of_documentary_disclosure(monkeypatch):
    record = _declared_record(
        translation_method="machine_translation",
        original_language="fr",
    )
    result = _french_dry_run(monkeypatch, record)

    # The derived query translation ran on its own channel: the French-only
    # collection was searched with the derived French query and the answer
    # language is French.
    assert result["query_metadata"]["prompt_query_fr"] == "Qu'est-ce que la trace ?"
    assert result["query_metadata"]["response_language"] == "fr"
    # The documentary disclosure reflects only what the Record declares — the
    # translated query neither replaced nor colored it.
    evidence = result["evidence"][0]
    disclosure = translation_disclosure(evidence["record"])
    assert disclosure["method"] == "machine_translation"
    assert disclosure["status"] == "machine_translation"


def test_translated_query_does_not_create_documentary_disclosure(monkeypatch):
    # A Record that declares nothing about translation stays without a
    # disclosure even when the research query is translated and the answer is
    # French: query-side translation never fabricates documentary provenance.
    result = _french_dry_run(monkeypatch, _base_record())
    assert result["query_metadata"]["prompt_query_fr"] == "Qu'est-ce que la trace ?"
    disclosure = translation_disclosure(result["evidence"][0]["record"])
    assert disclosure["declared"] is False
    assert disclosure["status"] is None


# --- Source-level intake surface ----------------------------------------------


def test_source_intake_accepts_the_disclosure_field_name():
    # MANIFEST_FIELDS membership opens the reviewer's source-level patch; the
    # value is validated against the closed vocabulary at the manifest
    # boundary. Unknown fields are still refused.
    patch = PdfAssetMetadataPatch(metadata={"translation_method": "machine_translation"})
    assert patch.metadata["translation_method"] == "machine_translation"
    with pytest.raises(ValidationError, match="shoe_size"):
        PdfAssetMetadataPatch(metadata={"shoe_size": "44"})


# --- The chain: import → segmentation → metadata review → citation -----------


def test_manifest_top_level_method_inherits_into_every_record():
    # Hop 1 (corpus_segmentation): a manifest top-level declaration inherits
    # into every Record like its siblings — the same mechanism the work-wide
    # reviewer path uses, so the declaration is not trapped in the manifest.
    from app.corpus.corpus_segmentation import _apply_manifest_metadata

    record = _base_record()
    _apply_manifest_metadata(record, {
        "translation_method": "machine_translation",
        "document_is_translation": True,
        "original_language": "fr",
    })
    assertion = current_assertion_by_name(record, "translation_method")
    assert assertion is not None
    assert assertion.value == "machine_translation"
    disclosure = translation_disclosure(record)
    assert disclosure["method"] == "machine_translation"
    assert disclosure["status"] == "machine_translation"
    # Segmentation projects assertions, so the Record itself states the method.
    assert record["translation_method"] == "machine_translation"


def test_review_path_field_lists_carry_the_method():
    # Hop 2 (corpus_metadata): the review-path field lists carry the method.
    # The manifest-inherited list drives the editable-field set, the
    # manifest-override semantics and the reserved-name registry.
    from app.corpus.corpus_metadata import (
        ALLOWED_METADATA_FIELDS,
        FIXED_HUMAN_EDITABLE_METADATA_FIELDS,
        FIXED_RECORD_METADATA_FIELDS,
        MANIFEST_INHERITED_FIELDS,
    )
    from app.metadata.metadata_schema import RESERVED_NAMES

    assert "translation_method" in ALLOWED_METADATA_FIELDS
    assert "translation_method" in MANIFEST_INHERITED_FIELDS
    # The fixed policy sets derive from the manifest-inherited list…
    assert "translation_method" in FIXED_RECORD_METADATA_FIELDS
    assert "translation_method" in FIXED_HUMAN_EDITABLE_METADATA_FIELDS
    # …and the name is reserved: a schema field can never shadow it.
    assert "translation_method" in RESERVED_NAMES


def test_record_level_override_seals_against_later_manifest_changes():
    # Hop 2 (review path behavior): a record-level human override of the
    # inherited method — recorded through the assertion contract exactly as
    # the review action does it for manifest-inherited fields — survives a
    # later manifest change, like its bibliographic siblings.
    from app.corpus.corpus_segmentation import _apply_manifest_metadata
    from app.field_assertions import create_human_assertion, project_record_assertions

    record = _base_record()
    _apply_manifest_metadata(record, {"translation_method": "machine_translation"})
    inherited = current_assertion_by_name(record, "translation_method")
    create_human_assertion(
        record,
        "translation_method",
        "human_translation",
        supersedes=inherited,
        override=True,
        method="human_record_override",
        reason="Human record-level override of inherited document metadata.",
    )
    project_record_assertions(record)
    assert translation_disclosure(record)["method"] == "human_translation"

    # A later manifest edit cannot replace the human decision.
    _apply_manifest_metadata(record, {"translation_method": "machine_translation"})
    assert translation_disclosure(record)["method"] == "human_translation"


def test_document_field_declaration_carries_identity_and_default_policy():
    # Hop 3 (metadata_schema): the declaration gives the field its stable
    # identity and a default policy. The method is never required: an
    # undeclared method is omitted, not a failure, and must not block
    # evidence or publication.
    from app.metadata.metadata_schema import DOCUMENT_FIELDS, default_document_fields

    assert DOCUMENT_FIELDS["translation_method"] == "derridai.document.translation_method"
    policies = {policy.name: policy for policy in default_document_fields()}
    assert policies["translation_method"].required_for == []
    assert policies["translation_method"].field_id == "derridai.document.translation_method"


def test_document_metadata_patch_refuses_an_out_of_vocabulary_method():
    # The closed vocabulary is enforced at the review boundary too: an
    # invented or mistyped method is a clear refusal, never a silent drop.
    from app.corpus.corpus_manifest_workflow import _validated_document_metadata

    with pytest.raises(ValueError, match="translation_method"):
        _validated_document_metadata({"translation_method": "gpt-4o-mini"})


def test_machine_translation_citation_carries_the_disclosure():
    # Hop 4 (corpus_citations): a citation of a disclosed machine translation
    # carries the disclosure (D20). The in-text form stays compact — MLA
    # in-text citations carry no notes — and no translator is invented when
    # none was declared.
    from app.corpus.corpus_citations import _citation_strings, mla_works_cited_entry

    record = _declared_record(
        translation_method="machine_translation",
        original_language="fr",
    )
    inline, full = _citation_strings(record)
    assert "Machine-translated text; not the author's original wording." in full
    assert "Original language: fr." in full
    assert "Machine-translated" not in inline
    assert "trans." not in full
    # The Works Cited entry carries the same disclosure.
    assert "Machine-translated text" in mla_works_cited_entry(record)


def test_human_translation_citation_names_only_declared_attribution():
    from app.corpus.corpus_citations import _citation_strings

    record = _declared_record(
        translation_method="human_translation",
        translator="Marion Brault",
        original_language="fr",
    )
    _, full = _citation_strings(record)
    assert "Human translation." in full
    assert "Translated by Marion Brault." in full
    assert "Original language: fr." in full


def test_undeclared_record_citation_is_unchanged():
    # Omitted is not a state: a Record that declares nothing about translation
    # renders exactly the citation it rendered before — no disclosure noise.
    from app.corpus.corpus_citations import _citation_strings, mla_works_cited_entry

    record = _base_record()
    inline, full = _citation_strings(record)
    assert full == "Derrida, Jacques. De la grammatologie."
    assert inline == "Derrida, De la grammatologie"
    assert mla_works_cited_entry(record) == "Derrida, Jacques. *De la grammatologie*."