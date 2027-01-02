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

"""MLA 9 citations in Research: Works Cited entries and in-text forms come from
recorded Record metadata by deterministic code, never from the model."""
from __future__ import annotations

from app.corpus.corpus_citations import (
    _citation_strings,
    mla_in_text,
    mla_works_cited,
    mla_works_cited_entry,
)
from app.rag import _annotate_mla, _bind_sources
from app.research.research_thread_export import build_thread_export

GRAMMATOLOGIE = {
    "record_id": "r1", "canonical_work_id": "w-gram", "work": "De la grammatologie",
    "document_author": "Jacques Derrida", "publisher": "Éditions de Minuit",
    "edition": "Éditions de Minuit", "year": 1965, "page_start": 23, "page_end": 25,
}
DISSEMINATION = {
    "record_id": "r2", "canonical_work_id": "w-diss", "work": "Dissemination",
    "document_author": "Jacques Derrida", "translator": "Barbara Johnson",
    "publisher": "U of Chicago P", "year": 1981, "page_start": 95,
}
NIETZSCHE = {
    "record_id": "r3", "canonical_work_id": "w-nietzsche", "work": "Nietzsche",
    "document_author": "Martin Heidegger", "translator": "Joan Stambaugh",
    "publisher": "Harper & Row", "year": 1982, "page_start": 397, "page_end": 398,
}


def _evidence(*records: dict) -> list[dict]:
    return [
        {"evidence_id": f"E{index}", "inline_citation": f"Cite {index}", "full_citation": f"Full {index}",
         "record": record}
        for index, record in enumerate(records)
    ]


def test_works_cited_entry_italicizes_the_title_and_keeps_the_recorded_year() -> None:
    # The recorded year is wrong (1967); formatting must not correct or hide it.
    assert mla_works_cited_entry(GRAMMATOLOGIE) == (
        "Derrida, Jacques. *De la grammatologie*. Éditions de Minuit, 1965."
    )
    assert mla_works_cited_entry(DISSEMINATION) == (
        "Derrida, Jacques. *Dissemination*. Translated by Barbara Johnson, U of Chicago P, 1981."
    )


def test_works_cited_is_alphabetical_one_per_work_with_hyphens_for_a_repeated_author() -> None:
    second_passage = {**GRAMMATOLOGIE, "record_id": "r9", "page_start": 61, "page_end": None}
    entries = mla_works_cited([NIETZSCHE, DISSEMINATION, GRAMMATOLOGIE, second_passage])
    assert entries == [
        "Derrida, Jacques. *De la grammatologie*. Éditions de Minuit, 1965.",
        "---. *Dissemination*. Translated by Barbara Johnson, U of Chicago P, 1981.",
        "Heidegger, Martin. *Nietzsche*. Translated by Joan Stambaugh, Harper & Row, 1982.",
    ]


def test_in_text_uses_author_and_pages_and_adds_the_title_only_when_needed() -> None:
    assert mla_in_text(NIETZSCHE, include_title=False) == "(Heidegger 397–398)"
    assert mla_in_text(GRAMMATOLOGIE, include_title=True) == "(Derrida, *De la grammatologie* 23–25)"
    assert mla_in_text({"work": "Anonymous Tract", "page_start": 4}, include_title=False) == (
        "(*Anonymous Tract* 4)"
    )
    assert mla_in_text({"record_id": "bare"}, include_title=False) == ""
    subtitled = {**GRAMMATOLOGIE, "work": "Of Grammatology: Corrected Edition"}
    assert mla_in_text(subtitled, include_title=True) == "(Derrida, *Of Grammatology* 23\u201325)"


AUDIO_LEGACY = {
    "record_id": "r4", "canonical_work_id": "w-audio", "work": "Séminaire",
    "document_author": "Jacques Derrida",
    "source_spans": [
        {"block_id": "a1", "locator_kind": "time", "start": 12.5, "end": 19.25,
         "speaker": "SPEAKER_1"},
    ],
}
AUDIO_EXPLICIT_KEYS = {
    "record_id": "r5", "canonical_work_id": "w-audio2", "work": "Séminaire",
    "document_author": "Jacques Derrida",
    "source_spans": [{"block_id": "a2", "time_start": 12.5, "time_end": 19.25}],
}
AUDIO_UNBOUNDED = {
    "record_id": "r6", "canonical_work_id": "w-audio3", "work": "Séminaire",
    "document_author": "Jacques Derrida",
    "source_spans": [{"block_id": "a3", "locator_kind": "time"}],
}


def test_time_locators_cite_their_seconds_through_the_locator_contract() -> None:
    """Audio citations render the recorded seconds; the contract resolves both shapes.

    A time span's seconds come from its explicit time keys or its
    marker-resolved generic pair (locator contract). The legacy marker shape
    rendered before; the explicit-key shape now renders too instead of being
    missed by a marker-only filter.
    """
    assert mla_in_text(AUDIO_LEGACY, include_title=False) == "(Derrida 00:00:12\u201300:00:19)"
    assert mla_in_text(AUDIO_EXPLICIT_KEYS, include_title=False) == (
        "(Derrida 00:00:12\u201300:00:19)"
    )


