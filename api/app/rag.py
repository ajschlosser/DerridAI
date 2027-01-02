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

import copy
import json
import logging
import re
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from . import provider_engines
from .chroma_store import ChromaStore
from .claim_memory import ClaimMemoryIndex
from .config import settings
from .corpus.corpus_citations import (
    _citation_strings,
    mla_in_text,
    mla_works_cited,
    mla_works_cited_entry,
)
from .corpus.corpus_models import translation_disclosure, translation_disclosure_text
from .cross_encoder import predict_scores
from .llm_transport import chat_complete, structured_chat_complete
from .models import RAGEvidenceSelection, RAGPromptMetadataPolicy, RAGRunRequest
from .pipelines.manager import pipeline_manager
from .pipelines.models import PipelineDefinition
from .pipelines.overrides import resolve_pipeline_config
from .pipelines.research import (
    classify_cross_encoder_failure,
    compile_research_pipeline,
    resolve_research_runtime_settings,
)
from .record_types import EvidenceItem, QueryDecomposition, RetrievalCandidate
from .research.research_filters import (
    combine_metadata_filters,
    metadata_filter_fields,
    normalize_document_filter,
    normalize_metadata_filter,
)
from .research.research_followup import (
    GENERATION_CONTRACT,
    QUERY_CONTRACT,
    advisory_context,
    contextual_query_prompt,
    validate_contextual_query,
)
from .research.research_memory import ResponseMemoryIndex, memory_guidance
from .research.research_scope_resolution import (
    _author_scope_works,
    _exclusive_scope_works,
    _explicitly_named_works,
    _mentioned_scope_authors,
    _mentioned_work_groups,
    _normalized_scope_text,
    _scope_rag_candidates,
    _scope_work_summaries,
    _source_subject_authors,
)
from .research.research_semantics import (
    CONCEPTS_ID,
    PERSONS_ID,
    SOURCE_AUTHOR_ID,
    SPEAKER_ID,
    TOPICS_ID,
    rerank_attribution_context,
    semantic_text,
    semantic_value,
    source_author,
    source_work_label,
)
from .research.research_sizing import (
    automatic_collection_sizing,
    collapse_adjacent_candidates,
    expand_context_neighbors,
)
from .retrieval_selection import (
    cosine_similarity,
    distance_to_relevance,
    mmr_select,
    source_aware_select,
)
from .structured_json import parse_json_object
from .system_store import system_store

logger = logging.getLogger(__name__)

QUERY_TEMPLATE = """
Your job is to extract query details from the user's research request.

Prompt:
{prompt}

Additional instructions supplied separately:
{instructions}

Return exactly one JSON object:
{{
  "prompt_query": "the actual research question in English",
  "prompt_query_fr": "the same research question in French",
  "response_language": "en"
}}

Rules:
- Do not answer the research question.
- Do not return, rewrite, summarize, or infer user instructions.
- Preserve philosophical terminology.
- prompt_query_fr is required even when the original prompt is English.
- response_language should be "fr" only when the user clearly requests a French answer or writes primarily in French; otherwise "en".
- Return JSON only.
""".strip()

FOCUSED_PROMPT = """
Write an evidence-grounded scholarly answer to the current research question.

<MASTER PROMPT>
{prompt_query}
</MASTER PROMPT>

<MASTER INSTRUCTIONS>
{prompt_instructions}
</MASTER INSTRUCTIONS>

<RESPONSE LANGUAGE>
{response_language}
</RESPONSE LANGUAGE>

<PRIOR_RESEARCH_MEMORY>
{prior_response_memory}
</PRIOR_RESEARCH_MEMORY>

<PRIOR_CLAIM_PROVENANCE>
{prior_claim_memory}
</PRIOR_CLAIM_PROVENANCE>

<EVIDENCE>
{context}
</EVIDENCE>

Guidelines:
- Preserve all supplied source-identity, attribution, quotation, stance, target, discourse-role, and proposition-status metadata.
- Honor any translation_disclosure on an evidence item: machine-translated text is
  not the author's original wording. Never attribute translated phrasing to the
  source author, and keep the disclosure visible when discussing such evidence.
- Treat the supplied source-document author as document authorship only; never substitute a default author when it is absent.
- Do not equate document authorship with proposition ownership. Distinguish the source author's own claims from positions the passage quotes, describes, reconstructs, endorses, questions, or criticizes.
- Use the supplied EVIDENCE as the sole basis for substantive claims.
- Prior memory is advisory workflow context, not current evidence. Never cite it
  or repeat an unsupported claim from it.
- Do not flatten quotation provenance.
- Preserve modality and negation.
- If evidence is insufficient, say so rather than inventing support.
- Begin with a substantive, evidence-grounded point, a conceptual distinction, or a statement of evidentiary limits.
- Do not identify yourself as the software or an AI assistant, announce an intended analysis, or promise to provide an answer.
- Avoid generic introductions that restate the question or advertise the answer's scope.
- Respond in cohesive scholarly prose unless the user's instructions explicitly require another form.

Citation rules:
- Tag every substantive claim with one or more evidence IDs using double square
  brackets by default, such as [[E0]] or [[E0, E3]].
- Do not cite an evidence ID that does not support the claim.
""".strip()

THREAD_FOCUSED_PROMPT = """
Write an evidence-grounded scholarly answer to the current research question.

<CURRENT_QUESTION>
{prompt_query}
</CURRENT_QUESTION>

<THREAD_CONTEXT advisory="true" evidentiary="false">
{thread_context}
</THREAD_CONTEXT>

<MASTER INSTRUCTIONS>
{prompt_instructions}
</MASTER INSTRUCTIONS>

<RESPONSE LANGUAGE>
{response_language}
</RESPONSE LANGUAGE>

<PRIOR_RESEARCH_MEMORY>
{prior_response_memory}
</PRIOR_RESEARCH_MEMORY>

<PRIOR_CLAIM_PROVENANCE>
{prior_claim_memory}
</PRIOR_CLAIM_PROVENANCE>

<EVIDENCE>
{context}
</EVIDENCE>

Guidelines:
- Preserve all supplied source-identity, attribution, quotation, stance, target, discourse-role, and proposition-status metadata.
- Honor any translation_disclosure on an evidence item: machine-translated text is
  not the author's original wording. Never attribute translated phrasing to the
  source author, and keep the disclosure visible when discussing such evidence.
- Treat the supplied source-document author as document authorship only; never substitute a default author when it is absent.
- Do not equate document authorship with proposition ownership. Distinguish the source author's own claims from positions the passage quotes, describes, reconstructs, endorses, questions, or criticizes.
- Use the supplied EVIDENCE as the sole basis for substantive claims.
- Thread context and prior memory are advisory, non-evidentiary context.
  Current evidence governs any conflict with previous generated claims.
  Never cite thread context or reuse its historical evidence markers.
- Prior memory is advisory workflow context, not current evidence. Never cite it
  or repeat an unsupported claim from it.
- Do not flatten quotation provenance.
- Preserve modality and negation.
- If evidence is insufficient, say so rather than inventing support.
- Begin with a substantive, evidence-grounded point, a conceptual distinction, or a statement of evidentiary limits.
- Do not identify yourself as the software or an AI assistant, announce an intended analysis, or promise to provide an answer.
- Avoid generic introductions that restate the question or advertise the answer's scope.
- Respond in cohesive scholarly prose unless the user's instructions explicitly require another form.

Citation rules:
- Tag every substantive claim with one or more evidence IDs using double square
  brackets by default, such as [[E0]] or [[E0, E3]].
- Do not cite an evidence ID that does not support the claim.
""".strip()


def _extract_json(text: str) -> dict[str, Any]:
    """Compatibility wrapper around the shared repair-first structured parser."""
    return parse_json_object(text)


def _prompt_metadata_value(record: Mapping[str, Any], selector: str) -> tuple[str, Any] | None:
    """Resolve a prompt selector through current FieldAssertions or record projection."""
    field = str(selector or "").strip()
    if not field:
        return None
    selected = record.get("current_field_assertions")
    buckets = record.get("field_assertions")
    if isinstance(selected, dict) and isinstance(buckets, dict):
        for field_id, values in buckets.items():
            if not isinstance(values, list) or not values:
                continue
            selected_id = str(selected.get(field_id) or "")
            current = next(
                (item for item in values if isinstance(item, dict) and str(item.get("assertion_id") or "") == selected_id),
                values[-1] if isinstance(values[-1], dict) else None,
            )
            if not isinstance(current, dict):
                continue
            name = str(current.get("field_name") or "")
            identity = str(current.get("field_id") or field_id)
            if field not in {name, identity}:
                continue
            if str(current.get("value_status") or "") == "confirmed_absent":
                return name or field, None
            if current.get("value_status") and str(current.get("value_status")) != "present":
                return None
            return name or field, current.get("value")
    if field in record:
        return field, record.get(field)
    return None


def _prompt_metadata(record: Mapping[str, Any], selectors: Sequence[str]) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    for selector in selectors:
        resolved = _prompt_metadata_value(record, selector)
        if resolved is None:
            continue
        field, value = resolved
        # Preserve false/zero/null when explicitly selected; only absent selectors are omitted.
        metadata[field] = value
    return metadata

def _context_string(
    records: list[dict[str, Any]],
    *,
    record_char_limit: int,
    total_char_limit: int,
    prompt_metadata: RAGPromptMetadataPolicy | None = None,
    skip_overflow: bool = False,
) -> tuple[str, dict[str, str], list[EvidenceItem]]:
    blocks: list[str] = []
    works: dict[str, str] = {}
    evidence: list[EvidenceItem] = []
    total_chars = 0

    for item in records:
        record = dict(item["record"])
        record.pop("updates", None)
        inline, full = _citation_strings(record)
        # The documentary translation disclosure is source identity, not
        # tunable scholarly metadata: it rides the deterministic evidence
        # envelope (like record_id and source_work) so a prompt metadata policy
        # can never switch it off, and it is resolved from the Record's own
        # declarations only — never from request-side query translation or the
        # interface locale (owner ruling D20).
        disclosure = translation_disclosure(record)
        disclosure_text = translation_disclosure_text(disclosure)
        raw_text = " ".join(str(record.get("text") or "").split())
        text_truncated = len(raw_text) > record_char_limit
        compact_text = raw_text[:record_char_limit]
        if text_truncated:
            compact_text = compact_text.rstrip() + " …"

        tag = f"E{len(evidence)}"
        policy = prompt_metadata or RAGPromptMetadataPolicy()
        evidence_metadata = _prompt_metadata(record, policy.evidence)
        context_metadata = _prompt_metadata(record, policy.context)
        record_metadata = _prompt_metadata(record, policy.record)
        metadata_lines = [
            f"{field}={json.dumps(value, ensure_ascii=False)}"
            for field, value in evidence_metadata.items()
        ]
        if context_metadata:
            metadata_lines.append(
                "context_metadata=" + json.dumps(context_metadata, ensure_ascii=False, sort_keys=True)
            )
        if record_metadata:
            metadata_lines.append(
                "record_metadata=" + json.dumps(record_metadata, ensure_ascii=False, sort_keys=True)
            )
        block = "\n".join([
            f"<BEGIN EVIDENCE_TAG {tag}>",
            f"evidence_tag=[[{tag}]]",
            f"record_id={record.get('record_id', '')}",
            f"source_work={source_work_label(record)}",
            f"source_document_author={source_author(record)}",
            *( [f"translation_disclosure={disclosure_text}"] if disclosure_text else [] ),
            *metadata_lines,
            f"citation={inline}",
            f"text={compact_text}",
            f"<END EVIDENCE_TAG {tag}>",
        ])

        projected = total_chars + len(block) + (2 if blocks else 0)
        if blocks and projected > total_char_limit:
            if skip_overflow:
                # Auto-sizing packs all ranking anchors before neighbors. When
                # one item cannot fit, keep looking rather than letting a single
                # large Record prevent later compact evidence from using the
                # remaining budget.
                continue
            break

        total_chars = projected
        works[tag] = inline
        evidence.append({
            "evidence_id": tag,
            "collection": item.get("collection"),
            "distance": item.get("distance"),
            "rerank_score": item.get("rerank_score"),
            "rrf_score": item.get("rrf_score"),
            "retrieval_hits": item.get("retrieval_hits", []),
            "record": record,
            "inline_citation": inline,
            "full_citation": full,
            # The disclosure itself is not duplicated on the item: the Record
            # rides with it, and ``translation_disclosure`` is a pure function
            # of the Record, so any consumer (citation binding, saved
            # responses, publication) resolves exactly the envelope states.
            "text_truncated": text_truncated,
            "selection_role": item.get("selection_role"),
            "neighbor_of": item.get("neighbor_of"),
            "neighbor_distance": item.get("neighbor_distance"),
            "neighbor_reason": item.get("neighbor_reason"),
            "automatic_region_size": item.get("automatic_region_size"),
        })
        blocks.append(block)

    return "\n\n".join(blocks), works, evidence


