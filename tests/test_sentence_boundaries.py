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

from app.sentence_boundaries import snap_boundaries_to_sentences as snap


def blocks(*texts, kind="body"):
    return [{"block_id": f"b{i}", "text": t, "type": kind, "page": 1} for i, t in enumerate(texts)]


def cut(*ids):
    return [{"after_block_id": f"b{i}"} for i in ids]


def ids(result):
    return [b["after_block_id"] for b in result[0]]


def test_clean_boundary_is_kept():
    b = blocks("One.", "Two.", "Three.", "Four.")
    assert ids(snap(b, cut(1))) == ["b1"]


def test_boundary_mid_sentence_moves_to_nearest_sentence_end():
    b = blocks("One.", "Two begins and", "keeps going", "until here.", "Four.")
    out, report = snap(b, cut(1, 3))
    assert [x["after_block_id"] for x in out] == ["b0", "b3"] or [x["after_block_id"] for x in out] == ["b3"]
    assert "b1" not in [x["after_block_id"] for x in out]
    assert report["moved"] or report["merged"]


def test_next_block_starting_lowercase_makes_boundary_unclean():
    b = blocks("It ended here.", "and it went on.", "New.")
    assert ids(snap(b, cut(0))) != ["b0"]


def test_no_clean_point_merges_records():
    b = blocks("a and", "b and", "c and", "d.")
    result, report = snap(b, cut(0, 1))
    assert result == [] and len(report["merged"]) == 2


def test_oversized_sentence_is_kept_and_reported():
    b = blocks("x" * 50 + " and", "y" * 50 + " and", "z.")
    result, report = snap(b, cut(0), hard_max_chars=60)
    assert ids((result, report)) == ["b0"]
    assert report["unavoidable"][0]["reason"] == "sentence_longer_than_record_limit"


def test_headings_end_a_record_without_punctuation():
    b = blocks("Chapter One", "It begins.", kind="heading")
    b[1]["type"] = "body"
    assert ids(snap(b, cut(0))) == ["b0"]


def test_every_resulting_record_starts_and_ends_on_sentence_boundaries():
    b = blocks("A.", "B starts", "and ends.", "C starts", "here", "and ends.", "D.")
    result, _ = snap(b, cut(0, 1, 3, 4))
    from app.sentence_boundaries import clean_boundary
    index = {x["block_id"]: i for i, x in enumerate(b)}
    for item in result:
        i = index[item["after_block_id"]]
        assert clean_boundary(b[i], b[i + 1])


def test_the_builds_ceiling_bounds_every_join_and_move():
    """Sentence ends are preferred, never at the cost of the record size the build asked for.

    Why: a 250-character build (ceiling 1,500) had records of 5,700 characters: snapping joined records up to the
    profile's 10,500-character limit instead of the build's own ceiling.
    """
    b = blocks(*(["Half a sentence that runs on and"] * 40 + ["ends here."]))
    out, report = snap(b, cut(*range(0, 40, 5)), hard_max_chars=200)
    sizes, current = [], []
    cuts = {x["after_block_id"] for x in out}
    for item in b:
        current.append(item)
        if item["block_id"] in cuts:
            sizes.append(sum(len(x["text"]) for x in current) + 2 * (len(current) - 1)); current = []
    assert max(sizes) <= 200
    assert report["unavoidable"], "a kept mid-sentence boundary is reported, not hidden"


def test_headings_and_contents_lines_are_clean_ends():
    """A contents page is not one long unfinished sentence."""
    b = blocks("Contents", "Preface", "Introduction", "Chapter II", "WOMEN IN THE LIFE OF BALZAC", "It begins.")
    assert ids(snap(b, cut(0, 1, 2, 3))) == ["b0", "b1", "b2", "b3"]
    # A fragment that stops on a connecting word is still the middle of a sentence.
    assert ids(snap(blocks("The concept of", "Hospitality returns.", "Next."), cut(0))) != ["b0"]


# --- Claim marker attachment (cELF remediation R23) --------------------------
#
# The answer side of sentence boundaries: one declared marker grammar and one
# declared attachment policy decide which claim a citation marker supports.
# A marker after a period must cite the sentence it follows (the trailing
# citation convention), never attach to the next sentence; a marker inside a
# sentence tags that sentence; a marker with nothing to attach to stays
# explicitly unresolved.


def _claims(text, language=None):
    from app.rag import segment_claims

    claims, unresolved = segment_claims(text, language)
    return claims, unresolved


def test_marker_after_punctuation_cites_the_preceding_sentence():
    """The baseline defect: a trailing citation attached to the next sentence."""
    claims, unresolved = _claims("Hegel announced the end of philosophy. [[E0]] But it remains conditional.")
    assert len(claims) == 1
    assert claims[0].claim_text == "Hegel announced the end of philosophy."
    assert [m.ids for m in claims[0].markers] == [["E0"]]
    assert claims[0].markers[0].attachment == "trailing_citation"
    assert unresolved == []