def test_time_span_without_bounds_never_crashes_a_citation() -> None:
    """A time-marked span with no usable seconds contributes no timestamp.

    The citation used to read the generic keys directly and raised KeyError
    on a time-marked span without bounds. The contract never invents a
    bound: the citation renders without a timestamp instead (its review
    marker is the channel for the missing state).
    """
    assert mla_in_text(AUDIO_UNBOUNDED, include_title=False) == "(Derrida)"
    assert mla_works_cited_entry(AUDIO_UNBOUNDED) == "Derrida, Jacques. *Séminaire*."


def test_bound_answer_ends_with_an_unnumbered_alphabetical_mla_works_cited() -> None:
    evidence = _evidence(NIETZSCHE, GRAMMATOLOGIE, DISSEMINATION)
    answer = _bind_sources("Presence [[E1]] and the pharmakon [[E2]], read by Heidegger [[E0]].", evidence, True)
    body, works = answer.split("**Works Cited**")
    assert "(Cite 1)" in body and "(Cite 2)" in body
    assert works.strip().splitlines() == [
        "Derrida, Jacques. *De la grammatologie*. Éditions de Minuit, 1965.",
        "---. *Dissemination*. Translated by Barbara Johnson, U of Chicago P, 1981.",
        "Heidegger, Martin. *Nietzsche*. Translated by Joan Stambaugh, Harper & Row, 1982.",
    ]


def test_uncited_evidence_is_not_listed_in_works_cited() -> None:
    evidence = _evidence(GRAMMATOLOGIE, NIETZSCHE)
    answer = _bind_sources("Only Derrida [[E0]].", evidence, True)
    assert "Heidegger" not in answer


def test_annotation_disambiguates_an_author_with_several_cited_works() -> None:
    evidence = _evidence(GRAMMATOLOGIE, DISSEMINATION, NIETZSCHE)
    _annotate_mla(evidence, "A [[E0]] B [[E1]] C [[E2]]")
    assert [item["mla_in_text"] for item in evidence] == [
        "(Derrida, *De la grammatologie* 23–25)",
        "(Derrida, *Dissemination* 95)",
        "(Heidegger 397–398)",
    ]
    only_one = _evidence(GRAMMATOLOGIE, DISSEMINATION)
    _annotate_mla(only_one, "A [[E0]]")
    assert only_one[0]["mla_in_text"] == "(Derrida 23–25)"
    assert only_one[1]["mla_citation"].startswith("Derrida, Jacques. *Dissemination*.")


def test_thread_export_uses_mla_in_text_and_one_alphabetical_works_cited() -> None:
    results = {
        "j1": {"answer": "old", "raw_answer": "Heidegger [[E0]] reads presence [[E1]].",
               "evidence": _evidence(NIETZSCHE, GRAMMATOLOGIE)},
        "j2": {"answer": "old", "raw_answer": "The pharmakon [[E0]].", "evidence": _evidence(DISSEMINATION)},
    }
    thread = {"thread_id": "t", "title": "T", "turns": [
        {"turn_id": f"u{index}", "ordinal": index, "attempt": 1, "status": "completed",
         "user_question": "Q", "job_id": job}
        for index, job in enumerate(results, start=1)
    ]}
    export = build_thread_export(thread, lambda turn: {"result": results[turn["job_id"]]})
    first, second = export["turns"]
    assert first["answer"] == "Heidegger (Heidegger 397–398) reads presence (Derrida 23–25)."
    assert second["answer"] == "The pharmakon (Derrida 95)."
    assert "Works Cited" not in first["answer"]
    assert export["works_cited"] == [
        "Derrida, Jacques. *De la grammatologie*. Éditions de Minuit, 1965.",
        "---. *Dissemination*. Translated by Barbara Johnson, U of Chicago P, 1981.",
        "Heidegger, Martin. *Nietzsche*. Translated by Joan Stambaugh, Harper & Row, 1982.",
    ]


def test_extra_entries_are_deduplicated_sorted_and_never_hyphenated() -> None:
    """Extras (recorded citations whose Record is unavailable) keep their text.

    Pinned contract: empty entries drop, exact duplicates merge, sorting
    ignores a leading article but the entry text stays as written, and the
    three-hyphen repeated-author rule applies only to record-derived
    entries - an extra never becomes "---.".
    """
    gram = mla_works_cited_entry(GRAMMATOLOGIE)
    entries = mla_works_cited([], extra=[
        "", gram, gram,
        "Derrida, Jacques. A Work.", "Derrida, Jacques. Another Work.",
        "The Zed Theory.",
    ])
    assert entries == [
        "Derrida, Jacques. A Work.",
        "Derrida, Jacques. Another Work.",
        gram,
        "The Zed Theory.",
    ]