def evidence_sufficiency_issues(evidence: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Return deterministic provenance failures before generation can begin."""
    issues: list[dict[str, str]] = []
    for item in evidence:
        record = item.get("record") if isinstance(item.get("record"), dict) else {}
        evidence_id = str(item.get("evidence_id") or "unknown")
        missing = [
            field
            for field, value in {
                "record_id": record.get("record_id"),
                "work": source_work_label(record),
                "document_author": source_author(record),
                "exact_text": record.get("text"),
                "inline_citation": item.get("inline_citation"),
                "full_citation": item.get("full_citation"),
            }.items()
            if not str(value or "").strip()
        ]
        if missing:
            issues.append({"evidence_id": evidence_id, "missing": ", ".join(missing)})
    return issues


def partition_scope_compatible_records(
    records: Sequence[Mapping[str, Any]],
    allowed_works: Sequence[str],
    allowed_authors: Sequence[str] = (),
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Drop non-pinned Records that escape inferred work/source-author scope."""

    works = {str(work).strip() for work in allowed_works if str(work).strip()}
    authors = {
        _normalized_scope_text(author)
        for author in allowed_authors
        if str(author).strip()
    }
    if not works and not authors:
        return [dict(item) for item in records], []

    kept: list[dict[str, Any]] = []
    excluded: list[dict[str, str]] = []
    for item in records:
        record = item.get("record") if isinstance(item.get("record"), Mapping) else {}
        work = source_work_label(record)
        author = source_author(record)
        work_matches = not works or work in works
        author_matches = not authors or _normalized_scope_text(author) in authors
        if item.get("selected_evidence") or (work_matches and author_matches):
            kept.append(dict(item))
            continue
        excluded.append({
            "record_id": str(record.get("record_id") or item.get("id") or "unknown"),
            "work": work,
            "document_author": author,
        })
    return kept, excluded


def partition_sufficient_records(
    records: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Split ranked candidates into citable records and provenance-incomplete ones.

    Incomplete records are excluded before evidence tags are assigned, so one
    record lacking e.g. ``document_author`` cannot abort the whole run; the
    exclusions are returned so callers can surface them for review.
    """
    kept: list[dict[str, Any]] = []
    excluded: list[dict[str, str]] = []
    for item in records:
        record = item.get("record") if isinstance(item.get("record"), dict) else {}
        inline, full = _citation_strings(dict(record))
        issues = evidence_sufficiency_issues([{
            "evidence_id": str(record.get("record_id") or "unknown"),
            "record": record,
            "inline_citation": inline,
            "full_citation": full,
        }])
        if issues:
            excluded.append({"record_id": issues[0]["evidence_id"], "missing": issues[0]["missing"]})
        else:
            kept.append(dict(item))
    return kept, excluded


# ---------------------------------------------------------------------------
# The evidence-marker grammar (cELF remediation R23).
#
# One declared grammar serves extraction, binding, rendering and durable claim
# provenance alike; no consumer re-derives marker syntax on its own. The tag is
# ``E`` followed by digits, case-sensitively: a lowercase ``e0`` is not a
# citation marker (it is reported instead of bound — see ``unbound_evidence_tokens``).
# Generators do not always obey one wrapper, so the grammar declares the full
# set of accepted wrappers; every consumer sees exactly this set.
#
# The version changes whenever the grammar's semantics change (tag syntax,
# accepted wrappers, or the attachment policy below), so a persisted claim can
# name the contract its offsets and attachments were produced under (D23).
# ---------------------------------------------------------------------------
MARKER_GRAMMAR_VERSION = "evidence-marker-v2"

_EVIDENCE_TAG_GROUP = r"((?:E\d+)(?:\s*[,;]\s*E\d+)*)"
# Memory-guidance prompt tags are internal grounding context, never citation syntax.
# If a model echoes one, strip it before the answer reaches the reader.
_STRAY_MEMORY_TAG_PATTERN = re.compile(
    r"\[{1,2}\s*(?:prior-claim|prior-response):[^\[\]]+\]{1,2}"
)
EVIDENCE_MARKER_PATTERNS = (
    rf"\[\[\s*{_EVIDENCE_TAG_GROUP}\s*\]\]",
    rf"\(\(\s*{_EVIDENCE_TAG_GROUP}\s*\)\)",
    rf"\{{\{{\s*{_EVIDENCE_TAG_GROUP}\s*\}}\}}",
    rf"\[\s*{_EVIDENCE_TAG_GROUP}\s*\]",
    rf"\(\s*{_EVIDENCE_TAG_GROUP}\s*\)",
    rf"\{{\s*{_EVIDENCE_TAG_GROUP}\s*\}}",
)
# The declared extraction contract for durable claims: language-aware sentence
# segmentation (abbreviation-safe), the attachment policy below, and marker
# stripping with whitespace normalization for claim text.
CLAIM_EXTRACTION_CONTRACT = "claim-sentence-attachment-v2"


class MarkerOccurrence:
    """One marker occurrence at its exact offsets in the source text."""

    __slots__ = ("start", "end", "raw", "ids", "attachment")

    def __init__(self, start: int | None, end: int | None, raw: str, ids: list[str]) -> None:
        self.start = start
        self.end = end
        self.raw = raw
        self.ids = ids
        # How this marker attached to a claim: "within_sentence" (the marker sat
        # in a segment carrying claim text), "trailing_citation" (a marker-only
        # segment attached back to the preceding claim) or "unresolved" (no
        # claim text anywhere for it to attach to).
        self.attachment: str = "within_sentence"

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"MarkerOccurrence(start={self.start}, end={self.end}, ids={self.ids!r})"


def iter_evidence_markers(text: str) -> list[MarkerOccurrence]:
    """Every grammar marker in ``text`` as an occurrence, in text order.

    Wrapper patterns can overlap (``[[E0]]`` also contains a single-bracket
    form). The longest match at the earliest position wins, so one occurrence
    per marker is reported exactly once — extraction, binding, rendering and
    provenance all consume these same offsets.
    """
    value = str(text or "")
    candidates: list[MarkerOccurrence] = []
    for pattern in EVIDENCE_MARKER_PATTERNS:
        for match in re.finditer(pattern, value):
            ids = re.findall(r"\bE\d+\b", match.group(1))
            if not ids:
                continue
            candidates.append(MarkerOccurrence(match.start(), match.end(), match.group(0), ids))
    candidates.sort(key=lambda item: (item.start, -(item.end - item.start)))
    kept: list[MarkerOccurrence] = []
    last_end = -1
    for candidate in candidates:
        if candidate.start < last_end:
            continue
        kept.append(candidate)
        last_end = candidate.end
    return kept


def extract_evidence_ids(text: str) -> list[str]:
    """Return evidence IDs from every marker syntax accepted by citation binding."""
    ids: list[str] = []
    for occurrence in iter_evidence_markers(text):
        for tag in occurrence.ids:
            if tag not in ids:
                ids.append(tag)
    return ids


def strip_evidence_markers(text: str) -> str:
    """Remove citation markers without changing the substantive claim text."""
    value = str(text or "")
    for pattern in EVIDENCE_MARKER_PATTERNS:
        value = re.sub(pattern, "", value)
    value = re.sub(r"\s+([.,;:!?])", r"\1", value)
    return re.sub(r"\s{2,}", " ", value).strip()


_BARE_EVIDENCE_TOKEN = re.compile(r"\bE\d+\b")
# A marker wrapper whose tag is lowercase is citation-shaped but outside the
# case-sensitive grammar. It is reported, never bound and never rewritten.
_LOWER_MARKER_FORM = re.compile(
    r"[\[\(\{]{1,2}\s*[eE]\d+(?:\s*[,;]\s*[eE]\d+)*\s*[\]\)\}]{1,2}"
)


def unbound_evidence_tokens(text: str) -> list[str]:
    """E-ID-shaped tokens outside any accepted marker syntax, in order of first use.

    Such a token was probably meant as a citation, but binding never sees it:
    marker extraction skips it, substitution does not replace it, Works Cited
    does not list it, and durable claim/support binding does not attach to it.
    It reaches the reader as bare prose. Report it; never rewrite it - a bare
    "E7" can also be legitimate prose (Euclidean space, a model designation),
    and inventing a citation there would be worse than surfacing the
    ambiguity. Lowercase forms inside a marker wrapper are included: the
    grammar is case-sensitive, so ``[[e0]]`` stays prose and must stay visible
    as an unresolved intent rather than vanish silently.
    """
    value = str(text or "")
    for pattern in EVIDENCE_MARKER_PATTERNS:
        value = re.sub(pattern, " ", value)
    value = _STRAY_MEMORY_TAG_PATTERN.sub(" ", value)
    tokens: list[str] = []
    for match in _BARE_EVIDENCE_TOKEN.finditer(value):
        if match.group(0) not in tokens:
            tokens.append(match.group(0))
    for match in _LOWER_MARKER_FORM.finditer(value):
        wrapped = match.group(0).strip()
        if re.search(r"[eE]\d+", wrapped) and not re.search(r"\bE\d+", wrapped):
            if wrapped not in tokens:
                tokens.append(wrapped)
    return tokens


class ClaimSegment:
    """One claim sentence with its attached markers, at offsets in the answer.

    Offsets name positions in the text the claims were extracted from (the raw
    answer when it is retained; otherwise the rendered fallback, which the
    persisted ``text_basis`` declares). A segment whose offsets could not be
    recovered carries ``None`` offsets rather than an invented position.
    """

    __slots__ = ("start", "end", "text", "markers")

    def __init__(
        self,
        start: int | None,
        end: int | None,
        text: str,
        markers: list[MarkerOccurrence],
    ) -> None:
        self.start = start
        self.end = end
        self.text = text
        self.markers = markers

    @property
    def claim_text(self) -> str:
        return strip_evidence_markers(self.text)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"ClaimSegment(start={self.start}, end={self.end}, markers={len(self.markers)})"


def segment_claims(
    answer: str,
    language: str | None = None,
) -> tuple[list[ClaimSegment], list[MarkerOccurrence]]:
    """Segment an answer into claims with their citation markers attached.

    The declared attachment policy (cELF remediation R23):

    * The answer is split into sentences with the language-aware,
      abbreviation-safe splitter. A marker attaches to the sentence that
      contains it whenever claim text precedes the marker inside that
      sentence — markers before or inside a claim's punctuation tag that
      claim, however many clauses or qualifications it carries.
    * A marker at a sentence boundary (only whitespace or other markers
      before it) follows the trailing-citation convention: it attaches back
      to the nearest preceding sentence with claim text, so a marker after
      a period cites the sentence it follows instead of attaching to the
      next one.
    * A marker with no preceding claim text anywhere attaches forward to
      its own segment's text when that segment carries claim text (a
      marker-leading sentence), and stays unresolved otherwise.
    * Unresolved markers are returned separately for explicit disposition,
      never bound silently.

    Returns ``(claims, unresolved_markers)``. Claims carry marker-stripped
    text and their occurrences, in answer order; offsets name positions in
    ``answer``.
    """
    from .language_segmentation import split_sentences

    text = str(answer or "")
    if not text:
        return [], []

    pieces = split_sentences(text, language)
    segments: list[tuple[int | None, int | None, str]] = []
    cursor = 0
    for piece in pieces:
        index = text.find(piece, cursor)
        if index < 0:
            # Defensive: the splitter is lossless and ordered, so this cannot
            # normally happen. Never invent an offset (D15).
            segments.append((None, None, piece))
            continue
        segments.append((index, index + len(piece), piece))
        cursor = index + len(piece)

    # Every sentence carrying claim text is an attachment target, whether or
    # not it carries markers of its own: a trailing marker cites the nearest
    # preceding claim text, not merely the nearest preceding cited sentence.
    text_segments: list[ClaimSegment] = []
    unresolved: list[MarkerOccurrence] = []
    for start, end, piece in segments:
        # Occurrences are computed against the piece, then re-anchored in the
        # full answer so every consumer shares one offset space.
        occurrences = [
            MarkerOccurrence(
                (start + occurrence.start) if start is not None else None,
                (start + occurrence.end) if start is not None else None,
                occurrence.raw,
                occurrence.ids,
            )
            for occurrence in iter_evidence_markers(piece)
        ]
        segment = ClaimSegment(start, end, piece, [])
        has_claim_text = bool(strip_evidence_markers(piece))
        for occurrence in occurrences:
            offset = (
                occurrence.start - start
                if start is not None and occurrence.start is not None
                else None
            )
            prefix = piece[:offset] if offset is not None else ""
            if strip_evidence_markers(prefix).strip():
                # Claim text precedes the marker inside this sentence.
                occurrence.attachment = "within_sentence"
                segment.markers.append(occurrence)
            elif text_segments:
                # Sentence boundary: the trailing-citation convention attaches
                # the marker back to the nearest preceding claim.
                occurrence.attachment = "trailing_citation"
                text_segments[-1].markers.append(occurrence)
            elif has_claim_text:
                # No preceding claim anywhere; the marker leads its own
                # sentence's text.
                occurrence.attachment = "within_sentence"
                segment.markers.append(occurrence)
            else:
                # Nothing to attach to: an explicit unresolved outcome.
                occurrence.attachment = "unresolved"
                unresolved.append(occurrence)
        if has_claim_text:
            text_segments.append(segment)
    claims = [segment for segment in text_segments if segment.markers]
    return claims, unresolved


_JSON_OUTPUT_REQUEST_PATTERN = re.compile(
    r"(?is)(?:"
    r"\b(?:return|respond|output|format|provide|give|answer)\b.{0,50}\bjson\b|"
    r"\b(?:as|in|en)\s+(?:valid\s+)?json\b|"
    r"\bjson\s+(?:please|s['’]il\s+vous\s+pla[iî]t)\b"
    r")"
)
_JSON_OUTPUT_NEGATION_PATTERN = re.compile(
    r"(?is)(?:"
    r"\b(?:do\s+not|don't|dont|never)\b.{0,60}\bjson\b|"
    r"\bno\s+json\b|"
    r"\bnot\s+(?:as|in)\s+json\b|"
    r"\b(?:ne|n')\b.{0,60}\bpas\b.{0,60}\bjson\b|"
    r"\b(?:pas\s+de|sans)\s+json\b"
    r")"
)
_JSON_CODE_FENCE_PATTERN = re.compile(
    r"(?is)\`\`\`(?:json)?\s*(.*?)\s*\`\`\`"
)
def _requests_json_output(prompt: str, instructions: str) -> bool:
    """Return whether the researcher explicitly requested JSON output.

    Negative directives are removed before positive matching so instructions
    such as "do not answer as JSON" can never disable the prose safeguard.
    """

    combined = f"{prompt}\n{instructions}"
    # A negative JSON directive makes the requested form ambiguous at best.
    # Fail toward prose rather than allowing a positive phrase elsewhere in the
    # request to disable the prose safeguard.
    if _JSON_OUTPUT_NEGATION_PATTERN.search(combined):
        return False
    return bool(_JSON_OUTPUT_REQUEST_PATTERN.search(combined))


def _json_payload_like(candidate: str) -> bool:
    """Return whether one candidate string is a JSON-shaped object or array."""

    value = str(candidate or "").strip()
    if not value.startswith(("{", "[")):
        return False
    try:
        return isinstance(json.loads(value), (dict, list))
    except (TypeError, ValueError, json.JSONDecodeError):
        closing = "}" if value.startswith("{") else "]"
        return value.endswith(closing) and bool(
            re.search(r'"[^"]{1,80}"\s*:', value[:4000])
        )


def _json_like_answer(text: str) -> bool:
    """Detect a JSON-dominated answer, including malformed fenced payloads."""

    candidate = str(text or "").strip()
    if _json_payload_like(candidate):
        return True

    # Local models often prefix a structured answer with a short courtesy line,
    # e.g. "Here is the answer:" followed by a JSON fence. Treat a fenced
    # object/array as the answer form when surrounding prose is only a small
    # preface/suffix or the structured payload dominates the response.
    for fenced in _JSON_CODE_FENCE_PATTERN.finditer(candidate):
        payload = fenced.group(1).strip()
        if not _json_payload_like(payload):
            continue
        surrounding = (candidate[: fenced.start()] + candidate[fenced.end() :]).strip()
        if len(surrounding) <= 200 or len(payload) >= max(200, len(surrounding) * 2):
            return True
    return False


# Match only the opening of an answer. Never strip text: citations, source
# qualification, and even a deliberately quoted opening must remain intact.
_NON_SUBSTANTIVE_RESEARCH_OPENING = re.compile(
    r"(?i)^\s*(?:"
    r"as\s+(?:derridai|an?\s+ai(?:\s+assistant)?)\s*[,!:—-]|"
    r"i\s+(?:will|shall|'ll|am\s+going\s+to)\s+"
    r"(?:provide|offer|present|deliver|give|conduct|undertake|"
    r"explore|examine|discuss|analy[sz]e|compare|outline)\b|"
    r"in\s+this\s+(?:(?:comprehensive|comparative|detailed|following)\s+)*"
    r"(?:analysis|response|answer|discussion|essay)\b"
    r")"
)
_EXPLICIT_RESEARCH_OPENING_REQUEST = re.compile(
    r"(?i)\b(?:start|begin|open)\s+(?:your\s+|the\s+)?"
    r"(?:answer|response)\s+(?:with|by)\b|"
    r"\b(?:start|begin|open)\s+with\b|"
    r"\b(?:write|respond|answer|narrate)\s+in\s+(?:the\s+)?first[- ]person\b|"
    r"\b(?:introduce\s+yourself|act\s+as\s+derridai)\b"
)


def _non_substantive_research_opening(
    answer: str,
    question: str,
    instructions: str,
    *,
    prose_required: bool,
) -> bool:
    """Flag formulaic openings only when they contradict the requested form.

    This is a soft prose-quality signal, not an evidence/validation failure.
    Explicit researcher instructions take precedence, and no output is rewritten.
    """
    if not prose_required or _EXPLICIT_RESEARCH_OPENING_REQUEST.search(
        f"{question}\n{instructions}"
    ):
        return False
    return bool(_NON_SUBSTANTIVE_RESEARCH_OPENING.match(answer))


def _generation_contract_issues(
    answer: str,
    evidence: Sequence[Mapping[str, Any]],
    *,
    prose_required: bool,
    require_evidence_markers: bool,
) -> list[str]:
    """Validate answer form and run-local evidence-marker integrity."""

    issues: list[str] = []
    if prose_required and _json_like_answer(answer):
        issues.append("structured_json")

    used_ids = extract_evidence_ids(answer)
    if require_evidence_markers and not used_ids:
        issues.append("missing_evidence_markers")
    return issues


def unknown_evidence_markers(
    answer: str,
    evidence: Sequence[Mapping[str, Any]],
) -> list[str]:
    """Marker IDs the answer uses that the current evidence packet cannot back.

    Unknown markers are checked on every generation attempt in both citation
    modes (cELF remediation D14). With binding enabled the caller treats them
    as a blocking contract issue; with binding disabled they are warned about
    and kept unbound — an invalid marker is never silently bound, and a
    disabled binding never turns a marker into support.
    """
    valid_ids = {
        str(item.get("evidence_id") or "").strip()
        for item in evidence
        if str(item.get("evidence_id") or "").strip()
    }
    return sorted({
        evidence_id
        for evidence_id in extract_evidence_ids(answer)
        if evidence_id not in valid_ids
    })


def generation_attempt_contract(
    answer: str,
    evidence: Sequence[Mapping[str, Any]],
    *,
    prose_required: bool,
    bind_citations: bool,
    prompt: str,
    instructions: str,
) -> tuple[list[str], list[str]]:
    """Evaluate one generation attempt against the output/evidence contract.

    Returns ``(contract_issues, unknown_marker_ids)``. The unknown-marker
    check runs on every attempt in both citation modes (D14): with binding
    enabled an unknown marker is a blocking contract issue; with binding
    disabled it stays out of the contract issues so the caller can warn and
    keep it unbound instead of rejecting or regenerating.
    """
    issues = _generation_contract_issues(
        answer,
        evidence,
        prose_required=prose_required,
        require_evidence_markers=bind_citations,
    )
    if _non_substantive_research_opening(answer, prompt, instructions, prose_required=prose_required):
        issues.append("non_substantive_opening")
    unknown = unknown_evidence_markers(answer, evidence)
    if unknown and bind_citations:
        issues.append("unknown_evidence_markers:" + ",".join(unknown))
    return issues, unknown


def _annotate_mla(evidence: list[EvidenceItem], answer: str) -> None:
    """Attach deterministic MLA 9 strings to each EvidenceRef for display and export.

    A title joins the in-text citation when one author has several works among the
    cited evidence (all evidence when nothing is cited), as MLA requires.
    """
    used = set(extract_evidence_ids(answer))
    scope = [item for item in evidence if item["evidence_id"] in used] or evidence
    works_by_author: dict[str, set[str]] = {}
    for item in scope:
        record = item["record"]
        works_by_author.setdefault(source_author(record), set()).add(source_work_label(record))
    for item in evidence:
        record = item["record"]
        item["mla_citation"] = mla_works_cited_entry(record)
        item["mla_in_text"] = mla_in_text(
            record, include_title=len(works_by_author.get(source_author(record), ())) > 1
        )


def _bind_sources(
    answer: str,
    evidence: list[EvidenceItem],
    include_works_cited: bool,
    *,
    citation_map: dict[str, str] | None = None,
) -> str:
    """Replace evidence markers with parenthetical citations.

    Rendering walks the marker ranges the declared grammar parsed, exactly
    once (cELF remediation R23/R24): the same ``iter_evidence_markers`` scan
    that extraction, provenance and the unbound-token report consume. Only
    those original ranges are ever rendered, and replacement text is never
    re-scanned — inserted titles and bibliographic text are literals, so a
    title like ``Study of [E1]`` rides the citation as written and is never
    re-parsed into a new citation. A tag whose evidence carries no citable
    form keeps its original marker text instead of degrading into a bare
    token or empty parentheses: an unrenderable citation stays visibly
    unbound.

    ``citation_map`` overrides the run's inline citations (for example with MLA
    in-text forms, without their parentheses) for exports.
    """
    if citation_map is None:
        citation_map = {
            item["evidence_id"]: item["inline_citation"]
            for item in evidence
        }

    used_ids = set(extract_evidence_ids(answer))
    # Generators do not always obey one citation wrapper exactly. Keep rendering
    # and durable claim/support persistence on the same accepted marker syntax.
    bound = _STRAY_MEMORY_TAG_PATTERN.sub("", answer)
    # One pass over the text: splice rendered citations at the parsed marker
    # offsets only. Because the scan never revisits replacement text, a marker
    # inside an inserted title or citation can never become a second citation.
    pieces: list[str] = []
    cursor = 0
    for occurrence in iter_evidence_markers(bound):
        if occurrence.start is None or occurrence.end is None:
            continue  # defensive: the scan always yields concrete offsets
        pieces.append(bound[cursor : occurrence.start])
        rendered = [str(citation_map.get(tag) or "").strip() for tag in occurrence.ids]
        if all(rendered):
            pieces.append("(" + "; ".join(dict.fromkeys(rendered)) + ")")
        else:
            # At least one tag in the marker has no citable form. Keep the
            # whole marker as its original text rather than mixing a citation
            # with a bare or empty token.
            pieces.append(occurrence.raw)
        cursor = occurrence.end
    pieces.append(bound[cursor:])
    bound = "".join(pieces)

    if include_works_cited and used_ids:
        # MLA 9 from each cited Record's metadata: alphabetical, one entry per work.
        citations = mla_works_cited([
            item["record"] for item in evidence if item["evidence_id"] in used_ids
        ])
        if citations:
            bound += "\n\n**Works Cited**\n\n" + "\n".join(citations)
    return bound


def _cosine(a: Any, b: Any) -> float:
    """Compatibility wrapper around the shared retrieval-scoring primitive."""

    return cosine_similarity(a, b)


def _distance_similarity(distance: float | None) -> float:
    """Legacy metric-unknown wrapper retained for memory/reranker compatibility."""

    return distance_to_relevance(distance)


def _mmr_select(
    candidates: list[dict[str, Any]],
    *,
    k: int,
    lambda_mult: float,
) -> list[dict[str, Any]]:
    """Compatibility wrapper that now preserves MMR objective provenance."""

    selected = mmr_select(
        candidates,
        limit=k,
        lambda_mult=lambda_mult,
        relevance=lambda candidate: float(
            candidate.get("relevance")
            if candidate.get("relevance") is not None
            else _distance_similarity(candidate.get("distance"))
        ),
        vector=lambda candidate: candidate.get("embedding"),
    )

    for item in selected:
        item.pop("embedding", None)
    return selected


def _tokenize(text: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[\wÀ-ÿ'-]+", str(text).casefold())
        if len(token) > 2
    }


def _rerank_candidate_text(item: Mapping[str, Any]) -> str:
    """Expose semantic attribution roles to rerankers."""

    record = item.get("record") if isinstance(item.get("record"), Mapping) else {}
    passage = str(item.get("_rerank_text") or record.get("text") or "")
    return rerank_attribution_context(record, passage)


def _lexical_rerank(query: str, docs: list[dict[str, Any]], top_n: int) -> list[dict[str, Any]]:
    q = _tokenize(query)
    scored: list[dict[str, Any]] = []
    for index, item in enumerate(docs):
        record = item["record"]
        text = " ".join([
            source_author(record),
            source_work_label(record),
            semantic_text(record, SPEAKER_ID),
            semantic_text(record, TOPICS_ID),
            semantic_text(record, CONCEPTS_ID),
            semantic_text(record, PERSONS_ID),
            _rerank_candidate_text(item),
        ])
        tokens = _tokenize(text)
        overlap = len(q & tokens) / max(1, len(q))
        author_tokens = _tokenize(source_author(record))
        source_author_overlap = len(q & author_tokens) / max(1, len(q))
        retrieval_bonus = 1.0 / (60.0 + index + 1.0)
        similarity = float(
            item.get("relevance")
            if item.get("relevance") is not None
            else _distance_similarity(item.get("distance"))
        )
        row = dict(item)
        # Explicit source-author agreement is stronger evidence of source scope
        # than merely mentioning the same author in passage text/metadata.
        row["rerank_score"] = (
            overlap * 2.0
            + source_author_overlap
            + similarity
            + retrieval_bonus
        )
        scored.append(row)
    return sorted(
        scored,
        key=lambda item: item.get("rerank_score", 0.0),
        reverse=True,
    )[:top_n]


def _cross_encoder_rerank(
    query: str,
    docs: list[dict[str, Any]],
    top_n: int,
    model_name: str,
    *,
    timeout_seconds: float | None,
) -> tuple[list[dict[str, Any]] | None, str | None, dict[str, Any]]:
    """Attempt CrossEncoder reranking without inventing a fallback path.

    Fallback routing belongs to the selected pipeline graph. This helper reports
    the operational failure; run_rag_pipeline then follows the configured
    on_unavailable/on_timeout/on_error edge.
    """

    scores, telemetry = predict_scores(
        [
            (
                query,
                _rerank_candidate_text(item),
            )
            for item in docs
        ],
        model_name=model_name,
        timeout_seconds=timeout_seconds,
    )
    if scores is None:
        reason = str(telemetry.get("fallback_reason") or "unavailable")
        return None, f"Cross-encoder unavailable ({reason}).", {
            **telemetry,
            "mode": "unavailable",
            "fallback_reason": reason,
        }

    ranked = []
    for item, score in zip(docs, scores):
        row = dict(item)
        row["rerank_score"] = score
        row["cross_encoder_score"] = score
        ranked.append(row)
    ranked.sort(key=lambda item: item["rerank_score"], reverse=True)
    return ranked[:top_n], None, {**telemetry, "mode": "cross_encoder"}


def _resolve_search_collections(
    store: ChromaStore,
    source_name: str,
    locales: list[str],
) -> list[dict[str, Any]]:
    descriptor_loader = getattr(store, "list_store_descriptors", None)
    stores = (
        descriptor_loader()
        if callable(descriptor_loader)
        else store.list_stores()
    )

    def with_selected_counts(
        rows: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        """Resolve counts only after source/language routing selected stores."""

        count_loader = getattr(store, "collection_count", None)
        counts: dict[str, int] = {}
        output: list[dict[str, Any]] = []
        for item in rows:
            row = dict(item)
            name = str(row.get("name") or "")
            if row.get("count") is None and name and callable(count_loader):
                if name not in counts:
                    counts[name] = int(count_loader(name))
                row["count"] = counts[name]
            output.append(row)
        return output
    source = next((item for item in stores if item["name"] == source_name), None)
    if source is None:
        raise ValueError(f"Collection {source_name!r} does not exist.")

    source_metadata = (
        source.get("metadata") if isinstance(source.get("metadata"), dict) else {}
    )
    system_kind = str(source_metadata.get("derridai_system_collection") or "").strip()
    if system_kind:
        raise ValueError(
            f"Collection {source_name!r} is a DerridAI system collection "
            f"({system_kind}) and cannot be used as a Research source collection."
        )

    requested = list(dict.fromkeys(locales or ["en", "fr"]))
    requested_set = set(requested)

    if source.get("collection_role") == "language":
        codes = set(source.get("language_codes") or [])
        if requested_set and not (codes & requested_set):
            return []
        row = dict(source)
        row["_rag_locales"] = list(codes & requested_set) or list(codes)
        return with_selected_counts([row])

    resolved: list[dict[str, Any]] = []
    for locale in requested:
        derived = next((
            item
            for item in stores
            if item.get("collection_role") == "language"
            and (
                item.get("source_collection") == source_name
                or item.get("name") == f"{source_name}_{locale}"
            )
            and locale in set(item.get("language_codes") or [])
        ), None)
        if derived:
            row = dict(derived)
            row["_rag_locales"] = [locale]
            row["_rag_route"] = f"{locale}:derived"
            resolved.append(row)
        else:
            # Keep one source-collection route per requested language rather
            # than merging en/fr into one query. This preserves bilingual
            # retrieval even when derivative collections have not been built.
            row = dict(source)
            row["_rag_locales"] = [locale]
            row["_rag_route"] = f"{locale}:source_fallback"
            resolved.append(row)

    if not resolved:
        row = dict(source)
        row["_rag_locales"] = list(source.get("language_codes") or ["en", "fr"])
        row["_rag_route"] = "source"
        resolved.append(row)
    return with_selected_counts(resolved)


def _pin_description(pin: Any) -> str:
    """A human-readable name for one requested selection pin, identifiers only."""
    if not isinstance(pin, dict):
        return "selection"
    if pin.get("collection") or pin.get("chroma_id"):
        return f"{pin.get('collection') or 'collection'}/{pin.get('chroma_id') or 'id'}"
    return f"record {pin.get('record_id') or '(no identity)'}"


def _selection_pin(selection: RAGEvidenceSelection) -> dict[str, Any]:
    """The caller's own pin identifiers for one selection — never record content.

    A missing-pin report echoes only what the requester supplied, so reporting
    an unresolvable selection cannot leak data the requester cannot see.
    """
    if selection.collection or selection.chroma_id:
        return {"collection": selection.collection, "chroma_id": selection.chroma_id}
    record = selection.record if isinstance(selection.record, dict) else {}
    return {"record_id": str(record.get("record_id") or "").strip() or None}


def _selected_evidence_candidates(
    request: RAGRunRequest, store: ChromaStore
) -> tuple[list[RetrievalCandidate], list[dict[str, Any]]]:
    """Resolve user-selected evidence to authoritative records.

    DB-backed researcher selections are sent as collection/id pairs so the full
    source stays server-side. Admin-only workspace selections may carry a record
    directly. The resulting candidate shape matches retrieval candidates and can
    therefore enter the existing context/citation pipeline unchanged.

    Every requested selection receives a disposition under the single
    evidence-admission policy (cELF remediation R21, D12): the same source
    resolution governs workspace input, ordinary retrieval and pinned choices.
    A selection whose pin cannot be rehydrated is reported exactly instead of
    being dropped silently, a selection without Record identity is refused
    explicitly, and a Record without a source document stays clearly advisory
    rather than entering the packet as sourced evidence.
    """
    from .provenance_memory import (
        SOURCE_ADVISORY,
        SOURCE_MISSING_IDENTITY,
        resolve_evidence_source,
    )

    def _disposition(pin: dict[str, Any], status: str, reason: str | None, **fields: Any) -> dict[str, Any]:
        return {
            "pin": pin,
            "status": status,
            "reason": reason,
            "advisory": status == "bound" and fields.get("source_document_id") is None,
            "record_id": fields.get("record_id"),
            "record_revision": fields.get("record_revision"),
            "source_document_id": fields.get("source_document_id"),
        }

    resolved: list[RetrievalCandidate] = []
    dispositions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for selection in request.selected_evidence or []:
        pin = _selection_pin(selection)
        record: dict[str, Any] | None = None
        collection = selection.collection
        chroma_id = selection.chroma_id
        if collection and chroma_id:
            record = store.get_record(collection, chroma_id)
            if not record:
                dispositions.append(_disposition(pin, "unresolved", "record_not_found"))
                continue
        elif isinstance(selection.record, dict) and selection.record:
            record = dict(selection.record)
            record.pop("updates", None)
        else:
            dispositions.append(_disposition(pin, "unresolved", "no_selection_identity"))
            continue
        resolution = resolve_evidence_source(record)
        if resolution["status"] == SOURCE_MISSING_IDENTITY:
            # External workspace input without a Record identity cannot
            # establish what it supports; refuse it explicitly.
            dispositions.append(_disposition(pin, "unresolved", "record_identity_required"))
            continue
        logical = str(record.get("record_id") or chroma_id or len(resolved))
        key = f"{collection or 'workspace'}::{logical}"
        if key in seen:
            dispositions.append(_disposition(pin, "duplicate", "already_selected"))
            continue
        seen.add(key)
        resolved.append({
            "id": chroma_id or logical,
            "collection": collection or "selected_workspace",
            "record": record,
            "distance": None,
            "rrf_score": 1.0,
            "rerank_score": 1.0,
            "retrieval_hits": [{"collection": collection or "workspace", "search_type": "selected", "rank": 0}],
            "selected_evidence": True,
        })
        if resolution["status"] == SOURCE_ADVISORY:
            # The selection stays usable as clearly unsourced, advisory
            # material; it never presents itself as sourced evidence.
            dispositions.append(_disposition(
                pin, "bound", "missing_source_document",
                record_id=resolution["record_id"],
                record_revision=resolution["record_revision"],
            ))
        else:
            dispositions.append(_disposition(
                pin, "bound", None,
                record_id=resolution["record_id"],
                record_revision=resolution["record_revision"],
                source_document_id=resolution["source_document_id"],
            ))
    return resolved, dispositions


def _candidate_diagnostic(item: Mapping[str, Any], rank: int) -> dict[str, Any]:
    """Bounded candidate lineage for non-persistent comparison/benchmark runs.

    Source text and arbitrary Record metadata are intentionally excluded. The
    retained fields are enough to compare membership, rank, retrieval route,
    and stage-specific scores without copying the corpus into diagnostics.
    """

    record = item.get("record") if isinstance(item.get("record"), Mapping) else {}
    return {
        "record_id": str(
            record.get("record_id")
            or item.get("chroma_id")
            or item.get("id")
            or ""
        ),
        "rank": rank,
        "collection": item.get("collection"),
        "selected_evidence": bool(item.get("selected_evidence")),
        "distance": item.get("distance"),
        "distance_metric": item.get("distance_metric"),
        "relevance": item.get("relevance"),
        "rrf_score": item.get("rrf_score"),
        "rerank_score": item.get("rerank_score"),
        "retrieval_hits": list(item.get("retrieval_hits") or []),
    }


def _candidate_diagnostics(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [
        diagnostic
        for rank, item in enumerate(rows, start=1)
        if (diagnostic := _candidate_diagnostic(item, rank))["record_id"]
    ]


def _fusion_scope(record: Mapping[str, Any], item: Mapping[str, Any]) -> tuple[str, str]:
    """The fusion key of one retrieval hit: its logical Record ID and document scope.

    Two hits share one fused candidate only when they name the same logical
    Record *and* the same source document. A Record ID reused under a second
    document (legacy or foreign data) stays a separate candidate; merging it
    would fuse two Records' retrieval evidence into a single row.
    """
    logical = str(record.get("record_id") or item.get("id") or "")
    scope = str(record.get("source_document_id") or "")
    return logical, scope


def _fuse_retrieval_hits(
    raw_results: list[dict[str, Any]], *, rrf_k: float
) -> tuple[dict[tuple[str, str], dict[str, Any]], set[str]]:
    """Rank-fuse retrieval hits, keeping each document's Records separate.

    Returns the fused candidates keyed by :func:`_fusion_scope` plus the set of
    logical Record IDs that appeared under more than one source document, so
    the caller can surface the ambiguity instead of hiding it in a merged row.
    """
    dedup: dict[tuple[str, str], dict[str, Any]] = {}
    scopes_by_id: dict[str, set[str]] = {}
    for item in raw_results:
        record = item["record"]
        fusion_key = _fusion_scope(record, item)
        logical, scope = fusion_key
        scopes_by_id.setdefault(logical, set()).add(scope)
        rrf = 1.0 / (rrf_k + float(item.get("search_rank") or 1))
        if fusion_key not in dedup:
            row = dict(item)
            row["rrf_score"] = rrf
            row["retrieval_hits"] = [{
                "collection": item.get("collection"),
                "search_type": item.get("search_type"),
                "rank": item.get("search_rank"),
            }]
            dedup[fusion_key] = row
        else:
            dedup[fusion_key]["rrf_score"] += rrf
            dedup[fusion_key]["retrieval_hits"].append({
                "collection": item.get("collection"),
                "search_type": item.get("search_type"),
                "rank": item.get("search_rank"),
            })
            # Distances from cosine, L2, and inner-product collections are
            # not directly comparable. Prefer the best normalized relevance and
            # carry the distance/metric that produced it for traceability.
            old_relevance = dedup[fusion_key].get("relevance")
            new_relevance = item.get("relevance")
            if new_relevance is not None and (
                old_relevance is None or float(new_relevance) > float(old_relevance)
            ):
                dedup[fusion_key]["distance"] = item.get("distance")
                dedup[fusion_key]["distance_metric"] = item.get("distance_metric")
                dedup[fusion_key]["relevance"] = float(new_relevance)
    ambiguous = {
        logical for logical, scopes in scopes_by_id.items() if len(scopes) > 1
    }
    return dedup, ambiguous


def run_rag_pipeline(
    request: RAGRunRequest,
    store: ChromaStore,
    *,
    progress: Callable[[str, int, int, str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    owner: str | None = None,
    on_generation_delta: Callable[[str], None] | None = None,
    stop_after_context: bool = False,
    thread_audit: dict[str, Any] | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    stages: list[dict[str, Any]] = []
    warnings: list[str] = []
    thread_audit = copy.deepcopy(thread_audit)
    thread_context = advisory_context(thread_audit, request.prompt)

    if request.pipeline_id:
        pipeline = pipeline_manager.get_definition(
            request.pipeline_id,
            request.pipeline_version,
        )
        if pipeline is None:
            raise ValueError(
                f"Research pipeline {request.pipeline_id!r}"
                + (
                    f"@{request.pipeline_version}"
                    if request.pipeline_version is not None
                    else ""
                )
                + " was not found."
            )
    else:
        resolved = pipeline_manager.resolve("research")
        pipeline = PipelineDefinition.model_validate(resolved["pipeline"])
    config_resolution = resolve_pipeline_config(
        pipeline,
        settings_overrides=request.settings_pipeline_overrides,
        run_overrides=request.run_pipeline_overrides,
    )
    pipeline = config_resolution.effective
    pipeline_plan = compile_research_pipeline(pipeline)
    runtime_settings = resolve_research_runtime_settings(
        pipeline_plan,
        request.model_dump(mode="python"),
    )
    pipeline_summary = {
        "pipeline_id": pipeline.pipeline_id,
        "pipeline_version": pipeline.version,
        # The effective hash binds the trace to the configuration that actually
        # executed; the immutable Pipeline Studio baseline remains separately
        # identified for audit/reproduction.
        "pipeline_hash": config_resolution.effective_hash,
        "baseline_pipeline_hash": config_resolution.baseline_hash,
        "name": pipeline.name,
        "purpose": pipeline.purpose,
        "resolved_pipeline": pipeline.model_dump(mode="json"),
        "config_resolution": config_resolution.summary(),
    }

    def update(stage: str, current: int, total: int, detail: str = "") -> None:
        if progress:
            progress(stage, current, total, detail)

    def check_cancel() -> None:
        if cancelled and cancelled():
            raise InterruptedError("RAG job cancelled.")

    provider = request.provider
    model = provider_engines.default_model(provider, request.model)
    effective_query_decomposition = (
        (request.query_decomposition or bool(thread_context)) and pipeline_plan.query_decomposition_available
    )
    if not model and (effective_query_decomposition or not stop_after_context):
        raise ValueError("No generation model selected.")

    # Step 1-2: query metadata/decomposition, adapted from the supplied pipeline.
    stage_start = time.perf_counter()
    update("query_metadata", 0, 1, "Decomposing the research prompt")
    parsed_query: dict[str, Any] = {}
    if effective_query_decomposition:
        decomposition_prompt = (
            contextual_query_prompt(request.prompt, request.instructions or "", thread_context)
            if thread_context else QUERY_TEMPLATE.format(
                prompt=request.prompt, instructions=request.instructions or "",
            )
        )
        try:
            parsed_query = structured_chat_complete(
                provider=provider,
                model=model,
                base_url=request.base_url,
                api_key=request.api_key,
                prompt=decomposition_prompt,
                options=request.generation,
                max_tokens=runtime_settings.query_decomposition_num_predict,
                validate=validate_contextual_query if thread_context else None,
                attempts=2,
                cancelled=cancelled,
            )
        except InterruptedError:
            raise
        except Exception as exc:
            warnings.append(
                f"Query decomposition failed ({exc}); using the original prompt."
            )
            parsed_query = {}
    # Derived query translation lives here and only here. prompt_query_fr is a
    # retrieval aid for this request and response_language chooses the answer
    # language; the interface locale picks collections. None of them is a
    # statement about any Record's text, and none may feed the documentary
    # translation disclosure (owner ruling D20): the disclosure resolver reads
    # only the Record's declared documentary fields, and the disclosure never
    # feeds back into query metadata. The two translation surfaces stay
    # independent by construction.
    query_metadata: QueryDecomposition = {
        "prompt_query": str(
            parsed_query.get("prompt_query")
            or request.prompt
        ).strip(),
        "prompt_query_fr": str(
            parsed_query.get("prompt_query_fr")
            or request.prompt
        ).strip(),
        # User instructions are authoritative request data. Query decomposition
        # may transform retrieval wording, but it must never invent, remove, or
        # reinterpret generation instructions.
        "prompt_instructions": str(request.instructions or "").strip(),
        # Retrieval/reranking limits are deterministic controls, not LLM
        # decisions. Pipeline Studio supplies the baseline; Settings and run
        # override layers have already been resolved into the effective pipeline.
        "limit_retrieval": int(request.k),
        "limit_reranking": int(request.rerank_top_n),
        "response_language": (
            request.response_language
            if request.response_language in {"en", "fr"}
            else str(parsed_query.get("response_language") or "en")
        ),
        "document_languages": [str(code) for code in request.locales],
    }
    if thread_audit is not None:
        thread_audit.update({
            "version": "research-thread-run-v2",
            "context_consumed": bool(thread_context) and not stop_after_context,
            "contextualization": {
                "contract": QUERY_CONTRACT,
                "attempted": bool(thread_context) and effective_query_decomposition,
                "fallback": bool(thread_context) and effective_query_decomposition and not bool(parsed_query),
                "provider": provider if thread_context and effective_query_decomposition else None,
                "model": model if thread_context and effective_query_decomposition else None,
                "original_question": request.prompt,
                "derived_query": query_metadata["prompt_query"],
                "derived_query_fr": query_metadata["prompt_query_fr"],
            },
        })
    decomposed_instructions = str(parsed_query.get("prompt_instructions") or "").strip()
    if decomposed_instructions and decomposed_instructions != query_metadata["prompt_instructions"]:
        warnings.append(
            "Query decomposition proposed instructions that differ from the user's request; "
            "the proposal was ignored."
        )
    stages.append({
        "name": "query_metadata",
        "seconds": time.perf_counter() - stage_start,
        "detail": query_metadata,
    })
    update("query_metadata", 1, 1, "Query decomposition complete")
    check_cancel()

    available_search_types = pipeline_plan.available_search_types
    effective_search_types = [
        search_type
        for search_type in request.search_types
        if search_type in available_search_types
    ]
    if not effective_search_types and not request.skip_retrieval:
        # The pipeline is the authoritative set of available retrieval stages.
        # A stale client may submit only a route the selected chain no longer
        # exposes, so fall back to the chain rather than silently retrieving zero.
        effective_search_types = [
            value
            for value in ("similarity", "lexical", "mmr")
            if value in available_search_types
        ]
    if not request.skip_retrieval and not effective_search_types:
        raise ValueError("The selected Research pipeline has no usable retrieval route.")

    scope_started = time.perf_counter()
    filter_plan = request.filter_plan
    metadata_filter = normalize_metadata_filter(
        filter_plan.metadata_filter if filter_plan else None
    )
    document_filter = normalize_document_filter(
        filter_plan.document_filter if filter_plan else None
    )
    filter_detail: dict[str, Any] = {
        "source": filter_plan.source if filter_plan else None,
        "metadata_filter": metadata_filter,
        "document_filter": document_filter,
        "metadata_fields": sorted(metadata_filter_fields(metadata_filter)),
    }

    scope_seconds = time.perf_counter() - scope_started
    selected_candidates, selected_dispositions = _selected_evidence_candidates(request, store)
    # Every requested selection's disposition is retained for the run record;
    # unresolved pins are also surfaced as warnings, naming exactly the pin
    # that failed and nothing else (R21).
    unresolved_selections = [
        item for item in selected_dispositions if item.get("status") != "bound"
    ]
    if unresolved_selections:
        named = unresolved_selections[:10]
        warnings.append(
            "Selected evidence could not be admitted: "
            + "; ".join(
                f"{_pin_description(item.get('pin'))} ({item.get('reason')})" for item in named
            )
            + (f"; and {len(unresolved_selections) - len(named)} more" if len(unresolved_selections) > len(named) else "")
            + "."
        )
    if metadata_filter or document_filter:
        # Pinned evidence is user-curated and is not removed by the retrieval
        # filter; record the exception so audit views can label it.
        filter_detail["selected_evidence_exempt_count"] = len(selected_candidates)
    if pipeline_plan.scope_stage_id:
        stages.append(
            {
                "name": "research_scope",
                "seconds": round(scope_seconds, 6),
                "detail": {
                    "active": bool(metadata_filter or document_filter),
                    "source": filter_detail["source"],
                    "metadata_fields": filter_detail["metadata_fields"],
                    "document_filter_active": bool(document_filter),
                    "selected_evidence_exempt_count": filter_detail.get(
                        "selected_evidence_exempt_count", 0
                    ),
                },
            }
        )
    if request.skip_retrieval and not selected_candidates:
        raise ValueError(
            "Selected-evidence-only RAG requires at least one selected evidence record."
        )
    if not request.skip_retrieval and not str(request.source_collection or "").strip():
        raise ValueError("Select a source collection when retrieval is enabled.")

    # Step 3: semantic + lexical + MMR retrieval. Selected-evidence-only runs bypass
    # vector retrieval completely; ordinary runs pin selected evidence alongside
    # retrieved candidates so user-curated context cannot be dropped by reranking.
    stage_start = time.perf_counter()
    collections = [] if request.skip_retrieval else _resolve_search_collections(
        store,
        request.source_collection,
        list(request.locales),
    )
    if not request.skip_retrieval and not collections:
        raise ValueError(
            "No selected language collection matches the requested locale scope."
        )

    requested_retrieve_k = max(1, int(request.k))
    semantic_fetch_k = max(requested_retrieve_k, runtime_settings.semantic_fetch_k)
    lexical_fetch_k = max(requested_retrieve_k, runtime_settings.lexical_fetch_k)
    effective_retrieve_k = requested_retrieve_k
    automatic_sizing_detail: dict[str, Any] = {
        "enabled": bool(request.automatic_sizing),
        "collections": [],
    }
    if request.automatic_sizing and collections:
        sizing_started = time.perf_counter()
        for collection in collections:
            try:
                stats = store.record_size_stats(collection["name"])
                sizing = automatic_collection_sizing(
                    count=max(0, int(collection.get("count") or 0)),
                    median_record_chars=stats.get("median_record_chars"),
                    requested_k=requested_retrieve_k,
                    semantic_fetch_k=runtime_settings.semantic_fetch_k,
                    lexical_fetch_k=runtime_settings.lexical_fetch_k,
                    mmr_limit=runtime_settings.retrieval_mmr_limit,
                )
                sizing["sample_count"] = int(stats.get("sample_count") or 0)
            except Exception as exc:
                sizing = automatic_collection_sizing(
                    count=max(0, int(collection.get("count") or 0)),
                    median_record_chars=None,
                    requested_k=requested_retrieve_k,
                    semantic_fetch_k=runtime_settings.semantic_fetch_k,
                    lexical_fetch_k=runtime_settings.lexical_fetch_k,
                    mmr_limit=runtime_settings.retrieval_mmr_limit,
                )
                sizing["sample_count"] = 0
                sizing["fallback_reason"] = type(exc).__name__
            collection["_rag_automatic_sizing"] = sizing
            automatic_sizing_detail["collections"].append({
                "collection": collection["name"],
                "route": collection.get("_rag_route"),
                **sizing,
            })
            effective_retrieve_k = max(effective_retrieve_k, int(sizing["k"]))
            semantic_fetch_k = max(semantic_fetch_k, int(sizing["semantic_fetch_k"]))
            lexical_fetch_k = max(lexical_fetch_k, int(sizing["lexical_fetch_k"]))
        stages.append({
            "name": "automatic_sizing",
            "seconds": time.perf_counter() - sizing_started,
            "detail": automatic_sizing_detail,
        })
        query_metadata["limit_retrieval"] = effective_retrieve_k

    explicit_scope_text = "\n".join(
        value
        for value in (
            str(request.prompt or "").strip(),
            str(request.instructions or "").strip(),
        )
        if value
    )
    scope_work_summaries = _scope_work_summaries(store, collections)
    explicit_scope_groups = _mentioned_work_groups(
        scope_work_summaries,
        explicit_scope_text,
    )
    explicitly_named_works = _explicitly_named_works(
        scope_work_summaries,
        explicit_scope_text,
    )
    exclusive_scope_works = _exclusive_scope_works(
        explicit_scope_groups,
        explicit_scope_text,
        explicitly_named_works=explicitly_named_works,
    )
    mentioned_scope_authors = _mentioned_scope_authors(
        scope_work_summaries,
        explicit_scope_text,
    )
    source_subject_authors = _source_subject_authors(
        scope_work_summaries,
        explicit_scope_text,
    )
    if len(source_subject_authors) == 1:
        if not exclusive_scope_works:
            exclusive_scope_works = _author_scope_works(
                scope_work_summaries,
                source_subject_authors[0],
            )
        exclusive_scope_authors = source_subject_authors
    elif exclusive_scope_works and len(mentioned_scope_authors) == 1:
        exclusive_scope_authors = mentioned_scope_authors
    else:
        exclusive_scope_authors = []

    inferred_scope_filter = None
    if exclusive_scope_works:
        inferred_scope_filter = {"work": {"$in": exclusive_scope_works}}
    if exclusive_scope_authors:
        inferred_scope_filter = combine_metadata_filters(
            inferred_scope_filter,
            {"document_author": {"$in": exclusive_scope_authors}},
        )
    retrieval_metadata_filter = combine_metadata_filters(
        metadata_filter,
        inferred_scope_filter,
    )
    filter_detail["explicitly_named_works"] = explicitly_named_works
    filter_detail["mentioned_source_authors"] = mentioned_scope_authors
    filter_detail["inferred_source_authors"] = exclusive_scope_authors
    filter_detail["inferred_exclusive_works"] = exclusive_scope_works

    inferred_scope_exemptions = 0
    if (exclusive_scope_works or exclusive_scope_authors) and selected_candidates:
        allowed_works = set(exclusive_scope_works)
        allowed_authors = {
            _normalized_scope_text(author)
            for author in exclusive_scope_authors
        }
        for item in selected_candidates:
            record = item.get("record") if isinstance(item.get("record"), Mapping) else {}
            work_matches = (
                not allowed_works
                or source_work_label(record) in allowed_works
            )
            author_matches = (
                not allowed_authors
                or _normalized_scope_text(source_author(record)) in allowed_authors
            )
            if not (work_matches and author_matches):
                inferred_scope_exemptions += 1
        if inferred_scope_exemptions:
            # Pinned evidence is an intentional exception to inferred scope.
            # Record the actual out-of-scope pin count rather than silently
            # presenting the final evidence packet as scope-pure.
            filter_detail["selected_evidence_inferred_scope_exempt_count"] = (
                inferred_scope_exemptions
            )
            filter_detail["selected_evidence_exempt_count"] = max(
                int(filter_detail.get("selected_evidence_exempt_count") or 0),
                inferred_scope_exemptions,
            )

    if pipeline_plan.scope_stage_id and (exclusive_scope_works or exclusive_scope_authors):
        scope_stage = next(
            (stage for stage in reversed(stages) if stage["name"] == "research_scope"),
            None,
        )
        if scope_stage is not None:
            scope_stage["detail"]["active"] = True
            scope_stage["detail"]["inferred_exclusive_works"] = exclusive_scope_works
            scope_stage["detail"]["inferred_source_authors"] = exclusive_scope_authors
            scope_stage["detail"]["selected_evidence_exempt_count"] = filter_detail.get(
                "selected_evidence_exempt_count", 0
            )
            scope_stage["detail"]["selected_evidence_inferred_scope_exempt_count"] = (
                inferred_scope_exemptions
            )

    raw_results: list[dict[str, Any]] = []
    total_units = len(collections) * max(1, len(effective_search_types))
    unit = 0
    # Semantic-route failures that the lexical route absorbed. Each record keeps
    # the requested versus effective routes and the cause, so a fallback never
    # looks like successful similarity inference in the saved result (R31).
    semantic_route_fallbacks: list[dict[str, Any]] = []

    if request.skip_retrieval:
        update("retrieval", 1, 1, f"Retrieval skipped · {len(selected_candidates)} selected evidence records")

    for collection in collections:
        sizing = (
            collection.get("_rag_automatic_sizing")
            if request.automatic_sizing
            else None
        )
        collection_retrieve_k = int((sizing or {}).get("k") or requested_retrieve_k)
        collection_semantic_fetch_k = int(
            (sizing or {}).get("semantic_fetch_k") or semantic_fetch_k
        )
        collection_lexical_fetch_k = int(
            (sizing or {}).get("lexical_fetch_k") or lexical_fetch_k
        )
        collection_mmr_limit = int(
            (sizing or {}).get("mmr_limit") or runtime_settings.retrieval_mmr_limit
        )
        check_cancel()
        locale_codes = set(collection.get("_rag_locales") or collection.get("language_codes") or [])
        query = (
            query_metadata["prompt_query_fr"]
            if "fr" in locale_codes and "en" not in locale_codes
            else query_metadata["prompt_query"]
        )

        semantic_candidates: list[dict[str, Any]] = []
        if {"similarity", "mmr"} & set(effective_search_types):
            try:
                semantic_kwargs: dict[str, Any] = {}
                if retrieval_metadata_filter:
                    semantic_kwargs["where"] = retrieval_metadata_filter
                if document_filter:
                    semantic_kwargs["where_document"] = document_filter
                semantic_limit = min(
                    collection_semantic_fetch_k,
                    max(1, collection["count"]),
                )
                if isinstance(store, ChromaStore):
                    semantic_rows = store.semantic_candidates(
                        collection["name"],
                        query,
                        semantic_limit,
                        **semantic_kwargs,
                        include_embeddings="mmr" in effective_search_types,
                    )
                else:
                    semantic_rows = store.semantic_candidates(
                        collection["name"],
                        query,
                        semantic_limit,
                        **semantic_kwargs,
                    )
                semantic_candidates = _scope_rag_candidates(
                    semantic_rows,
                    collection,
                    locale_codes,
                )
            except ValueError as exc:
                # Precomputed-vector collections remain useful through the lexical
                # route even though they cannot embed a new query. The fallback
                # must be disclosed persistently, not only as a progress event:
                # the saved result records the requested versus effective routes
                # and the cause, and a true semantic failure never appears as
                # successful similarity inference (R31).
                if "lexical" not in effective_search_types:
                    raise
                semantic_route_fallbacks.append({
                    "collection": collection["name"],
                    "status": "failed",
                    "requested_routes": sorted({"similarity", "mmr"} & set(effective_search_types)),
                    "effective_routes": ["lexical"],
                    "error_type": type(exc).__name__,
                    "reason": str(exc)[:300],
                })
                update(
                    "retrieval",
                    unit,
                    total_units,
                    f"Semantic route unavailable for {collection['name']}: {exc}",
                )
                warnings.append(
                    f"Semantic retrieval route failed for collection {collection['name']!r} "
                    f"({type(exc).__name__}: {str(exc)[:200]}); the lexical route served "
                    "retrieval instead, so no similarity candidates were produced for "
                    "this run."
                )

        if "similarity" in effective_search_types:
            unit += 1
            update(
                "retrieval",
                unit,
                total_units,
                f"Similarity · {collection['name']} · {collection.get('_rag_route', '')}",
            )
            for rank, candidate in enumerate(
                semantic_candidates[:collection_retrieve_k],
                start=1,
            ):
                row = dict(candidate)
                row.pop("embedding", None)
                row["search_type"] = "similarity"
                row["search_rank"] = rank
                raw_results.append(row)

        if "lexical" in effective_search_types:
            unit += 1
            update(
                "retrieval",
                unit,
                total_units,
                f"Lexical · {collection['name']} · {collection.get('_rag_route', '')}",
            )
            lexical_kwargs: dict[str, Any] = {}
            if retrieval_metadata_filter:
                lexical_kwargs["where"] = retrieval_metadata_filter
            if document_filter:
                lexical_kwargs["where_document"] = document_filter
            collection_count = max(1, int(collection["count"]))
            lexical_pool_limit = min(collection_lexical_fetch_k, collection_count)
            if isinstance(store, ChromaStore):
                # Production Chroma can score the same deep lexical candidate
                # window while hydrating only the Records that can survive RRF.
                # Lightweight test/fake stores keep the historical call shape.
                lexical_rows = store.lexical_search(
                    collection["name"],
                    query,
                    min(collection_retrieve_k, collection_count),
                    **lexical_kwargs,
                    candidate_pool_size=lexical_pool_limit,
                )
            else:
                lexical_rows = store.lexical_search(
                    collection["name"],
                    query,
                    lexical_pool_limit,
                    **lexical_kwargs,
                )
            lexical_candidates = _scope_rag_candidates(
                lexical_rows,
                collection,
                locale_codes,
            )
            for rank, candidate in enumerate(
                lexical_candidates[:collection_retrieve_k],
                start=1,
            ):
                row = dict(candidate)
                row["collection"] = collection["name"]
                row["search_type"] = "lexical"
                row["search_rank"] = rank
                raw_results.append(row)

        if "mmr" in effective_search_types:
            unit += 1
            update(
                "retrieval",
                unit,
                total_units,
                f"MMR · {collection['name']} · {collection.get('_rag_route', '')}",
            )
            mmr = _mmr_select(
                semantic_candidates,
                k=min(collection_retrieve_k, collection_mmr_limit),
                lambda_mult=runtime_settings.retrieval_mmr_lambda,
            )
            for rank, candidate in enumerate(mmr, start=1):
                row = dict(candidate)
                row["search_type"] = "mmr"
                row["search_rank"] = rank
                raw_results.append(row)

    # Comparative/multi-author requests keep one seed per named source group.
    # Single unambiguous author/work requests were already constrained above;
    # the seed remains useful as a coverage guarantee within that closed scope.
    explicit_scope_seed_ids: set[str] = set()
    explicit_scope_seed_keys: set[tuple[str, str]] = set()
    explicit_scope_seed_detail: list[dict[str, Any]] = []
    scoped_query = "\n".join(
        value
        for value in (
            query_metadata["prompt_query"],
            query_metadata["prompt_query_fr"],
            explicit_scope_text,
        )
        if value
    ).strip()

    for group_index, works in enumerate(explicit_scope_groups, start=1):
        existing = next(
            (
                item
                for item in raw_results
                if source_work_label(item.get("record") or {}) in works
            ),
            None,
        )
        seed = existing
        if seed is None:
            for collection in collections:
                try:
                    scope_metadata_filter = combine_metadata_filters(
                        metadata_filter,
                        {"work": {"$in": works}},
                    )
                    scope_kwargs: dict[str, Any] = {}
                    if scope_metadata_filter:
                        scope_kwargs["where"] = scope_metadata_filter
                    if document_filter:
                        scope_kwargs["where_document"] = document_filter
                    scoped_rows = _scope_rag_candidates(
                        store.lexical_search(
                            collection["name"],
                            scoped_query,
                            min(4, max(1, int(collection.get("count") or 1))),
                            **scope_kwargs,
                        ),
                        collection,
                        set(
                            collection.get("_rag_locales")
                            or collection.get("language_codes")
                            or []
                        ),
                    )
                except Exception:
                    logger.debug(
                        "Explicit Research scope retrieval failed for %s",
                        works,
                        exc_info=True,
                    )
                    continue
                if scoped_rows:
                    seed = dict(scoped_rows[0])
                    seed["collection"] = collection["name"]
                    seed["search_type"] = "explicit_scope"
                    seed["search_rank"] = 1
                    raw_results.append(seed)
                    break

        if seed is None:
            explicit_scope_seed_detail.append(
                {"works": works, "matched": False, "record_id": None}
            )
            continue
        record = seed.get("record") if isinstance(seed.get("record"), Mapping) else {}
        logical = str(record.get("record_id") or seed.get("id") or "")
        if not logical:
            continue
        explicit_scope_seed_ids.add(logical)
        explicit_scope_seed_keys.add(_fusion_scope(record, seed))
        explicit_scope_seed_detail.append(
            {
                "works": works,
                "matched": True,
                "record_id": logical,
                "scope_label": source_work_label(record),
                "source_document_author": semantic_value(record, SOURCE_AUTHOR_ID),
                "group": group_index,
            }
        )

    # Deduplicate by logical record ID and document scope, retaining a
    # retrieval-rank fusion score. A key reused under a second document stays a
    # separate candidate and is reported instead of merged.
    update("deduplicate", 0, 1, f"Fusing {len(raw_results)} retrieval hits")
    dedup, ambiguous_fusion_ids = _fuse_retrieval_hits(
        raw_results, rrf_k=float(runtime_settings.rrf_k)
    )
    for logical in sorted(ambiguous_fusion_ids):
        warnings.append(
            f"Record {logical} was retrieved under more than one source document; "
            "the candidates were kept separate instead of merged."
        )

    for seed_key in explicit_scope_seed_keys:
        if seed_key not in dedup:
            continue
        dedup[seed_key]["explicit_scope_seed"] = True
        dedup[seed_key]["selection_role"] = "explicit_scope_seed"

    for item in selected_candidates:
        record = item["record"]
        fusion_key = _fusion_scope(record, item)
        # A selected source wins over the retrieved copy of the same logical
        # record and receives a deliberately dominant fusion score. The copy is
        # typed explicitly: rebinding the loop variable to an untyped dict
        # would leak a dict[str, object] binding into later loop inference.
        fused_row: dict[str, Any] = dict(item)
        fused_row["rrf_score"] = max(1.0, float((dedup.get(fusion_key) or {}).get("rrf_score") or 0.0))
        dedup[fusion_key] = fused_row

    deduped = sorted(
        dedup.values(),
        key=lambda item: (
            item.get("rrf_score", 0.0),
            float(
                item.get("relevance")
                if item.get("relevance") is not None
                else _distance_similarity(item.get("distance"))
            ),
        ),
        reverse=True,
    )
    fused_deduplicated_count = len(deduped)
    ranking_candidates = deduped
    region_collapse_detail: dict[str, Any] = {
        "enabled": bool(request.automatic_sizing and not request.skip_retrieval),
        "input_count": len(deduped),
        "output_count": len(deduped),
        "collapsed_records": 0,
    }
    if request.automatic_sizing and not request.skip_retrieval:
        collapse_started = time.perf_counter()
        ranking_candidates, collapse_counts = collapse_adjacent_candidates(deduped)
        region_collapse_detail.update(collapse_counts)
        stages.append({
            "name": "automatic_region_collapse",
            "seconds": time.perf_counter() - collapse_started,
            "detail": region_collapse_detail,
        })

    pre_rerank_diagnostics = (
        _candidate_diagnostics(ranking_candidates) if stop_after_context else []
    )
    update("deduplicate", 1, 1, f"{len(deduped)} unique records after rank fusion")
    stages.append({
        "name": "retrieval",
        "seconds": time.perf_counter() - stage_start,
        "detail": {
            "collections": list(dict.fromkeys(
            [item["name"] for item in collections]
            + [str(item.get("collection")) for item in selected_candidates if item.get("collection")]
        )),
            "retrieval_skipped": bool(request.skip_retrieval),
            "selected_evidence_count": len(selected_candidates),
            "filter_plan": filter_detail,
            "requested_search_types": list(request.search_types),
            "effective_search_types": list(effective_search_types),
            "semantic_route_fallbacks": semantic_route_fallbacks,
            "routes": [
                {
                    "collection": item["name"],
                    "route": item.get("_rag_route"),
                    "languages": item.get("_rag_locales", []),
                }
                for item in collections
            ],
            "raw_results": len(raw_results),
            "deduplicated_results": len(deduped),
        },
    })
    check_cancel()

    # Step 4: rerank and follow only fallback edges declared by the pipeline.
    stage_start = time.perf_counter()

    requested_reranker = request.reranker
    if requested_reranker == "cross_encoder" and pipeline_plan.cross_encoder_available:
        effective_reranker = "cross_encoder"
    elif requested_reranker == "lexical" and pipeline_plan.lexical_rerank_available:
        effective_reranker = "lexical"
    elif (
        requested_reranker == "cross_encoder"
        and pipeline_plan.rerank_strategy == "rerank.lexical_fallback"
    ):
        effective_reranker = "lexical"
    else:
        effective_reranker = "none"

    update("rerank", 0, 1, effective_reranker)
    rerank_query = "\n".join(
        value
        for value in (
            query_metadata["prompt_query"],
            query_metadata["prompt_query_fr"],
            explicit_scope_text,
        )
        if value
    ).strip()
    requested_top_n = (
        len(ranking_candidates)
        if request.skip_retrieval
        else runtime_settings.rerank_top_n
    )
    selected_pool = [
        item for item in ranking_candidates if item.get("selected_evidence")
    ]
    scope_seed_pool = [
        item
        for item in ranking_candidates
        if item.get("explicit_scope_seed") and not item.get("selected_evidence")
    ]
    pinned_pool = selected_pool + scope_seed_pool
    retrieved_pool = [
        item
        for item in ranking_candidates
        if not item.get("selected_evidence") and not item.get("explicit_scope_seed")
    ]
    effective_top_n = (
        len(ranking_candidates)
        if request.skip_retrieval
        else min(
            max(requested_top_n, len(pinned_pool)),
            max(1, len(ranking_candidates)),
        )
    )
    remaining_slots = max(0, effective_top_n - len(pinned_pool))
    post_diversity = pipeline_plan.post_rerank_diversity
    rerank_pool_limit = min(
        len(retrieved_pool),
        max(
            remaining_slots,
            remaining_slots * 3 if post_diversity != "none" else remaining_slots,
        ),
    )
    diversity_slots = min(remaining_slots, runtime_settings.diversity_limit)

    rerank_telemetry: dict[str, Any] = {"mode": effective_reranker}
    active_rerank_stage_id: str | None = None
    fallback_condition: str | None = None
    cross_encoder_calls = 0

    if request.skip_retrieval:
        reranked = pinned_pool or ranking_candidates
        for item in reranked:
            item["rerank_score"] = item.get("rerank_score", 1.0)
        reranked_retrieved: list[dict[str, Any]] = []
        selected_ranked = list(reranked)
    else:
        selected_ranked = []
        for item in selected_pool:
            row = dict(item)
            row["rerank_score"] = max(
                1.0,
                float(item.get("rerank_score") or 0.0),
            )
            selected_ranked.append(row)
        for item in scope_seed_pool:
            row = dict(item)
            row["selection_role"] = "explicit_scope_seed"
            row["rerank_score"] = float(
                item.get("rerank_score")
                if item.get("rerank_score") is not None
                else item.get("rrf_score") or 0.0
            )
            selected_ranked.append(row)

        reranked_retrieved = []
        if rerank_pool_limit and retrieved_pool:
            if effective_reranker == "cross_encoder":
                active_rerank_stage_id = pipeline_plan.rerank_stage_id
                cross_encoder_calls += 1
                attempted, rerank_warning, rerank_telemetry = _cross_encoder_rerank(
                    rerank_query,
                    retrieved_pool,
                    rerank_pool_limit,
                    runtime_settings.cross_encoder_model,
                    timeout_seconds=(
                        runtime_settings.cross_encoder_timeout_seconds
                        if runtime_settings.cross_encoder_timeout_seconds is not None
                        else settings.ollama_timeout_seconds
                    ),
                )
                if attempted is not None:
                    reranked_retrieved = attempted
                else:
                    reason = str(
                        rerank_telemetry.get("fallback_reason") or "unavailable"
                    )
                    fallback_condition = classify_cross_encoder_failure(reason)
                    fallback = pipeline_plan.rerank_fallback(fallback_condition)
                    if fallback and fallback[1] == "rerank.lexical_fallback":
                        active_rerank_stage_id = fallback[0]
                        effective_reranker = "lexical"
                        reranked_retrieved = _lexical_rerank(
                            rerank_query,
                            retrieved_pool,
                            rerank_pool_limit,
                        )
                        rerank_telemetry = {
                            **rerank_telemetry,
                            "mode": "lexical_fallback",
                            "fallback_condition": fallback_condition,
                            "fallback_stage_id": fallback[0],
                        }
                        warnings.append(
                            f"Cross-encoder fallback ({reason}); followed "
                            f"{fallback_condition} edge to lexical/vector fallback."
                        )
                    elif fallback and fallback[1] == "select.top_k":
                        active_rerank_stage_id = fallback[0]
                        effective_reranker = "none"
                        fallback_limit = max(
                            1,
                            int(
                                pipeline_plan.config_value(
                                    fallback[0],
                                    "limit",
                                    rerank_pool_limit,
                                )
                            ),
                        )
                        reranked_retrieved = [
                            dict(item)
                            for item in retrieved_pool[
                                : min(rerank_pool_limit, fallback_limit)
                            ]
                        ]
                        for item in reranked_retrieved:
                            item["rerank_score"] = item.get("rrf_score", 0.0)
                        rerank_telemetry = {
                            **rerank_telemetry,
                            "mode": "top_k_fallback",
                            "fallback_condition": fallback_condition,
                            "fallback_stage_id": fallback[0],
                        }
                        warnings.append(
                            f"Cross-encoder fallback ({reason}); followed "
                            f"{fallback_condition} edge to deterministic top-K."
                        )
                    else:
                        effective_reranker = "none"
                        reranked_retrieved = [
                            dict(item) for item in retrieved_pool[:rerank_pool_limit]
                        ]
                        for item in reranked_retrieved:
                            item["rerank_score"] = item.get("rrf_score", 0.0)
                        rerank_telemetry = {
                            **rerank_telemetry,
                            "mode": "none",
                            "fallback_condition": fallback_condition,
                        }
                        if rerank_warning:
                            warnings.append(
                                rerank_warning
                                + f" No {fallback_condition} fallback edge is configured; "
                                "retained fused retrieval order."
                            )
            elif effective_reranker == "lexical":
                active_rerank_stage_id = pipeline_plan.lexical_rerank_stage_id
                reranked_retrieved = _lexical_rerank(
                    rerank_query,
                    retrieved_pool,
                    rerank_pool_limit,
                )
            else:
                reranked_retrieved = retrieved_pool[:rerank_pool_limit]
                for item in reranked_retrieved:
                    item["rerank_score"] = item.get("rrf_score", 0.0)

        if post_diversity == "none":
            reranked_retrieved = reranked_retrieved[:remaining_slots]
        reranked = selected_ranked + reranked_retrieved

    stages.append({
        "name": "rerank",
        "seconds": time.perf_counter() - stage_start,
        "detail": {
            "mode": effective_reranker,
            "requested_mode": requested_reranker,
            "requested_top_n": requested_top_n,
            "rerank_pool_count": len(reranked_retrieved),
            "selected_evidence_pinned": len(selected_pool),
            "explicit_scope_seeds_pinned": len(scope_seed_pool),
            "active_stage_id": active_rerank_stage_id,
            "fallback_condition": fallback_condition,
            "cross_encoder_calls": cross_encoder_calls,
            "cross_encoder_model": (
                runtime_settings.cross_encoder_model
                if requested_reranker == "cross_encoder"
                else None
            ),
            "reranker_telemetry": rerank_telemetry,
        },
    })
    post_rerank_diagnostics = (
        _candidate_diagnostics(reranked) if stop_after_context else []
    )
    update("rerank", 1, 1, f"{len(reranked)} records after relevance reranking")
    check_cancel()

    if (
        not request.skip_retrieval
        and post_diversity != "none"
        and diversity_slots
    ):
        diversity_started = time.perf_counter()
        if post_diversity == "source_aware":
            diversified = source_aware_select(
                reranked_retrieved,
                limit=diversity_slots,
                relevance=lambda item: float(
                    item.get("rerank_score")
                    if item.get("rerank_score") is not None
                    else item.get("rrf_score") or 0.0
                ),
            )
        else:
            ranked_for_diversity: list[dict[str, Any]] = []
            denominator = max(1, len(reranked_retrieved) - 1)
            for index, item in enumerate(reranked_retrieved):
                row = dict(item)
                row["_diversity_relevance"] = 1.0 - (index / denominator)
                ranked_for_diversity.append(row)
            diversified = mmr_select(
                ranked_for_diversity,
                limit=diversity_slots,
                lambda_mult=runtime_settings.diversity_lambda,
                relevance=lambda item: float(item.get("_diversity_relevance") or 0.0),
                vector=lambda item: item.get("embedding"),
            )
            for item in diversified:
                item.pop("_diversity_relevance", None)

        reranked = selected_ranked + diversified
        stages.append({
            "name": "diversity",
            "seconds": time.perf_counter() - diversity_started,
            "detail": {
                "mode": post_diversity,
                "stage_id": pipeline_plan.diversity_stage_id,
                "input_count": len(reranked_retrieved),
                "output_count": len(diversified),
                "selected_evidence_pinned": len(selected_pool),
                "explicit_scope_seeds_pinned": len(scope_seed_pool),
                "lambda_mult": (
                    runtime_settings.diversity_lambda
                    if post_diversity == "mmr"
                    else None
                ),
                "limit": diversity_slots,
            },
        })
        update(
            "diversity",
            1,
            1,
            f"{len(reranked)} records retained after {post_diversity} diversity",
        )
        check_cancel()

    # Step 5: build compact evidence context.
    post_selection_diagnostics = (
        _candidate_diagnostics(reranked) if stop_after_context else []
    )
    context_candidates = list(reranked)
    context_expansion_detail: dict[str, Any] = {
        "enabled": bool(request.automatic_sizing),
        "anchor_count": len(reranked),
        "neighbor_count": 0,
    }
    if request.automatic_sizing:
        expansion_started = time.perf_counter()
        context_candidates, expansion_counts = expand_context_neighbors(
            reranked,
            load_document_records=store.document_records,
            total_char_limit=runtime_settings.evidence_total_char_limit,
        )
        context_expansion_detail.update(expansion_counts)
        stages.append({
            "name": "automatic_context_expansion",
            "seconds": time.perf_counter() - expansion_started,
            "detail": context_expansion_detail,
        })

    stage_start = time.perf_counter()
    context_candidates, excluded_scope_records = partition_scope_compatible_records(
        context_candidates,
        exclusive_scope_works,
        exclusive_scope_authors,
    )
    if excluded_scope_records:
        warnings.append(
            "Excluded out-of-scope records from inferred author/work scope: "
            + "; ".join(
                f"{item['record_id']} ({item['work'] or 'unknown work'})"
                for item in excluded_scope_records
            )
        )
    context_candidates, insufficient_records = partition_sufficient_records(
        context_candidates
    )
    if not request.automatic_sizing:
        # Preserve the historical manual-mode meaning of reranked_count: only
        # provenance-sufficient Records that can enter the evidence packet.
        reranked = context_candidates
    if insufficient_records:
        warnings.append(
            "Excluded provenance-incomplete records from evidence: "
            + "; ".join(
                f"{item['record_id']} missing {item['missing']}"
                for item in insufficient_records
            )
        )
    retrieval_context, works, evidence = _context_string(
        context_candidates,
        record_char_limit=runtime_settings.evidence_record_char_limit,
        total_char_limit=runtime_settings.evidence_total_char_limit,
        prompt_metadata=request.prompt_metadata,
        skip_overflow=request.automatic_sizing,
    )
    sufficiency_issues = evidence_sufficiency_issues(evidence)
    stages.append({
        "name": "retrieval_context",
        "seconds": time.perf_counter() - stage_start,
        "detail": {
            "evidence_count": len(evidence),
            "characters": len(retrieval_context),
            "sufficiency_issues": sufficiency_issues,
            "excluded_out_of_scope_records": excluded_scope_records,
            "excluded_insufficient_records": insufficient_records,
        },
    })
    update("context", 1, 1, f"{len(evidence)} evidence records packaged")
    if not evidence and insufficient_records:
        detail = "; ".join(
            f"{item['record_id']} missing {item['missing']}"
            for item in insufficient_records
        )
        raise ValueError(
            "RAG evidence sufficiency failed: every retrieved record lacks required "
            f"provenance ({detail})."
        )
    if not evidence:
        raise ValueError("RAG evidence sufficiency failed: retrieval produced no evidence records.")
    if sufficiency_issues:
        detail = "; ".join(
            f"{item['evidence_id']} missing {item['missing']}"
            for item in sufficiency_issues
        )
        raise ValueError(f"RAG evidence sufficiency failed: {detail}")
    check_cancel()

    retrieval_summary = {
        "raw_count": len(raw_results),
        # Items in the searched collections (counts only), for scaling fits.
        "scope_size": sum(max(0, int(item.get("count") or 0)) for item in collections),
        "deduplicated_count": fused_deduplicated_count,
        "ranking_region_count": len(ranking_candidates),
        "reranked_count": len(reranked),
        "evidence_count": len(evidence),
        "search_types": list(effective_search_types),
        "requested_search_types": list(request.search_types),
        "available_search_types": sorted(available_search_types),
        # Requested versus effective retrieval routes: a semantic route that
        # failed over to lexical is recorded here, never presented as having
        # run (R31).
        "semantic_route_fallbacks": semantic_route_fallbacks,
        "post_rerank_diversity": pipeline_plan.post_rerank_diversity,
        "k": request.k,
        "effective_k": effective_retrieve_k,
        "fetch_k": max(semantic_fetch_k, lexical_fetch_k),
        "requested_fetch_k": request.fetch_k,
        "automatic_sizing": automatic_sizing_detail,
        "automatic_region_collapse": region_collapse_detail,
        "automatic_context_expansion": context_expansion_detail,
        "semantic_fetch_k": semantic_fetch_k,
        "lexical_fetch_k": lexical_fetch_k,
        "lambda_mult": runtime_settings.retrieval_mmr_lambda,
        "retrieval_mmr_lambda": runtime_settings.retrieval_mmr_lambda,
        "diversity_lambda": runtime_settings.diversity_lambda,
        "rrf_k": runtime_settings.rrf_k,
        "reranker": effective_reranker,
        "requested_reranker": request.reranker,
        "rerank_top_n": runtime_settings.rerank_top_n,
        "effective_rerank_top_n": len(reranked),
        "query_decomposition": effective_query_decomposition,
        "query_transform_model_calls": 1 if effective_query_decomposition else 0,
        "cross_encoder_calls": cross_encoder_calls,
        "requested_query_decomposition": request.query_decomposition,
        "query_decomposition_num_predict": runtime_settings.query_decomposition_num_predict,
        "skip_retrieval": request.skip_retrieval,
        "selected_evidence_count": len(selected_candidates),
        "selected_evidence_dispositions": selected_dispositions,
        "filter_plan": filter_detail,
        "explicit_scope_groups": explicit_scope_seed_detail,
        "explicit_scope_seed_count": len(explicit_scope_seed_ids),
        "inferred_exclusive_scope_works": exclusive_scope_works,
        "inferred_source_authors": exclusive_scope_authors,
        "response_language": request.response_language,
        "evidence_record_char_limit": runtime_settings.evidence_record_char_limit,
        "evidence_total_char_limit": runtime_settings.evidence_total_char_limit,
        "evidence_sufficiency": {"passed": True, "issues": []},
    }

    if stop_after_context:
        return {
            "prompt": request.prompt,
            "research_thread": thread_audit,
            "prompt_contract": GENERATION_CONTRACT,
            "query_contract": QUERY_CONTRACT,
            "query_metadata": query_metadata,
            "answer": "",
            "raw_answer": "",
            "evidence": evidence,
            "works": works,
            "collections": [item["name"] for item in collections],
            "warnings": warnings,
            "stages": stages,
            "provider": provider,
            "model": model,
            "pipeline": pipeline_summary,
            "elapsed_seconds": time.perf_counter() - started,
            "retrieval": retrieval_summary,
            "diagnostics": {
                "candidate_retention": "complete_for_comparison",
                "pre_rerank": pre_rerank_diagnostics,
                "post_rerank": post_rerank_diagnostics,
                "post_selection": post_selection_diagnostics,
                "context_characters": len(retrieval_context),
            },
            "memory": {
                "mode": "skipped_for_non_persistent_dry_run",
                "warnings": [],
            },
            "dry_run": True,
        }

    # Advisory memory is chosen after the evidence packet exists so validated-claim
    # support can be checked against the Records this answer may actually cite.
    excluded_thread_response_ids: list[str] = []
    if thread_audit:
        excluded_thread_response_ids = [
            str(item["response_id"])
            for item in (thread_audit.get("context_selection") or {}).get("items", [])
            if item.get("role") == "assistant" and item.get("response_id")
        ]
    prior_response_memory, prior_claim_memory, memory_detail = memory_guidance(
        query_metadata["prompt_query"],
        use_responses=request.use_prior_response_memory,
        use_claims=request.use_prior_claim_memory,
        owner=owner,
        evidence=evidence,
        system_store=system_store,
        response_index_factory=lambda: ResponseMemoryIndex(store),
        claim_index_factory=lambda: ClaimMemoryIndex(store),
        excluded_response_ids=excluded_thread_response_ids,
    )
    warnings.extend(memory_detail["warnings"])

    # Step 6: generate answer.
    stage_start = time.perf_counter()
    update("generation", 0, 1, f"Invoking {provider} · {model}")
    generation_prompt = (THREAD_FOCUSED_PROMPT if thread_context else FOCUSED_PROMPT).format(
        prompt_query=request.prompt,
        thread_context=thread_context or "(none selected)",
        prompt_instructions=query_metadata["prompt_instructions"],
        response_language=("French" if query_metadata.get("response_language") == "fr" else "English"),
        prior_response_memory=prior_response_memory or "(none selected)",
        prior_claim_memory=prior_claim_memory or "(none selected)",
        context=retrieval_context,
    )
    generation_max_tokens = (
        request.generation.num_predict
        if request.generation and request.generation.num_predict
        else 8192
    )

    def generate_answer(
        prompt_text: str,
        delta_callback: Callable[[str], None] | None,
    ) -> str:
        return chat_complete(
            provider=provider,
            model=model,
            base_url=request.base_url,
            api_key=request.api_key,
            prompt=prompt_text,
            options=request.generation,
            json_mode=False,
            max_tokens=generation_max_tokens,
            cancelled=cancelled,
            on_delta=delta_callback,
        )

    raw_answer = generate_answer(generation_prompt, on_generation_delta)
    generation_attempts = 1
    prose_required = not _requests_json_output(
        request.prompt,
        request.instructions or "",
    )

    def evaluate_attempt(answer: str) -> tuple[list[str], list[str]]:
        """Contract issues plus unknown-marker IDs for one generation attempt.

        Unknown markers are checked on every attempt in both citation modes
        (cELF remediation D14): blocking when binding is enabled, warned and
        kept unbound when binding is disabled.
        """
        return generation_attempt_contract(
            answer,
            evidence,
            prose_required=prose_required,
            bind_citations=request.bind_citations,
            prompt=request.prompt,
            instructions=request.instructions or "",
        )

    def warn_unbound_unknown_markers(unknown: list[str]) -> None:
        if unknown and not request.bind_citations:
            warnings.append(
                "Generation cited evidence markers outside the current evidence packet ("
                + ", ".join(unknown)
                + "); citation binding is disabled, so they were kept unbound as prose."
            )

    contract_issues, unknown_markers = evaluate_attempt(raw_answer)
    warn_unbound_unknown_markers(unknown_markers)
    initial_contract_issues = list(contract_issues)
    output_contract_retry = bool(contract_issues)
    prose_contract_retry = "structured_json" in contract_issues
    if contract_issues:
        generation_attempts += 1
        if "structured_json" in contract_issues:
            warnings.append(
                "Generation returned structured JSON for a prose Research request; regenerated once."
            )
        if "missing_evidence_markers" in contract_issues:
            warnings.append(
                "Generation omitted required evidence markers; regenerated once before citation binding."
            )
        if any(issue.startswith("unknown_evidence_markers:") for issue in contract_issues):
            warnings.append(
                "Generation cited evidence markers outside the current evidence packet; regenerated once."
            )
        if "non_substantive_opening" in contract_issues:
            warnings.append(
                "Generation opened with a formulaic preamble; requested a direct scholarly answer."
            )
        correction_prompt = generation_prompt + (
            """

