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

"""Prompt/schema version constants, the corpus-profile registry, and the Pydantic
response models validated against LLM output for segmentation, metadata, and
document-manifest inference.

Moved verbatim out of corpus_builder.py: these definitions have no dependency on
PdfCorpusRepository or PdfCorpusBuildManager, only on pydantic and corpus_metadata's
closed vocabularies, so extracting them unblocks every method that was previously
deferred by the circular import (extracted during the 0.70 decomposition).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..field_assertions import current_assertions
from .corpus_metadata import (
    DISCOURSE_ROLES,
    HYBRID_REQUIRED_FIELDS,
    REGION_TYPES,
    REVIEW_METADATA_FIELDS,
)

SCHEMA_VERSION = "pdf-corpus-v3"



SEGMENTATION_PROMPT_VERSION = "derridai-local-boundaries-v9"



METADATA_PROMPT_VERSION = "derridai-record-metadata-v16"



DOCUMENT_PROMPT_VERSION = "derridai-document-manifest-v5"



PROFILE_VERSION = "derrida-scholarly-v12"



# --- Documentary translation disclosure (finding Q27, owner ruling D20) -------
#
# Whether documentary text was translated — and by what method — is provenance,
# not configuration. A translation flag alone cannot identify the method, so
# the disclosure distinguishes four states: original, human translation, known
# machine translation, and unknown (a translation declared with no declared
# method). Settings choose the retrieval locale and the pipeline configuration;
# the disclosure records what happened to the text, never what was configured.
# Derived query translation (Research-time) and UI localization are separate
# subsystems and never feed this record-level contract.

TRANSLATION_METHOD_FIELD = "translation_method"
TRANSLATION_FLAG_FIELD = "document_is_translation"

TRANSLATION_METHOD_ORIGINAL = "original"
TRANSLATION_METHOD_HUMAN = "human_translation"
TRANSLATION_METHOD_MACHINE = "machine_translation"

TRANSLATION_METHODS: tuple[str, ...] = (
    TRANSLATION_METHOD_ORIGINAL,
    TRANSLATION_METHOD_HUMAN,
    TRANSLATION_METHOD_MACHINE,
)

# The resolved disclosure state when a translation is declared but its method
# is not. "unknown" is the honest label for a missing method; it is never
# replaced by an invented one (CORE-ID-017 family: omitted != unavailable != a
# value, and a missing method stays unknown).
TRANSLATION_STATUS_UNKNOWN = "unknown"



class DocumentManifestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = None
    short_title: str | None = None
    original_title: str | None = None
    document_author: str | None = None
    translator: str | None = None
    publisher: str | None = None
    publication_place: str | None = None
    publication_year: int | str | None = None
    edition: str | None = None
    isbn: str | None = None
    language: str | None = None
    original_language: str | None = None
    document_is_translation: bool | None = None
    # How the text came to be in its current language. Optional and closed:
    # an out-of-vocabulary value is a validation failure at this boundary, and
    # a missing value stays unknown rather than acquiring an invented method.
    # The literals mirror TRANSLATION_METHODS; the suite pins the two together
    # by accepting every vocabulary member and refusing everything else.
    translation_method: Literal["original", "human_translation", "machine_translation"] | None = None
    document_type: str | None = None
    main_text_start_page: int | None = None
    main_text_end_page: int | None = None
    notes: str = ""

    @field_validator("notes", mode="before")
    @classmethod
    def normalize_nullable_notes(cls, value: Any) -> str:
        # Optional LLM manifest notes may be JSON null. Normalize that at
        # the schema boundary so an internal validation detail never reaches UI.
        return "" if value is None else str(value)


def normalize_translation_method(value: Any) -> str | None:
    """Map one declared translation method onto the closed vocabulary.

    Nothing declared (``None`` or blank) stays ``None`` — unknown, never
    invented. A value outside the vocabulary is refused clearly instead of
    being silently dropped or guessed: the method is a contract fact about the
    text's provenance, and a discarded or fabricated one would misrepresent
    what a reader is looking at.
    """
    if value is None:
        return None
    if isinstance(value, str):
        candidate = value.strip()
        if not candidate:
            return None
        if candidate in TRANSLATION_METHODS:
            return candidate
    raise ValueError(
        f"{TRANSLATION_METHOD_FIELD} must be one of {', '.join(TRANSLATION_METHODS)}; "
        "an unknown method is represented by leaving the field undeclared."
    )


def _declared_record_value(record: Mapping[str, Any], field_name: str) -> tuple[Any, bool]:
    """Resolve one declared documentary field on a Record.

    The selected FieldAssertion is authoritative and a top-level projection is
    the compatibility fallback — the same order ``research_semantics`` uses.
    Returns ``(value, declared)``: ``declared`` is False when the Record says
    nothing about the field, which is not the same thing as a declared value.
    """
    if isinstance(record.get("field_assertions"), dict):
        mutable = dict(record)
        for assertion in current_assertions(mutable):
            if assertion.field_name != field_name:
                continue
            if assertion.value_status == "confirmed_absent":
                return None, True
            if assertion.value_status == "present":
                return assertion.value, True
            return None, True
    if field_name in record:
        return record.get(field_name), True
    return None, False


def _disclosure_text(value: Any) -> str:
    """Render one declared reference value; segmentation may inherit a list."""
    if isinstance(value, (list, tuple, set)):
        return ", ".join(str(item).strip() for item in value if str(item or "").strip())
    return str(value or "").strip()


def translation_disclosure(record: Mapping[str, Any]) -> dict[str, Any]:
    """Resolve the documentary translation disclosure for one Record.

    The disclosure carries what the Record declares about how its text came to
    be in its current language — original, human translation, known machine
    translation, or unknown — plus the original reference when the Record names
    one. Nothing is invented: a missing method stays unknown, an undeclared
    translation status stays undeclared (``status`` None — omitted, not a
    state), and a contradiction between declarations is surfaced as a visible
    issue instead of being silently resolved.
    """
    issues: list[str] = []
    method_raw, method_declared = _declared_record_value(record, TRANSLATION_METHOD_FIELD)
    flag_raw, flag_declared = _declared_record_value(record, TRANSLATION_FLAG_FIELD)

    method: str | None = None
    if method_declared and method_raw is not None:
        if isinstance(method_raw, str) and method_raw.strip() in TRANSLATION_METHODS:
            method = method_raw.strip()
        else:
            issues.append(
                f"{TRANSLATION_METHOD_FIELD} value {method_raw!r} is outside the disclosure "
                f"vocabulary ({', '.join(TRANSLATION_METHODS)}); treated as unknown."
            )

    flag: bool | None = None
    if flag_declared and flag_raw is not None:
        if isinstance(flag_raw, bool):
            flag = flag_raw
        else:
            issues.append(
                f"{TRANSLATION_FLAG_FIELD} value {flag_raw!r} is not a boolean; "
                "treated as undeclared."
            )

    if method is not None:
        status: str | None = method
    elif flag is False:
        # "Not a translation" is a declaration of originality, not a guess.
        status = TRANSLATION_METHOD_ORIGINAL
    elif flag is True:
        status = TRANSLATION_STATUS_UNKNOWN
    else:
        status = None

    if method == TRANSLATION_METHOD_ORIGINAL and flag is True:
        issues.append(
            f"declares {TRANSLATION_METHOD_FIELD}='original' while also declaring "
            f"{TRANSLATION_FLAG_FIELD}=true"
        )
    if method in (TRANSLATION_METHOD_HUMAN, TRANSLATION_METHOD_MACHINE) and flag is False:
        issues.append(
            f"declares {TRANSLATION_METHOD_FIELD}='{method}' while also declaring "
            f"{TRANSLATION_FLAG_FIELD}=false"
        )

    original_title, _ = _declared_record_value(record, "original_title")
    original_language, _ = _declared_record_value(record, "original_language")
    translator, _ = _declared_record_value(record, "translator")
    return {
        "declared": method_declared or flag_declared,
        "method": method,
        "status": status,
        "translation_flag": flag,
        "original_title": _disclosure_text(original_title),
        "original_language": _disclosure_text(original_language),
        "translator": _disclosure_text(translator),
        "issues": issues,
    }


def translation_disclosure_text(disclosure: Mapping[str, Any]) -> str:
    """Render one resolved disclosure as a deterministic sentence.

    This is a data contract for consumers — evidence envelopes, audit views,
    citations — not a UI string. User-facing localization stays with the locale
    dictionaries; D20 keeps the choice of interface language separate from
    what happened to the documentary text. An undeclared disclosure renders
    empty so a Record that asserts nothing about translation adds no noise.
    """
    issues = [str(issue).strip() for issue in disclosure.get("issues") or [] if str(issue).strip()]
    status = str(disclosure.get("status") or "")
    if not status:
        # Nothing resolvable was declared. A bare undeclared Record renders
        # empty (no noise); a declaration the contract cannot use still has to
        # be visible — an issue is never silently dropped.
        return ("Disclosure review needed: " + "; ".join(issues)) if issues else ""
    if status == TRANSLATION_METHOD_MACHINE:
        parts = ["Machine-translated text; not the author's original wording."]
    elif status == TRANSLATION_METHOD_HUMAN:
        parts = ["Human translation."]
    elif status == TRANSLATION_METHOD_ORIGINAL:
        parts = ["Text in its original language; not a translation."]
    else:
        parts = ["Translation declared; method unknown."]
    translator = str(disclosure.get("translator") or "").strip()
    if translator and status != TRANSLATION_METHOD_ORIGINAL:
        parts.append(f"Translated by {translator}.")
    original_title = str(disclosure.get("original_title") or "").strip()
    if original_title:
        parts.append(f"Original: {original_title}.")
    original_language = str(disclosure.get("original_language") or "").strip()
    if original_language:
        parts.append(f"Original language: {original_language}.")
    if issues:
        parts.append("Disclosure review needed: " + "; ".join(issues))
    return " ".join(parts)



class ScholarlyBoundaryChangeModel(BaseModel):
    """Profile-specific change flags for the legacy single-boundary response."""

    model_config = ConfigDict(extra="forbid")
    speaker: bool = False
    position_holder: bool = False
    stance: bool = False
    target: bool = False
    quotation_frame: bool = False
    discourse_role: bool = False
    argumentative_move: bool = False


def _unreported_confidence(value: Any, fallback: Any) -> Any:
    """Map a boolean model confidence to the boundary's "not reported" value.

    Python's ``True`` is an ``int``, so pydantic's lax mode coerces a model
    answering ``"confidence": true`` into ``1.0`` — fabricating maximum
    certainty the model never expressed (the false-certainty failure D06's
    confidence contract forbids). A boolean is malformed input, not a score:
    read it as if the model had not reported confidence at all, so the field
    takes the ordinary "confidence missing" review path.
    """
    return fallback if isinstance(value, bool) else value


class BoundaryDecisionModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    after_block_id: str
    decision: Literal["split", "keep", "uncertain"] = "uncertain"
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    reason: str = ""
    change: ScholarlyBoundaryChangeModel = Field(default_factory=ScholarlyBoundaryChangeModel)

    @field_validator("confidence", mode="before")
    @classmethod
    def _boolean_confidence_reads_as_unreported(cls, value: Any) -> Any:
        # This field's absent value is its 0.0 default, so an unreported
        # boolean reads exactly like a model that stayed silent.
        return _unreported_confidence(value, 0.0)



class EvidenceChoiceModel(BaseModel):
    """A model's choice among candidate source blocks: which ones support a field value."""
    model_config = ConfigDict(extra="forbid")
    block_ids: list[str] = Field(default_factory=list, max_length=20)
    reason: str = Field(default="", max_length=600)