def test_marker_before_claim_punctuation_tags_that_claim():
    claims, _ = _claims("[[E0]] Hospitality exceeds the economy of exchange.")
    assert len(claims) == 1
    assert claims[0].claim_text == "Hospitality exceeds the economy of exchange."
    assert claims[0].markers[0].attachment == "within_sentence"


def test_marker_inside_a_claim_tags_that_claim_not_the_next():
    claims, _ = _claims("Derrida distinguishes hospitality [[E0]] from simple inclusion.")
    assert len(claims) == 1
    assert claims[0].markers[0].attachment == "within_sentence"
    assert "distinguishes hospitality" in claims[0].claim_text


def test_markers_between_two_claims_attach_to_their_own_claims():
    claims, _ = _claims("Claim one [[E0]]. Claim two [[E1]].")
    assert [(c.claim_text, [m.ids for m in c.markers]) for c in claims] == [
        ("Claim one.", [["E0"]]),
        ("Claim two.", [["E1"]]),
    ]
    assert all(c.markers[0].attachment == "within_sentence" for c in claims)


def test_marker_at_the_end_cites_the_last_claim():
    claims, _ = _claims("The first claim stands. The second claim stands. [[E0]]")
    assert len(claims) == 1
    assert claims[0].claim_text == "The second claim stands."
    assert claims[0].markers[0].attachment == "trailing_citation"


def test_marker_around_abbreviations_does_not_split_the_sentence():
    """'e.g.' is not a sentence end; the trailing marker still cites that sentence."""
    claims, _ = _claims("Some early works, e.g. the Phenomenology, matter here. [[E0]]")
    assert len(claims) == 1
    assert claims[0].claim_text == "Some early works, e.g. the Phenomenology, matter here."
    assert claims[0].markers[0].attachment == "trailing_citation"


def test_multiple_clauses_and_qualifications_stay_one_claim():
    text = (
        "Hospitality exceeds the conditions that regulate it, however conditional "
        "it remains [[E0]], and the gift stays impossible."
    )
    claims, _ = _claims(text)
    assert len(claims) == 1
    assert claims[0].markers[0].attachment == "within_sentence"
    # Claim text is the sentence with markers stripped, punctuation intact.
    assert claims[0].claim_text == text.replace("[[E0]] ", "").replace(" [[E0]]", "")


def test_lowercase_marker_is_not_a_citation_and_is_reported():
    """The grammar is case-sensitive: [[e0]] stays prose and is surfaced, never bound."""
    from app.rag import extract_evidence_ids, unbound_evidence_tokens

    text = "The model designation e0 appears in prose [[e0]] here."
    assert extract_evidence_ids(text) == []
    claims, unresolved = _claims(text)
    assert claims == []
    assert unresolved == []
    assert "[[e0]]" in unbound_evidence_tokens(text)


def test_unknown_marker_is_parsed_so_it_can_be_dispositioned():
    """E99 is valid grammar; whether the packet backs it is a separate question."""
    from app.rag import extract_evidence_ids

    claims, _ = _claims("A claim cites an unknown source [[E99]].")
    assert len(claims) == 1
    assert extract_evidence_ids("A claim cites an unknown source [[E99]].") == ["E99"]


def test_marker_with_no_claim_to_attach_to_is_unresolved():
    claims, unresolved = _claims("[[E0]]")
    assert claims == []
    assert [m.ids for m in unresolved] == [["E0"]]
    assert unresolved[0].attachment == "unresolved"


def test_marker_offsets_name_positions_in_the_raw_answer():
    text = "First claim stands. [[E0]]"
    claims, _ = _claims(text)
    start, end = claims[0].start, claims[0].end
    assert text[start:end] == "First claim stands. "


def test_unicode_answers_keep_offsets_and_attachments():
    text = "L’hospitalité dépasse l’économie de l’échange. [[E0]]"
    claims, _ = _claims(text, "fr")
    assert len(claims) == 1
    assert claims[0].claim_text == "L’hospitalité dépasse l’économie de l’échange."
    assert text[claims[0].start : claims[0].end] == "L’hospitalité dépasse l’économie de l’échange. "
    assert claims[0].markers[0].attachment == "trailing_citation"


def test_both_wrapper_styles_share_one_grammar():
    """Double brackets are the default; single brackets bind identically (T24 renders both)."""
    claims, _ = _claims("First form [[E0]]. Second form [E1].")
    assert [(c.claim_text, [m.ids for m in c.markers]) for c in claims] == [
        ("First form.", [["E0"]]),
        ("Second form.", [["E1"]]),
    ]


def test_trailing_markers_after_a_claim_all_cite_that_claim():
    claims, _ = _claims("One claim stands. [[E0]] [[E1]].")
    assert len(claims) == 1
    assert [m.ids for m in claims[0].markers] == [["E0"], ["E1"]]
    assert all(m.attachment == "trailing_citation" for m in claims[0].markers)
