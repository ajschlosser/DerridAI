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

from __future__ import annotations

import hashlib

from app import document_intelligence as di
from app.corpus.corpus_publication import serialize_public_record


def test_document_text_offsets_and_projection_are_bound_to_record_text():
    records = [
        {"record_id": "r1", "record_revision": 1, "text": "Derrida cites Levinas."},
        {"record_id": "r2", "record_revision": 1, "text": "He then qualifies the claim."},
    ]
    text, spans = di.document_text_for_records(records)
    assert text == "Derrida cites Levinas.\n\nHe then qualifies the claim."
    assert spans[0]["start"] == 0 and spans[0]["end"] == len(records[0]["text"])
    assert spans[1]["start"] == spans[0]["end"] + 2

    levinas_start = text.index("Levinas")
    analysis = {
        "status": "ok",
        "profile": "scholarly",
        "provider": "booknlp",
        "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "record_spans": spans,
        "entity_clusters": [
            {
                "cluster_id": "c1",
                "canonical": "Emmanuel Levinas",
                "aliases": ["Levinas", "Emmanuel Levinas"],
                "entity_type": "PERSON",
            }
        ],
        "entities": [
            {
                "cluster_id": "c1",
                "start_char": levinas_start,
                "end_char": levinas_start + len("Levinas"),
                "text": "Levinas",
                "mention_type": "PROP",
                "entity_type": "PERSON",
            }
        ],
        "quotations": [],
    }
    counts = di.project_annotations_to_records(records, analysis)
    assert counts == {"entity_mentions": 1, "quotations": 0, "events": 0}
    projected = records[0]["document_intelligence"]
    assert projected["entities"][0]["label"] == "Emmanuel Levinas"
    assert projected["entities"][0]["start"] == records[0]["text"].index("Levinas")
    assert records[1]["document_intelligence"]["entities"] == []


def test_projection_keeps_annotations_at_offset_zero():
    records = [
        {"record_id": "r1", "record_revision": 1, "text": "Derrida argues that text is context."},
    ]
    text, spans = di.document_text_for_records(records)
    analysis = {
        "status": "ok",
        "profile": "scholarly",
        "provider": "booknlp",
        "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "record_spans": spans,
        "entities": [
            {
                "cluster_id": "c1",
                "start_char": 0,
                "end_char": 7,
                "text": "Derrida",
                "mention_type": "named",
                "entity_type": "PERSON",
            }
        ],
        "entity_clusters": [
            {
                "cluster_id": "c1",
                "canonical": "Derrida",
                "aliases": ["Derrida"],
                "entity_type": "PERSON",
            }
        ],
        "quotations": [
            {
                "start_char": 0,
                "end_char": 7,
                "text": "Derrida",
                "speaker_cluster_id": "c1",
                "speaker_text": "Derrida",
            }
        ],
        "events": [{"start_char": 0, "end_char": 7, "text": "Derrida", "lemma": "derrida", "token_id": 0}],
    }
    counts = di.project_annotations_to_records(records, analysis)
    assert counts == {"entity_mentions": 1, "quotations": 1, "events": 1}
    projected = records[0]["document_intelligence"]
    assert projected["entities"][0]["start"] == 0
    assert projected["entities"][0]["end"] == 7
    assert projected["quotations"][0]["start"] == 0
    assert projected["events"][0]["start"] == 0


def test_projection_skips_malformed_annotation_offsets():
    records = [
        {"record_id": "r1", "record_revision": 1, "text": "Derrida argues that text is context."},
    ]
    text, spans = di.document_text_for_records(records)
    analysis = {
        "status": "ok",
        "profile": "scholarly",
        "provider": "booknlp",
        "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "record_spans": spans,
        "entities": [
            {"cluster_id": "c1", "start_char": None, "end_char": 9, "text": "broken"},
            {"cluster_id": "c1", "start_char": "oops", "end_char": 9, "text": "broken"},
        ],
        "entity_clusters": [],
        "quotations": [
            {"start_char": "oops", "end_char": 9, "text": "broken"},
        ],
        "events": [
            {"start_char": None, "end_char": 9, "text": "broken"},
        ],
    }
    counts = di.project_annotations_to_records(records, analysis)
    assert counts == {"entity_mentions": 0, "quotations": 0, "events": 0}
    assert records[0]["document_intelligence"]["entities"] == []