<OUTPUT_CONTRACT_CORRECTION>
The previous draft failed the Research output or evidence contract.
Return only cohesive scholarly prose with current evidence markers. Avoid JSON, schemas,
field-name wrappers such as title/introduction/themes, and fenced code blocks.
</OUTPUT_CONTRACT_CORRECTION>
"""
            if prose_required
            else """

<OUTPUT_CONTRACT_CORRECTION>
The previous draft failed the Research evidence contract.
Preserve the output form explicitly requested by the researcher. Ground substantive claims
with current evidence markers such as [[E0]], cite only IDs present in the current evidence
packet, and do not switch to prose unless the researcher requested prose.
</OUTPUT_CONTRACT_CORRECTION>
"""
        )
        if "non_substantive_opening" in contract_issues:
            correction_prompt += (
                "\n<OPENING_STYLE_CORRECTION>\n"
                "The previous draft began with a generic self-introduction or plan. "
                "Start immediately with a substantive finding or an evidence limitation. "
                "Do not announce what you intend to do. Preserve all source attribution, "
                "qualifications, and current evidence markers.\n"
                "</OPENING_STYLE_CORRECTION>"
            )
        raw_answer = generate_answer(correction_prompt, None)
        contract_issues, unknown_markers = evaluate_attempt(raw_answer)
        # D14: the unknown-marker check runs on the second attempt too, even
        # with binding disabled (warn, keep unbound; never silently drop it).
        warn_unbound_unknown_markers(unknown_markers)
        if "non_substantive_opening" in contract_issues:
            warnings.append(
                "The regenerated answer retained a generic introduction; its text was preserved."
            )
        # Stylistic noncompliance is diagnosable, not a reason to discard a
        # properly cited scholarly answer after the single bounded retry.
        blocking_issues = [
            issue for issue in contract_issues if issue != "non_substantive_opening"
        ]
        if blocking_issues:
            raise ValueError(
                "Research generation violated the output/evidence contract after one retry: "
                + ", ".join(blocking_issues)
            )
    stages.append({
        "name": "generation",
        "seconds": time.perf_counter() - stage_start,
        "detail": {
            "provider": provider,
            "model": model,
            "characters": len(raw_answer),
            "attempts": generation_attempts,
            "output_contract_retry": output_contract_retry,
            "prose_contract_retry": prose_contract_retry,
            "contract_issues_initial": initial_contract_issues,
            "contract_issues_final": contract_issues,
        },
    })
    update("generation", 1, 1, "Draft generated")
    check_cancel()

    # Step 7: bind evidence IDs to bibliographic citations.
    stage_start = time.perf_counter()
    answer = (
        _bind_sources(
            raw_answer,
            evidence,
            request.include_works_cited and prose_required,
        )
        if request.bind_citations
        else _STRAY_MEMORY_TAG_PATTERN.sub("", raw_answer)
    )
    if request.bind_citations:
        # A bare E-token outside marker syntax is a citation-shaped failure:
        # binding never sees it, so it ships as prose with no Works Cited
        # entry and no claim binding. Surface it instead of silently passing.
        unbound = unbound_evidence_tokens(raw_answer)
        if unbound:
            warnings.append(
                "Answer mentions evidence IDs outside citation markers ("
                + ", ".join(unbound)
                + "); they reached the reader as prose and were not bound as citations."
            )
    _annotate_mla(evidence, raw_answer)
    stages.append({
        "name": "bind_sources",
        "seconds": time.perf_counter() - stage_start,
        "detail": {
            "bound": request.bind_citations,
            "works": works,
        },
    })
    update("bind_sources", 1, 1, "Citations bound")

    return {
        "prompt": request.prompt,
        "research_thread": thread_audit,
        "prompt_contract": GENERATION_CONTRACT,
        "query_contract": QUERY_CONTRACT,
        "query_metadata": query_metadata,
        "answer": answer,
        "raw_answer": raw_answer,
        "evidence": evidence,
        "works": works,
        "collections": [item["name"] for item in collections],
        "warnings": warnings,
        "stages": stages,
        "provider": provider,
        "model": model,
        "pipeline": pipeline_summary,
        "elapsed_seconds": time.perf_counter() - started,
        "retrieval": retrieval_summary,
        "memory": memory_detail,
    }