def test_an_extra_matching_a_record_entry_is_not_duplicated() -> None:
    gram = mla_works_cited_entry(GRAMMATOLOGIE)
    assert mla_works_cited([GRAMMATOLOGIE], extra=[gram]) == [gram]


def test_bind_sources_strips_memory_tags_and_renders_unmapped_ids_as_written() -> None:
    """Internal grounding tags never reach the reader; an unmapped id is never invented.

    A tag with no citable form keeps its original marker text: it stays
    visibly unbound instead of degrading into a bare or empty citation shell
    (cELF remediation R24). Only the marker ranges the grammar parsed are
    ever rendered, and inserted bibliographic text is literal.
    """
    evidence = _evidence(GRAMMATOLOGIE)
    bound = _bind_sources(
        "A [prior-claim:xyz] and [[prior-response:abc]] claim [[E0]] plus [[E1]].",
        evidence, False, citation_map={"E0": "Cite 0"},
    )
    assert "prior-claim" not in bound and "prior-response" not in bound
    assert "(Cite 0)" in bound
    # Missing from the citation map: kept as written, never fabricated into
    # a citation-looking shell.
    assert "(E1)" not in bound
    assert "[[E1]]" in bound


def test_bind_sources_renders_inserted_titles_literally() -> None:
    """A title that looks like a marker is bibliographic text, never a new citation.

    Citing E0 whose title is ``Study of [E1]`` must identify only E0: the
    inserted title rides the citation as written and is not re-parsed into a
    second citation (cELF remediation R24).
    """
    record = {**GRAMMATOLOGIE, "work": "Study of [E1]: A Record"}
    evidence = _evidence(record)
    bound = _bind_sources(
        "The claim cites one source [[E0]].",
        evidence, False,
        citation_map={"E0": "Derrida, Study of [E1] 61"},
    )
    assert "(Derrida, Study of [E1] 61)" in bound
    # The title's [E1] did not become a second rendered citation.
    assert bound.count("(") == 1


def test_missing_author_is_never_fabricated_from_a_speaker() -> None:
    """Speaker is who is heard in a record, never who wrote it (cELF remediation R24).

    A record with a declared speaker but no recorded author cites without an
    author: the speaker identity is never invented as authorship, and the work
    is still cited without one.
    """
    record = {
        "record_id": "r-dialogue", "work": "Phaedrus",
        "field_assertions": {"derridai.speaker": [
            {"assertion_id": "a-soc", "field_id": "derridai.speaker",
             "field_name": "speaker", "record_id": "r-dialogue", "value": "Socrates",
             "derivation_method": "model", "evaluation_status": "value_supported",
             "record_revision": 1},
        ]},
        "current_field_assertions": {"derridai.speaker": "a-soc"},
    }
    inline, full = _citation_strings(record)
    assert "Socrates" not in inline
    assert "Socrates" not in full
    assert "Phaedrus" in inline
    assert "Phaedrus" in full
    # The control: a recorded author is still cited.
    authored = {**record, "document_author": "Plato"}
    inline_authored, full_authored = _citation_strings(authored)
    assert "Plato" in inline_authored or "Plato" in full_authored


def test_thread_export_identifies_only_the_cited_source_when_a_title_looks_like_a_marker() -> None:
    """Two real source identities; only E0 is cited; E0's title is "Study of [E1]"
    (cELF remediation R24).

    The downloaded thread — rendered answer, structured references and Works
    Cited — must still identify only E0. Both accepted marker forms render,
    the uncited E1 identity appears nowhere, and the title's marker-like text
    rides the bibliography as literal text.
    """
    study = {**GRAMMATOLOGIE, "record_id": "r9", "work": "Study of [E1]: A Record",
             "page_start": 61, "page_end": None}
    uncited = {**NIETZSCHE, "record_id": "r8", "work": "Discipline"}
    evidence = _evidence(study, uncited)
    results = {
        "j1": {"answer": "old", "raw_answer": "The claim [[E0]] stands; see also [E0].",
               "evidence": evidence},
    }
    thread = {"thread_id": "t", "title": "T", "turns": [
        {"turn_id": "u1", "ordinal": 1, "attempt": 1, "status": "completed",
         "user_question": "Q", "job_id": "j1"},
    ]}
    export = build_thread_export(thread, lambda turn: {"result": results[turn["job_id"]]})
    first = export["turns"][0]
    # Both marker forms render E0's citation; nothing else is cited.
    assert first["answer"] == "The claim (Derrida 61) stands; see also (Derrida 61)."
    assert "Heidegger" not in first["answer"]
    # Structured references identify only the cited evidence.
    assert [ref["evidence_id"] for ref in first["references"]] == ["E0"]
    # Works Cited lists only the cited work; the title's "[E1]" is bibliographic
    # text inside that one entry, never a second source.
    assert export["works_cited"] == [
        "Derrida, Jacques. *Study of [E1]: A Record*. Éditions de Minuit, 1965.",
    ]