def test_document_intelligence_hints_are_advisory_and_go_stale_after_text_edit():
    record = {"record_id": "r1", "record_revision": 1, "text": "Derrida quotes Levinas."}
    digest = hashlib.sha256(record["text"].encode("utf-8")).hexdigest()
    record["document_intelligence"] = {
        "status": "ok",
        "record_text_sha256": digest,
        "entities": [
            {
                "entity_id": "c1",
                "label": "Emmanuel Levinas",
                "entity_type": "PERSON",
            }
        ],
        "quotations": [
            {
                "speaker_entity_id": "c1",
                "speaker": "Emmanuel Levinas",
                "text": "quoted text",
            }
        ],
    }
    hints = di.prompt_hints(record, ["persons", "quoted_speaker"])
    assert hints["person_candidates"] == ["Emmanuel Levinas"]
    assert hints["quotation_speaker_candidates"] == ["Emmanuel Levinas"]
    assert di.current_quotations(record) == record["document_intelligence"]["quotations"]

    record["text"] += " Revised."
    assert di.prompt_hints(record, ["persons", "quoted_speaker"]) == {}
    assert di.current_quotations(record) is None


def test_normalization_keeps_provider_clusters_replaceable():
    normalized = di._normalize_provider_result(
        {
            "status": "ok",
            "provider": "booknlp",
            "entities": [
                {
                    "cluster_id": "7",
                    "start_char": 2,
                    "end_char": 9,
                    "text": "Levinas",
                    "mention_type": "PROP",
                    "entity_type": "PER",
                },
                {
                    "cluster_id": "7",
                    "start_char": 20,
                    "end_char": 37,
                    "text": "Emmanuel Levinas",
                    "mention_type": "PROP",
                    "entity_type": "PER",
                },
            ],
            "quotations": [],
            "characters": [],
        }
    )
    cluster = normalized["entity_clusters"][0]
    assert cluster["cluster_id"] == "7"
    assert cluster["canonical"] == "Emmanuel Levinas"
    assert set(cluster["aliases"]) == {"Levinas", "Emmanuel Levinas"}


def test_none_profile_is_explicitly_skipped():
    analysis = di.analyze_document(
        [{"record_id": "r1", "record_revision": 1, "text": "Text."}],
        source_document_id="doc",
        language="English",
        request={"document_intelligence_profile": "none"},
    )
    assert analysis["status"] == "skipped"
    assert analysis["profile"] == "none"


def test_document_intelligence_stays_out_of_canonical_publication_records():
    record = {
        "record_id": "r1",
        "record_revision": 1,
        "source_document_id": "doc",
        "text": "Text.",
        "nlp_candidates": {"status": "ok"},
        "document_intelligence": {"status": "ok", "entities": [{"label": "X"}]},
    }
    public = serialize_public_record(record)
    assert "document_intelligence" not in public
    assert "nlp_candidates" not in public


def test_explicit_booknlp_request_without_worker_is_unavailable_not_spacy(monkeypatch):
    monkeypatch.delenv("DOCUMENT_NLP_BASE_URL", raising=False)
    monkeypatch.setattr(di, "_spacy_document_annotations", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("spaCy ran")))
    records = [{"record_id": "r1", "record_revision": 1, "text": "Derrida wrote this."}]
    analysis = di.analyze_document(
        records, source_document_id="doc", language="English",
        request={"document_nlp_provider": "booknlp"},
    )
    assert (analysis["status"], analysis["provider"], analysis["reason"]) == (
        "unavailable", "booknlp", "provider_not_configured",
    )
    assert analysis["warnings"]

    monkeypatch.setenv("DOCUMENT_NLP_BASE_URL", "http://document-nlp:8090")
    monkeypatch.delenv("DOCUMENT_NLP_BASE_URL_FR", raising=False)
    french = di.analyze_document(
        records, source_document_id="doc", language="French",
        request={"document_nlp_provider": "booknlp"},
    )
    assert (french["status"], french["reason"]) == ("unavailable", "language_unsupported")