class PageMarkerChoiceModel(BaseModel):
    """A model's choice among candidate lines: which ones are printed page numbers."""
    model_config = ConfigDict(extra="forbid")
    page_marker_ids: list[int] = Field(default_factory=list, max_length=400)


class SegmentationResponseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    boundaries: list[BoundaryDecisionModel] = Field(default_factory=list)



class ReconciliationDecisionModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    after_block_id: str
    decision: Literal["split", "keep"]
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    reason: str = ""



class ReconciliationResponseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decisions: list[ReconciliationDecisionModel] = Field(default_factory=list)



class FieldEvidenceModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    block_ids: list[str] = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    reason: str = ""

    @field_validator("confidence", mode="before")
    @classmethod
    def _boolean_confidence_reads_as_unreported(cls, value: Any) -> Any:
        return _unreported_confidence(value, None)



class RecordMetadataModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    language: str | None = None
    region_type: str | None = None
    region_author: str | None = None
    primary_text: bool | None = None
    speaker: str | None = None
    position_holder: str | None = None
    target: str | None = None
    discourse_role: str | None = None
    proposition_status: str | None = None
    semantic_function: list[str] = Field(default_factory=list)
    stance: str | None = None
    claim_scope: str | None = None
    is_direct_quote: bool | None = None
    quoted_speaker: str | None = None
    quoted_author: str | None = None
    quoted_work: str | None = None
    quoted_position_holder: str | None = None
    quoted_addressee: str | None = None
    quoted_referent: str | None = None
    quotation_chain: list[str] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)
    concepts: list[str] = Field(default_factory=list)
    persons: list[str] = Field(default_factory=list)
    works_referenced: list[str] = Field(default_factory=list)



class MetadataResponseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metadata: RecordMetadataModel = Field(default_factory=RecordMetadataModel)
    field_evidence: dict[str, FieldEvidenceModel] = Field(default_factory=dict)
    review_reason: str = ""



# These are segmentation signals for the built-in Derrida scholarly profile, not
# universal metadata fields. Keeping the transport type profile-specific prevents
# arbitrary schema fields from silently becoming segmentation dimensions.
ScholarlyBoundaryDimension = Literal[
    "speaker", "position_holder", "stance", "target", "quotation_frame",
    "discourse_role", "argumentative_move",
]

SCHOLARLY_SEGMENTATION_DIMENSIONS: tuple[ScholarlyBoundaryDimension, ...] = (
    "speaker",
    "position_holder",
    "stance",
    "target",
    "quotation_frame",
    "discourse_role",
    "argumentative_move",
)


def segmentation_dimensions_for_profile(profile: dict[str, Any]) -> tuple[str, ...]:
    """Return the explicitly configured segmentation semantics for one corpus profile.

    Segmentation roles are part of a profile contract, not a projection of the
    MetadataSchema. A custom metadata field therefore cannot become a boundary
    signal merely because it shares a name or group with a scholarly field.
    """
    contract = profile.get("segmentation_contract")
    if not isinstance(contract, dict):
        raise ValueError("Corpus profile is missing its segmentation_contract.")
    dimensions = contract.get("boundary_dimensions")
    if not isinstance(dimensions, list) or not dimensions:
        raise ValueError("Corpus profile segmentation_contract has no boundary_dimensions.")
    normalized = tuple(str(value).strip() for value in dimensions if str(value).strip())
    if len(normalized) != len(dimensions) or len(set(normalized)) != len(normalized):
        raise ValueError("Corpus profile segmentation boundary_dimensions must be unique non-empty names.")
    return normalized



class BatchBoundaryDecisionModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    after: str = Field(min_length=1, max_length=200)
    decision: Literal["split", "keep"]
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    changes: list[ScholarlyBoundaryDimension] = Field(default_factory=list, max_length=7)



class BoundaryBatchResponseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decisions: list[BatchBoundaryDecisionModel] = Field(default_factory=list, max_length=12)



class BoundaryAuditDecisionModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    boundary_id: str = Field(min_length=1, max_length=240)
    decision: Literal["keep", "move_earlier", "move_later", "uncertain"] = "uncertain"
    suggested_after_block_id: str | None = Field(default=None, max_length=200)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    signals: list[str] = Field(default_factory=list, max_length=8)
    reason: str = Field(default="", max_length=500)



class BoundaryAuditResponseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decisions: list[BoundaryAuditDecisionModel] = Field(default_factory=list, max_length=12)



class CompactReconciliationDecisionModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    after: str = Field(min_length=1, max_length=200)
    decision: Literal["split", "keep"]
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)



class CompactReconciliationResponseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decisions: list[CompactReconciliationDecisionModel] = Field(default_factory=list, max_length=16)



class DiscourseMetadataModel(BaseModel):
    # Every field is required (null when unsupported). Optional fields let
    # schema-constrained decoders omit them, which small models do routinely.
    model_config = ConfigDict(extra="forbid")
    language: str | None
    region_type: Literal["front_matter", "main_text", "notes", "bibliography", "index", "appendix", "back_matter", "paratext", "unknown"] | None
    region_author: str | None
    primary_text: bool | None
    speaker: str | None
    position_holder: str | None
    target: str | None
    discourse_role: Literal["assertion", "analysis", "quotation", "reported_position", "critique", "qualification", "transition", "question", "definition", "example", "commentary", "paratext", "bibliographic"] | None
    proposition_status: str | None
    semantic_function: list[str] = Field(max_length=12)
    stance: str | None
    claim_scope: str | None



class RecordFieldAssessmentModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # The property is required; an explicit null means confidence is unavailable.
    confidence: float | None = Field(ge=0.0, le=1.0)
    needs_review: bool
    reason: str = Field(max_length=500)
    outcome: Literal["supported_value", "no_supported_value", "uncertain"]

    @field_validator("confidence", mode="before")
    @classmethod
    def _boolean_confidence_reads_as_unreported(cls, value: Any) -> Any:
        return _unreported_confidence(value, None)



class DiscourseMetadataResponseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Required so schema-constrained decoding cannot return assessments alone.
    metadata: DiscourseMetadataModel
    field_evidence: dict[str, FieldEvidenceModel] = Field(default_factory=dict)
    field_assessments: dict[str, RecordFieldAssessmentModel]
    review_reason: str = Field(default="", max_length=1000)



class QuotationMetadataModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    is_direct_quote: bool | None
    quoted_speaker: str | None
    quoted_author: str | None
    quoted_work: str | None
    quoted_position_holder: str | None
    quoted_addressee: str | None
    quoted_referent: str | None
    quotation_chain: list[str] = Field(max_length=16)



class QuotationMetadataResponseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Required so schema-constrained decoding cannot return assessments alone.
    metadata: QuotationMetadataModel
    field_evidence: dict[str, FieldEvidenceModel] = Field(default_factory=dict)
    field_assessments: dict[str, RecordFieldAssessmentModel]
    review_reason: str = Field(default="", max_length=1000)



class IndexMetadataModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    topics: list[str] = Field(max_length=24)
    concepts: list[str] = Field(max_length=24)
    persons: list[str] = Field(max_length=24)
    works_referenced: list[str] = Field(max_length=24)



class TextTouchupResponseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1)
    changes: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)



class IndexMetadataResponseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Required so schema-constrained decoding cannot return assessments alone.
    metadata: IndexMetadataModel
    field_assessments: dict[str, RecordFieldAssessmentModel]
    review_reason: str = Field(default="", max_length=1000)



CORPUS_PROFILES: dict[str, dict[str, Any]] = {
    PROFILE_VERSION: {
        "id": PROFILE_VERSION,
        "name": "Derrida scholarly corpus v12",
        "version": 12,
        "description": "Testy Titmouse: reviewer-owned document structure outranks semantic inference, closed-vocabulary LLM output is normalized with raw provenance retained, and field-level LLM participation remains auditable.",
        "segmentation_contract": {
            "profile": "derrida_scholarly",
            "boundary_dimensions": list(SCHOLARLY_SEGMENTATION_DIMENSIONS),
        },
        "discourse_roles": DISCOURSE_ROLES,
        "region_types": REGION_TYPES,
        "required_metadata_fields": list(HYBRID_REQUIRED_FIELDS),
        "publication_required_metadata_fields": list(HYBRID_REQUIRED_FIELDS),
        "review_metadata_fields": list(REVIEW_METADATA_FIELDS),
        "min_boundary_confidence": 0.72,
        "candidate_llm_threshold": 0.30,
        "deterministic_split_threshold": 0.92,
        "review_risk_threshold": 0.90,
        "max_llm_boundary_calls_per_100_atoms": 18,
        "boundary_batch_size": 6,
        "min_metadata_confidence": 0.65,
        "soft_min_chars": 180,
        "preferred_record_chars": 1750,
        "record_length_tolerance": 200,
        "long_record_chars": 3500,
        "absolute_record_chars": 6000,
        "soft_max_chars": 3500,
        "topology_review_chars": 6000,
    }
}