def test_booknlp_requests_route_each_language_to_its_own_worker(monkeypatch):
    calls: list[tuple[str, str]] = []

    def fake_call(text, *, language, base_url, **_kwargs):
        calls.append((language, base_url))
        return {"provider": "booknlp", "entities": [], "entity_clusters": [], "quotations": []}

    monkeypatch.setattr(di, "_call_booknlp", fake_call)
    monkeypatch.setattr(di, "_spacy_document_annotations", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("spaCy ran")))
    monkeypatch.setenv("DOCUMENT_NLP_BASE_URL", "http://document-nlp:8090")
    monkeypatch.setenv("DOCUMENT_NLP_BASE_URL_FR", "http://document-nlp-fr:8090")
    records = [{"record_id": "r1", "record_revision": 1, "text": "Derrida wrote this."}]

    booknlp = {"document_nlp_provider": "booknlp"}
    english = di.analyze_document(records, source_document_id="doc", language="English", request=booknlp)
    french = di.analyze_document(records, source_document_id="doc", language="French", request=booknlp)

    assert english["selected_provider"] == "booknlp"
    assert (english["status"], french["status"]) == ("ok", "ok")
    monkeypatch.setenv("DOCUMENT_NLP_BASE_URL_ES", "http://document-nlp-es:8090")
    spanish = di.analyze_document(records, source_document_id="doc", language="es-MX", request=booknlp)
    assert spanish["status"] == "ok"
    assert calls == [
        ("en", "http://document-nlp:8090"),
        ("fr", "http://document-nlp-fr:8090"),
        ("es", "http://document-nlp-es:8090"),
    ]


def test_generic_worker_serves_only_its_declared_languages(monkeypatch):
    monkeypatch.setenv("DOCUMENT_NLP_BASE_URL", "http://document-nlp:8090")
    monkeypatch.delenv("DOCUMENT_NLP_BASE_URL_DE", raising=False)
    monkeypatch.delenv("DOCUMENT_NLP_LANGUAGES", raising=False)
    assert di.booknlp_url_for("en") == "http://document-nlp:8090"
    assert di.booknlp_url_for("de") == ""
    monkeypatch.setenv("DOCUMENT_NLP_LANGUAGES", "en, de")
    assert di.booknlp_url_for("de") == "http://document-nlp:8090"


def test_automatic_is_the_default_and_uses_spacy_where_booknlp_has_no_worker(monkeypatch):
    monkeypatch.setenv("DOCUMENT_NLP_BASE_URL", "http://document-nlp:8090")
    monkeypatch.delenv("DOCUMENT_NLP_BASE_URL_IT", raising=False)
    monkeypatch.delenv("DOCUMENT_NLP_LANGUAGES", raising=False)
    monkeypatch.setattr(di, "_call_booknlp", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("BookNLP called")))
    monkeypatch.setattr(
        di, "_spacy_document_annotations",
        lambda text, language: {"status": "ok", "provider": "spacy", "entities": [], "entity_clusters": []},
    )

    italian = di.analyze_document(
        [{"record_id": "r1", "record_revision": 1, "text": "Machiavelli scrisse questo."}],
        source_document_id="doc", language="Italian", request={},
    )

    assert italian["selected_provider"] == "auto"
    assert (italian["status"], italian["provider"]) == ("ok", "spacy")
    assert italian["warnings"] == []
