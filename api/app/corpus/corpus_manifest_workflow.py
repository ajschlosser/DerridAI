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

"""Build creation, document-manifest patching, workflow-field refresh, and record validation.

Moved verbatim out of PdfCorpusBuildManager as a mixin (see corpus_review_actions.py's
module docstring for why a mixin, not free functions, and corpus_build_lifecycle.py's for
why every mixin's mypy stub block must be wrapped in `if TYPE_CHECKING:`). These nine
methods were deferred across five earlier extraction sessions because they depend on
CORPUS_PROFILES, PROFILE_VERSION, and the response models that used to live directly in
corpus_builder.py; that circular import is now resolved by corpus_models.py.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError

from ..config import APP_VERSION
from ..field_assertions import (
    create_inherited_assertion,
    create_unresolved_assertion,
    current_assertion_by_name,
    migrate_record_assertions,
    project_record_assertions,
)
from ..metadata.metadata_schema import (
    DEFAULT_SCHEMA_ID,
    DOCUMENT_FIELDS,
    MetadataSchema,
    build_group_prompt,
    default_document_fields,
    edit_model,
    response_model_for,
)
from ..metadata.metadata_schema_store import SchemaNotFound
from ..record_revision import declared_record_revision
from .corpus_citations import _citation_strings
from .corpus_llm_helpers import _stage_limits, _validate_execution_budget
from .corpus_metadata import (
    ATTRIBUTION_EVIDENCE_FIELDS,
    MANIFEST_INHERITED_FIELDS,
)
from .corpus_models import (
    CORPUS_PROFILES,
    DOCUMENT_PROMPT_VERSION,
    METADATA_PROMPT_VERSION,
    PROFILE_VERSION,
    SCHEMA_VERSION,
    SEGMENTATION_PROMPT_VERSION,
    DocumentManifestModel,
    RecordMetadataModel,
)
from .corpus_record_quality import iso_now
from .corpus_record_restructure import (
    active_source_unit_map,
    record_source_unit_ids,
    source_unit_root_block_ids,
)
from .corpus_review_actions import _serialize_record_mutation
from .corpus_segmentation import (
    _apply_manifest_metadata,
    _normalize_text,
    _record_sizing_policy,
    _scholarly_page_range,
)


def _validated_work_metadata(schema: MetadataSchema, raw: Any) -> dict[str, Any]:
    """Keep only well-formed values for fields the schema scopes to the whole corpus rather than to each record.

    Anything else is rejected rather than dropped, so a reviewer never believes a value was applied that was not.
    """
    if raw in (None, {}):
        return {}
    if not isinstance(raw, dict):
        raise ValueError("Work-wide metadata must be a field-to-value object.")
    fields = {f.name: f for f in schema.fields}
    repeatable_fields = {
        field.name: field for field in schema.fields
        if field.type == "repeatable" and field.scope == "corpus"
    }
    record_edit = edit_model(schema, BaseModel)
    cleaned: dict[str, Any] = {}
    for name, value in raw.items():
        if name in repeatable_fields:
            try:
                cleaned[name] = getattr(record_edit.model_validate({name: value}), name)
            except ValidationError as exc:
                raise ValueError(f"'{name}' is not valid repeatable work metadata: {exc}") from exc
            continue
        field = fields.get(name)
        if field is None or field.scope == "record":
            raise ValueError(f"'{name}' is not a work-wide field in the selected metadata schema.")
        if value in (None, "", []):
            continue
        if field.type == "list":
            items = value if isinstance(value, list) else [part for part in str(value).split(",")]
            value = [str(item).strip() for item in items if str(item).strip()]
        elif field.type == "number":
            try:
                value = float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"'{name}' must be a number.") from exc
            value = int(value) if value == int(value) else value
        elif field.type == "boolean":
            value = value if isinstance(value, bool) else str(value).strip().lower() in {"true", "yes", "1"}
        else:
            value = str(value).strip()
            if field.type == "choice" and value not in {v.value for v in field.values}:
                raise ValueError(f"'{value}' is not an allowed value for '{name}'.")
        if value not in ("", []):
            cleaned[name] = value
    return cleaned


def _required_document_fields(build: dict[str, Any], requirement: str) -> list[str]:
    """Document fields the build's pinned schema requires for `requirement`, read without revalidating the schema.

    A schema stored before document-field policies existed takes the defaults.
    """
    raw = build.get("schema") if isinstance(build.get("schema"), dict) else {}
    policies = raw.get("document_fields")
    if not isinstance(policies, list):
        policies = [policy.model_dump() for policy in default_document_fields()]
    return [
        str(policy.get("name"))
        for policy in policies
        if isinstance(policy, dict) and requirement in (policy.get("required_for") or [])
    ]


def _validated_document_metadata(raw: Any) -> dict[str, Any]:
    """Validate reviewer-supplied document fields against the manifest contract; empty values are dropped.

    Unknown or ill-typed fields are rejected rather than dropped, so a reviewer never believes a value was applied that was not.
    """
    if raw in (None, {}):
        return {}
    if not isinstance(raw, dict):
        raise ValueError("Document metadata must be a field-to-value object.")
    unknown = sorted(set(raw) - set(DOCUMENT_FIELDS))
    if unknown:
        raise ValueError("Unknown document field(s): " + ", ".join(unknown))
    # Presence is meaningful for explicit null: it clears an ingest/model suggestion.
    # Blank strings keep the legacy "omitted" behavior used by required-field prompts.
    supplied: dict[str, Any] = {}
    for name, value in raw.items():
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                continue
            supplied[name] = stripped
        elif value is None:
            supplied[name] = None
        elif value not in ([], {}):
            supplied[name] = value
    try:
        validated = DocumentManifestModel.model_validate(supplied).model_dump(mode="json")
    except ValidationError as exc:
        raise ValueError("Document metadata is not valid: " + "; ".join(
            f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:5]
        )) from exc
    return {name: validated[name] for name in supplied}


def _record_stale_locators(record: dict[str, Any]) -> list[str]:
    """Every source locator a Record holds: topology IDs, legacy block IDs, evidence spans."""
    locators = [str(value) for value in record_source_unit_ids(record)]
    locators.extend(
        str(value)
        for value in record.get("source_block_ids") or []
        if str(value)
    )
    evidence = (
        record.get("metadata_evidence")
        if isinstance(record.get("metadata_evidence"), dict)
        else {}
    )
    for info in evidence.values():
        if isinstance(info, dict):
            for key in ("block_ids", "external_block_ids"):
                locators.extend(
                    str(value)
                    for value in info.get(key) or []
                    if str(value)
                )
    return list(dict.fromkeys(locators))


def _stale_block_map_validation(
    records: list[dict[str, Any]],
    *,
    source_units: list[dict[str, Any]] | None,
    source_block_count: int,
    build_generation: int | None,
    current_generation: int | None,
    proven: bool | None,
) -> dict[str, Any]:
    """An explicit stale-source-map validation result (R04).

    When a build's source block map cannot be proven — because the asset was
    repaginated after the build was created, or because the generation its
    locators name is unavailable — every locator the build holds is reported
    stale. No fidelity, order, or coverage claim is made against a map whose
    positional IDs mean different text, and publication stays blocked with a
    visible reason instead of silently redirecting locators.
    """
    reason = (
        "The asset's extraction block map changed after this build was created; "
        "positional locators were minted against an earlier pagination and must "
        "not be resolved against the current map. Rebuild the corpus from the "
        "current source map to publish."
    )
    stale_by_record: dict[str, list[str]] = {}
    for record in records:
        record_id = str(record.get("record_id") or "")
        locators = _record_stale_locators(record)
        if locators:
            stale_by_record[record_id] = locators
    stale_units = sorted(
        str(unit.get("source_unit_id") or unit.get("unit_id") or "")
        for unit in source_units or []
        if unit.get("stale_source_map")
        and str(unit.get("source_unit_id") or unit.get("unit_id") or "")
    )
    reference_errors = [
        {
            "record_id": record_id,
            "field": ", ".join(locators[:12]) + (" …" if len(locators) > 12 else ""),
            "reason": reason,
        }
        for record_id, locators in sorted(stale_by_record.items())
    ]
    issues: list[dict[str, str]] = [
        {
            "code": "source_stale_map",
            "record_id": record_id,
            "field": "",
            "reason": (
                f"{len(locators)} source locator(s) were minted against block-map "
                f"generation {build_generation if build_generation is not None else 'unknown'}, "
                f"but the asset is at generation "
                f"{current_generation if current_generation is not None else 'unknown'}; "
                "the pinned map is unproven, so the locators are reported stale "
                "rather than resolved against a different map."
            ),
        }
        for record_id, locators in sorted(stale_by_record.items())
    ]
    if not issues:
        issues.append(
            {
                "code": "source_stale_map",
                "record_id": "",
                "field": "",
                "reason": (
                    "The build's source block map cannot be proven"
                    + (
                        f": {len(stale_units)} source unit(s) lost their map."
                        if stale_units
                        else "."
                    )
                ),
            }
        )
    return {
        "source_block_count": source_block_count,
        "source_unit_count": len(active_source_unit_map(source_units or [])),
        "used_block_count": 0,
        "used_source_unit_count": 0,
        "coverage": 0.0,
        "missing_block_ids": [],
        "missing_source_unit_ids": [],
        "duplicate_block_ids": [],
        "duplicate_source_unit_ids": [],
        "unknown_source_unit_ids": [],
        "source_reference_errors": reference_errors,
        "source_conservation_errors": [],
        "text_fidelity_errors": [],
        "source_order_errors": [],
        "page_mapping_errors": [],
        "printed_page_label_errors": [],
        "metadata_evidence_errors": [],
        "metadata_schema_errors": [],
        "relationship_errors": [],
        "human_ownership_errors": [],
        "record_content_errors": [],
        "citation_errors": [],
        "validation_issues": issues,
        "suspicious_record_sizes": [],
        "source_valid": False,
        "metadata_valid": False,
        "valid": False,
        "stale_source_map": {
            "build_block_map_generation": build_generation,
            "asset_block_map_generation": current_generation,
            "proven": proven,
            "stale_locator_count": sum(
                len(locators) for locators in stale_by_record.values()
            ),
            "stale_source_unit_ids": stale_units,
        },
    }


class ManifestWorkflowMixin:
    """Mixin members declared here exist on PdfCorpusBuildManager, not on this mixin itself.

    See corpus_review_actions.py's identical block for the full explanation, including why
    everything below is wrapped in `if TYPE_CHECKING:`.
    """

    if TYPE_CHECKING:
        repo: Any
        _lock: Any
        _schemas: Any
        _runtime_requests: dict[str, dict[str, Any]]
        _executor: Any

        def _run(self, build_id: str, request: dict[str, Any], resume: bool) -> None: ...
        def _interactive_llm_request(self, build_id: str, request: dict[str, Any] | None) -> dict[str, Any]: ...
        def _chat_json(self, request: dict[str, Any], prompt: str, *, response_model: type[BaseModel], max_tokens: int = ..., schema_name: str = ..., attempts: int = ..., build_id: str = ...) -> dict[str, Any]: ...
        def _schema_for(self, build_id: str) -> MetadataSchema: ...
        def _schema_of_build(self, build: dict[str, Any]) -> MetadataSchema: ...
        def _document_manifest(self, asset: dict[str, Any], blocks: list[dict[str, Any]], request: dict[str, Any], build_id: str, *, allow_cache_read: bool = True) -> dict[str, Any]: ...
        def _catalog_enrich_manifest(self, manifest: dict[str, Any], request: dict[str, Any], build_id: str) -> dict[str, Any]: ...
        def _write_start_page_to_layout(self, asset_id: str, start_page: Any) -> None: ...
        def _rewrite_and_validate(self, build_id: str, records: list[dict[str, Any]], *, persist_records: bool = True) -> dict[str, Any]: ...
        def _close_stage_cache(self, build_id: str) -> None: ...

    def _automatic_units(self, asset: dict[str, Any], request: dict[str, Any], profile_id: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Use sentence units for paragraphs too long for the requested records, when no unit policy was chosen.

        Records are built from whole source units, so a paragraph longer than the build's long-record size would
        become an oversized record however the rest is sized. A source still on its extracted units is divided
        automatically (paragraphs that fit stay whole); an explicitly chosen policy is left as it is. The original
        source is kept, and the derived one names it.
        """
        from ..unit_policy import DIVISIBLE, split_sentences

        topology = request.get("topology_policy") if isinstance(request.get("topology_policy"), dict) else {}
        if str(topology.get("mode") or "semantic") == "source_units":
            # Fixed SourceUnit topology means exactly the units the reviewer selected.
            # Do not silently derive finer automatic units from Record-size heuristics.
            return asset, None

        chosen = str((asset.get("unit_policy") or {}).get("mode") or "default")
        if chosen != "default":
            return asset, None
        limit = _record_sizing_policy(request, CORPUS_PROFILES[profile_id])["long_record_chars"]
        initial = asset.get("initial_metadata") if isinstance(asset.get("initial_metadata"), dict) else {}
        embedded = asset.get("metadata") if isinstance(asset.get("metadata"), dict) else {}
        segmentation_language = str(
            initial.get("language") or embedded.get("language") or ""
        ).strip() or None
        needs_division = any(
            len(str(block.get("text") or "")) > limit
            and not block.get("excluded_reason")
            and str(block.get("type") or "paragraph") in DIVISIBLE
            and str(block.get("locator_kind") or "") != "time"
            and len(
                split_sentences(
                    str(block.get("text") or ""),
                    segmentation_language,
                )
            ) > 1
            for block in self.repo.load_blocks(str(asset["asset_id"]))
        )
        if not needs_division:
            return asset, None
        unit_policy = {"mode": "auto", "max_chars": limit}
        if segmentation_language:
            unit_policy["language"] = segmentation_language
        derived = self.repo.derive_asset_with_units(
            str(asset["asset_id"]), unit_policy
        )
        return derived, {
            "mode": "auto",
            "max_chars": limit,
            "language": segmentation_language,
            "source_asset_id": asset["asset_id"],
            "source_block_count": asset["block_count"],
            "block_count": derived["block_count"],
        }

    def create(self, request: dict[str, Any]) -> dict[str, Any]:
        asset = self.repo.get_asset(str(request["asset_id"]))
        profile_id = str(request.get("profile_id") or PROFILE_VERSION)
        if profile_id not in CORPUS_PROFILES:
            raise ValueError(f"Unknown corpus profile: {profile_id}")
        asset, automatic_units = self._automatic_units(asset, request, profile_id)
        if automatic_units:
            request = {**request, "asset_id": asset["asset_id"]}
        _validate_execution_budget(request)
        try:
            schema = self._schemas.get(str(request.get("schema_id") or DEFAULT_SCHEMA_ID))
        except SchemaNotFound as exc:
            raise ValueError(f"Unknown metadata schema: {request.get('schema_id')}") from exc
        guidance = request.get("run_guidance") or {}
        if not isinstance(guidance, dict):
            raise ValueError("Run guidance must be a field-to-guidance object")
        unknown_guidance_fields = sorted(set(guidance) - set(schema.field_names()))
        if unknown_guidance_fields:
            raise ValueError("Run guidance references fields outside the selected schema: " + ", ".join(unknown_guidance_fields))
        request = {
            **request,
            "work_metadata": _validated_work_metadata(schema, request.get("work_metadata")),
            "document_metadata": _validated_document_metadata(request.get("document_metadata")),
        }
        public_request = {k: v for k, v in request.items() if k not in {"api_key", "_review_provider"}}
        build = self.repo.create_build({
            "schema": schema.model_dump(mode="json"), "schema_id": schema.id, "schema_hash": schema.content_hash(), "schema_name": schema.name,
            "asset_id": asset["asset_id"],
            "source_sha256": asset["sha256"],
            "source_filename": asset["filename"],
            "source_page_count": asset["page_count"],
            "source_block_count": asset["block_count"],
            "schema_version": SCHEMA_VERSION,
            "metadata_schema_version": schema.schema_version,
            "profile_id": profile_id,
            "profile_version": CORPUS_PROFILES[profile_id]["version"],
            "app_version": APP_VERSION,
            "document_prompt_version": DOCUMENT_PROMPT_VERSION,
            "segmentation_prompt_version": SEGMENTATION_PROMPT_VERSION,
            "metadata_prompt_version": METADATA_PROMPT_VERSION,
            "provider": request.get("provider") or "ollama",
            "model": request.get("model"),
            "request": public_request,
            "manifest": {},
            "automatic_units": automatic_units,
        })
        with self._lock:
            self._runtime_requests[build["build_id"]] = dict(request)
        self._executor.submit(self._run, build["build_id"], request, False)
        return build


    def preview_schema_group(self, schema: MetadataSchema, group: str, text: str, request: dict[str, Any], run: bool) -> dict[str, Any]:
        """Show, and optionally run, the prompt one group of a schema produces for a passage.

        This is for trying a schema without a build. It has none of a build's context (no document manifest, editorial
        memory or neighbouring records), so a real build's prompt is this one plus that context.
        """
        if group not in {g.key for g in schema.groups}:
            raise ValueError(f"The schema has no group '{group}'.")
        # Keep the preview's context envelope identical to the enrichment
        # prompt. A preview has no build-local values, but it must not use a
        # second, simplified prompt contract.
        context = f"""Document manifest: {json.dumps({}, ensure_ascii=False)}
Build-local editorial conventions confirmed on at least two other records (advisory context only; do not copy unless supported here): {json.dumps({}, ensure_ascii=False)}
Relevant human-confirmed examples retrieved from this build (few-shot guidance only; source evidence in THIS record remains authoritative): {json.dumps({}, ensure_ascii=False)}
How earlier enrichment in this build went (advisory only; evidence in THIS record remains authoritative). Includes reviewer accepted/rejected counts when present, plus values the previous pass inferred on two or more other records (working conventions, not confirmed). Do not copy these; use them only when THIS record's evidence supports the same reading: {json.dumps({}, ensure_ascii=False)}
Human-owned fields on this record (authoritative; DO NOT propose replacements): {json.dumps({}, ensure_ascii=False)}
Neighbor context (context only; never cite it as evidence): {json.dumps({"previous_record_tail": "", "next_record_head": ""}, ensure_ascii=False)}
Current source block IDs: ["preview-1"]
CURRENT REVIEWED RECORD TEXT:
{text}
"""
        profile = CORPUS_PROFILES[PROFILE_VERSION]
        prompt = build_group_prompt(schema, group, base_context=context, allowed_region_types=list(profile.get("region_types") or []), allowed_discourse_roles=list(profile.get("discourse_roles") or []))
        model_cls = response_model_for(schema, group, region_types=list(profile.get("region_types") or []) or None, roles=list(profile.get("discourse_roles") or []) or None)
        out: dict[str, Any] = {"prompt": prompt, "answer_schema": model_cls.model_json_schema(), "ran": False}
        if not run:
            return out
        started = time.monotonic()
        active = self._interactive_llm_request("", request or None)
        result = self._chat_json(active, prompt, response_model=model_cls, max_tokens=int(_stage_limits(active).get("indexing_num_predict", 1200)), schema_name=f"derridai_record_{group}", build_id="")
        return {**out, "ran": True, "answer": result, "seconds": round(time.monotonic() - started, 1)}


    def _edit_model(self, build_id: str) -> type[BaseModel]:
        return edit_model(self._schema_for(build_id), RecordMetadataModel)


    def _profile_of_build(self, build: dict[str, Any]) -> dict[str, Any]:
        """The build's profile, with the fields a person must review taken from its schema."""
        base = CORPUS_PROFILES.get(str(build.get("profile_id") or PROFILE_VERSION), CORPUS_PROFILES[PROFILE_VERSION])
        schema = self._schema_of_build(build)
        profile = {**base, "review_metadata_fields": schema.review_fields(), "attribution_evidence_fields": sorted(schema.attribution_fields()), "schema_field_names": schema.field_names()}
        # Block-map generation context for stale-map detection (R04): validation
        # compares the generation the build's locators were minted against with the
        # asset's current generation, and refuses to resolve them against a map that
        # means different text. The keys are advisory; a repository that cannot
        # answer simply omits them and validation behaves as before.
        try:
            state = self.repo.build_block_map_state(build)
        except (KeyError, OSError, ValueError, TypeError):
            state = {}
        if state:
            profile["_block_map_generation"] = state["current_generation"]
            profile["_build_block_map_proven"] = bool(state["proven"])
            if state["pinned_generation"] is not None:
                profile["_build_block_map_generation"] = state["pinned_generation"]
        return profile


    def _profile_for(self, build_id: str) -> dict[str, Any]:
        return self._profile_of_build(self.repo.get_build(build_id))


    @classmethod
    def _refresh_workflow_fields(cls, build: dict[str, Any]) -> dict[str, Any]:
        """Persist one coherent, machine-readable corpus workflow/readiness model.

        UI stages are derived from independent facts rather than one overloaded
        status string. This keeps refreshes, retries, review completion and
        publication snapshots consistent.
        """
        record_count = int(build.get("record_count") or 0)
        accepted = int(build.get("accepted_count") or 0)
        rejected = int(build.get("rejected_count") or 0)
        reviewed = min(record_count, accepted + rejected)
        pending = max(0, record_count - reviewed)
        metadata_total = int(build.get("metadata_total") or record_count or 0)
        metadata_completed = int(build.get("metadata_completed") or 0)
        issue_summary_present = isinstance(build.get("metadata_issue_summary"), dict)
        issue_summary = build.get("metadata_issue_summary") if issue_summary_present else {}
        unresolved_fields = int(issue_summary.get("fields_unresolved") or 0)
        # Once the issue summary exists it is the authoritative publication-facing
        # metadata state. A stale worker counter must never manufacture blockers.
        metadata_remaining = int(issue_summary.get("records_incomplete") or 0) if issue_summary_present else max(0, metadata_total - metadata_completed)
        validation = build.get("validation") if isinstance(build.get("validation"), dict) else {}
        publication = build.get("publication") if isinstance(build.get("publication"), dict) else None
        running = str(build.get("status") or "") in {"queued", "running"}
        stage = str(build.get("stage") or "")
        profile = CORPUS_PROFILES.get(str(build.get("profile_id") or PROFILE_VERSION), CORPUS_PROFILES.get(PROFILE_VERSION, {}))
        required_fields = list(profile.get("publication_required_metadata_fields") or profile.get("required_metadata_fields") or [])
        required_document_fields = _required_document_fields(build, "publication")
        manifest = build.get("manifest") if isinstance(build.get("manifest"), dict) else {}
        missing_document_fields = [field for field in required_document_fields if manifest.get(field) in (None, "", [])]

        blockers: list[dict[str, Any]] = []
        no_publishable_records = bool(record_count and rejected == record_count and accepted == 0 and pending == 0)
        if no_publishable_records:
            blockers.append({"code": "no_publishable_records", "count": rejected})
        if pending:
            blockers.append({"code": "review_pending", "count": pending})
        # Rejected records are intentionally excluded from the publishable corpus.
        # They remain recoverable in review, but do not block publication of
        # accepted records. An all-rejected build is handled as a terminal
        # "no publishable records" outcome above.
        if int(build.get("needs_review_count") or 0):
            blockers.append({"code": "record_attention", "count": int(build.get("needs_review_count") or 0)})
        if int(build.get("boundary_review_count") or 0):
            blockers.append({"code": "boundary_attention", "count": int(build.get("boundary_review_count") or 0)})
        if (metadata_remaining or unresolved_fields) and not no_publishable_records:
            blockers.append({"code": "required_metadata", "count": max(metadata_remaining, int(issue_summary.get("records_incomplete") or 0)), "fields": required_fields})
        if missing_document_fields:
            blockers.append({"code": "required_document_metadata", "count": len(missing_document_fields), "fields": missing_document_fields})
        if validation and not bool(validation.get("source_valid", validation.get("valid", True))):
            source_validation_count = sum(
                len(validation.get(key) or [])
                for key in (
                    "missing_block_ids",
                    "missing_source_unit_ids",
                    "duplicate_block_ids",
                    "unknown_source_unit_ids",
                    "source_reference_errors",
                    "source_conservation_errors",
                    "text_fidelity_errors",
                    "source_order_errors",
                    "page_mapping_errors",
                )
            )
            blockers.append({"code": "source_validation", "count": source_validation_count})
        if validation and not bool(validation.get("metadata_valid", validation.get("valid", True))):
            validation_issues = validation.get("validation_issues")
            if isinstance(validation_issues, list):
                validation_count = len(validation_issues)
            else:
                validation_count = sum(
                    len(validation.get(key) or [])
                    for key in (
                        "metadata_evidence_errors",
                        "metadata_schema_errors",
                        "citation_errors",
                        "relationship_errors",
                        "human_ownership_errors",
                        "record_content_errors",
                        "printed_page_label_errors",
                    )
                )
            blockers.append({"code": "metadata_validation", "count": validation_count})
        # Raw PDF extraction findings remain in build.source_quality for audit,
        # but a reviewer may resolve a record-level extraction problem by
        # correcting the reviewed text while preserving source_extracted_text.
        # Publication is therefore gated by unresolved record source issues, not
        # forever by the immutable raw-page diagnostic.
        if int(build.get("source_problem_count") or 0):
            blockers.append({"code": "source_quality", "count": int(build.get("source_problem_count") or 0)})

        can_publish = bool(accepted > 0 and pending == 0 and not blockers and bool(validation.get("valid", True)) and accepted + rejected == record_count)
        if publication:
            next_action = "download_publication"
        elif no_publishable_records:
            next_action = "no_publishable_records"
        elif running:
            next_action = "wait"
        elif pending or int(build.get("needs_review_count") or 0) or int(build.get("boundary_review_count") or 0) or metadata_remaining or unresolved_fields:
            next_action = "review_records"
        elif missing_document_fields:
            next_action = "resolve_document_metadata"
        elif blockers:
            next_action = "resolve_validation"
        elif can_publish:
            next_action = "publish"
        else:
            next_action = "inspect"

        extraction_state = "complete" if int(build.get("source_block_count") or 0) else ("active" if running and stage in {"structure", "document_review"} else "waiting")
        construction_state = "complete" if record_count else ("active" if running and stage in {"segmenting", "reconciling"} else "waiting")
        enrichment_running = running and stage in {
            "document_intelligence", "enriching", "metadata_retry", "metadata_enrichment_rerun",
        }
        if enrichment_running:
            enrichment_state = "active"
        elif metadata_total and metadata_remaining == 0:
            enrichment_state = "complete"
        elif record_count:
            enrichment_state = "attention"
        else:
            enrichment_state = "waiting"
        review_state = "complete" if record_count and pending == 0 else ("attention" if record_count else "waiting")
        validation_state = "complete" if validation.get("valid") else ("blocked" if validation else "waiting")
        publication_state = "complete" if publication else ("active" if can_publish else "blocked" if record_count else "waiting")
        build["pipeline_state"] = {
            "current": next_action,
            "stages": {
                "extraction": {"state": extraction_state},
                "construction": {"state": construction_state},
                "enrichment": {"state": enrichment_state, "remaining_records": metadata_remaining, "unresolved_fields": unresolved_fields},
                "review": {"state": review_state, "reviewed": reviewed, "pending": pending, "accepted": accepted, "rejected": rejected},
                "validation": {"state": validation_state},
                "publication": {"state": publication_state},
            },
        }
        build["publication_readiness"] = {
            "can_publish": can_publish,
            "next_action": next_action,
            "blockers": blockers,
            "required_metadata_fields": required_fields,
            "required_document_fields": required_document_fields,
            "missing_document_fields": missing_document_fields,
            "records_total": record_count,
            "records_reviewed": reviewed,
            "records_accepted": accepted,
            "records_rejected": rejected,
            "records_pending": pending,
            "metadata_records_remaining": metadata_remaining,
            "metadata_fields_unresolved": unresolved_fields,
            "source_valid": bool(validation.get("source_valid", validation.get("valid", False))) if validation else False,
            "metadata_valid": bool(validation.get("metadata_valid", validation.get("valid", False))) if validation else False,
            "published": bool(publication),
            "no_publishable_records": no_publishable_records,
        }
        return build


    @staticmethod
    def validate_records(
        blocks: list[dict[str, Any]],
        records: list[dict[str, Any]],
        profile: dict[str, Any],
        *,
        source_units: list[dict[str, Any]] | None = None,
        check_corpus_conservation: bool = True,
    ) -> dict[str, Any]:
        """Validate Records against immutable extraction roots and current SourceUnit topology.

        Legacy extraction blocks remain the evidence/citation coordinate. Once a
        structural edit creates SourceUnits, however, ownership and fidelity must
        be validated against those units rather than flattening them back into
        source_block_ids. That distinction allows two legitimate fragments of one
        extraction block without reporting a false duplicate or fidelity error.
        """
        if source_units is None:
            candidate_units = profile.get("_validation_source_units")
            source_units = (
                candidate_units
                if isinstance(candidate_units, list)
                else None
            )
        if "_check_corpus_conservation" in profile:
            check_corpus_conservation = bool(
                profile.get("_check_corpus_conservation")
            )

        block_map = {
            str(block["block_id"]): block
            for block in blocks
            if block.get("block_id")
        }
        source_ids = list(block_map)
        source_id_set = set(source_ids)
        source_index = {block_id: index for index, block_id in enumerate(source_ids)}
        all_units_by_id = {
            str(unit.get("source_unit_id") or unit.get("unit_id")): unit
            for unit in source_units or []
            if str(unit.get("source_unit_id") or unit.get("unit_id") or "")
        }
        units_by_id = active_source_unit_map(source_units or [])
        use_source_units = source_units is not None and bool(
            all_units_by_id
            or any(record.get("source_unit_ids") for record in records)
        )
        topology_map = units_by_id if use_source_units else block_map

        def topology_ids(record: dict[str, Any]) -> list[str]:
            if use_source_units:
                return record_source_unit_ids(record)
            return [
                str(value)
                for value in record.get("source_block_ids") or []
                if str(value)
            ]

        # R04: a build's locators were minted against one specific asset block map.
        # Positional block IDs mean different text under different paginations, so
        # when the map cannot be proven — or the asset has moved to a new generation
        # — validation reports the locators stale instead of resolving them against
        # the current map, which would silently redirect them to different paragraphs.
        current_generation = profile.get("_block_map_generation")
        pinned_generation = profile.get("_build_block_map_generation")
        proven = profile.get("_build_block_map_proven")
        map_unproven = proven is False or (
            isinstance(pinned_generation, int)
            and not isinstance(pinned_generation, bool)
            and isinstance(current_generation, int)
            and not isinstance(current_generation, bool)
            and pinned_generation != current_generation
        )
        if map_unproven:
            return _stale_block_map_validation(
                records,
                source_units=source_units,
                source_block_count=len(source_ids),
                build_generation=(
                    pinned_generation
                    if isinstance(pinned_generation, int) and not isinstance(pinned_generation, bool)
                    else None
                ),
                current_generation=(
                    current_generation
                    if isinstance(current_generation, int) and not isinstance(current_generation, bool)
                    else None
                ),
                proven=bool(proven) if proven is not None else None,
            )

        roots_cache: dict[str, list[str]] = {}

        def roots_for(unit_id: str) -> list[str]:
            if unit_id in roots_cache:
                return roots_cache[unit_id]
            if use_source_units:
                roots = source_unit_root_block_ids(
                    unit_id,
                    all_units_by_id,
                    source_id_set,
                )
            else:
                roots = [unit_id] if unit_id in source_id_set else []
            roots_cache[unit_id] = roots
            return roots

        used_ids = [
            unit_id
            for record in records
            for unit_id in topology_ids(record)
        ]
        owners_by_unit: dict[str, list[str]] = {}
        for record in records:
            record_id = str(record.get("record_id") or "")
            for unit_id in topology_ids(record):
                owners_by_unit.setdefault(unit_id, []).append(record_id)

        usage_counts = Counter(used_ids)
        duplicates = sorted(
            unit_id
            for unit_id, count in usage_counts.items()
            if count > 1
        )
        unknown_source_unit_ids = sorted(
            unit_id
            for unit_id in set(used_ids)
            if unit_id not in topology_map
        )
        covered_root_ids = {
            root
            for unit_id in used_ids
            for root in roots_for(unit_id)
        }
        missing = [
            block_id
            for block_id in source_ids
            if block_id not in covered_root_ids
        ]
        relevant_active_unit_ids = {
            unit_id
            for unit_id in units_by_id
            if roots_for(unit_id)
        }
        missing_source_unit_ids = sorted(
            unit_id
            for unit_id in relevant_active_unit_ids
            if unit_id not in usage_counts
        )

        fidelity_errors: list[str] = []
        order_errors: list[str] = []
        page_errors: list[str] = []
        printed_page_errors: list[str] = []
        reference_errors: list[dict[str, str]] = []
        evidence_errors: list[dict[str, str]] = []
        citation_errors: list[str] = []
        metadata_schema_errors: list[dict[str, str]] = []
        relationship_errors: list[dict[str, str]] = []
        human_ownership_errors: list[dict[str, str]] = []
        record_content_errors: list[dict[str, str]] = []
        suspicious: list[dict[str, Any]] = []
        projected_source_parts: list[str] = []
        previous_last = -1
        min_conf = float(profile.get("min_metadata_confidence") or 0.65)

        for record in records:
            record_id = str(record.get("record_id") or "")
            ids = topology_ids(record)
            unknown_for_record = [
                unit_id
                for unit_id in ids
                if unit_id not in topology_map
            ]
            for unit_id in unknown_for_record:
                reference_errors.append(
                    {
                        "record_id": record_id,
                        "field": unit_id,
                        "reason": "Record references a missing or inactive source unit",
                    }
                )

            expected = "\n\n".join(
                str(topology_map[unit_id].get("text") or "").strip()
                for unit_id in ids
                if unit_id in topology_map
                and str(topology_map[unit_id].get("text") or "").strip()
            )
            projected_source_parts.append(expected)
            # Reviewed/cleaned text is allowed to differ from immutable extraction.
            # Source fidelity validates the derived extraction projection, not the
            # editorial layer that intentionally repairs layout/OCR noise.
            fidelity_text = (
                record.get("source_extracted_text")
                if record.get("source_extracted_text") is not None
                else record.get("text")
            )
            if _normalize_text(expected) != _normalize_text(fidelity_text or ""):
                fidelity_errors.append(record_id)

            if use_source_units:
                root_indexes = [
                    source_index[root]
                    for unit_id in ids
                    for root in roots_for(unit_id)
                    if root in source_index
                ]
                collapsed_indexes = [
                    value
                    for index, value in enumerate(root_indexes)
                    if index == 0 or value != root_indexes[index - 1]
                ]
                if collapsed_indexes:
                    if collapsed_indexes != sorted(collapsed_indexes):
                        order_errors.append(record_id)
                    if any(
                        right != left + 1
                        for left, right in zip(
                            collapsed_indexes,
                            collapsed_indexes[1:],
                        )
                    ):
                        order_errors.append(record_id)
                    # Equality is valid here: two adjacent SourceUnits may be
                    # fragments of the same immutable extraction block.
                    if collapsed_indexes[0] < previous_last:
                        order_errors.append(record_id)
                    previous_last = max(previous_last, collapsed_indexes[-1])
            else:
                indexes = [
                    source_index[value]
                    for value in ids
                    if value in source_index
                ]
                if indexes:
                    if indexes != sorted(indexes) or any(
                        right != left + 1
                        for left, right in zip(indexes, indexes[1:])
                    ):
                        order_errors.append(record_id)
                    if indexes[0] <= previous_last:
                        order_errors.append(record_id)
                    previous_last = max(previous_last, indexes[-1])

            group = [
                topology_map[value]
                for value in ids
                if value in topology_map
            ]
            # Each source coordinate is validated according to its medium.
            timed = bool(group) and all(
                item.get("locator_kind") == "time"
                for item in group
            )
            if timed:
                for item in group:
                    start, end = item.get("start"), item.get("end")
                    if (
                        not isinstance(start, (int, float))
                        or not isinstance(end, (int, float))
                        or start < 0
                        or end < start
                    ):
                        page_errors.append(record_id)
            else:
                try:
                    expected_pdf_pages = sorted(
                        {int(item["page"]) for item in group}
                    )
                except (KeyError, TypeError, ValueError):
                    page_errors.append(record_id)
                    expected_pdf_pages = None
                actual_pdf_pages = sorted(
                    int(value)
                    for value in record.get("pdf_pages") or []
                    if isinstance(value, int)
                )
                if (
                    expected_pdf_pages is not None
                    and expected_pdf_pages != actual_pdf_pages
                ):
                    page_errors.append(record_id)
                expected_start, expected_end = _scholarly_page_range(group)
                if (
                    record.get("page_start") != expected_start
                    or record.get("page_end") != expected_end
                ):
                    page_errors.append(record_id)

            source_labels = [
                str(item.get("printed_page_label") or "").strip()
                for item in group
            ]
            disposition = str(
                record.get("review_disposition")
                or (
                    "accepted"
                    if record.get("accepted")
                    else "rejected"
                    if record.get("rejected")
                    else "pending"
                )
            )
            if disposition == "rejected":
                # Rejected records remain part of topology/source validation so
                # the source stays auditable, but their publication metadata does
                # not need to be complete.
                continue
            if ids and not timed and not any(source_labels):
                printed_page_errors.append(record_id)

            try:
                RecordMetadataModel.model_validate(
                    {
                        key: record.get(key)
                        for key in RecordMetadataModel.model_fields
                        if key in record
                    }
                )
            except ValidationError as exc:
                metadata_schema_errors.append(
                    {
                        "record_id": record_id,
                        "reason": str(exc)[:1200],
                    }
                )

            if not str(record.get("text") or "").strip():
                record_content_errors.append(
                    {
                        "record_id": record_id,
                        "reason": "record text is empty",
                    }
                )
            if (
                str(record.get("discourse_role") or "") == "reported_position"
                and "position_holder"
                in (
                    profile.get("schema_field_names")
                    or ["position_holder"]
                )
                and not record.get("position_holder")
            ):
                relationship_errors.append(
                    {
                        "record_id": record_id,
                        "reason": "reported_position requires a position_holder",
                    }
                )

            touched = {
                str(value)
                for value in (record.get("human_touched_fields") or [])
            }
            migrate_record_assertions(record)
            for field in touched:
                if field.startswith("__"):
                    continue
                assertion = current_assertion_by_name(record, field)
                if (
                    assertion is not None
                    and assertion.derivation_method == "model"
                    and assertion.authority_status == "unreviewed"
                ):
                    human_ownership_errors.append(
                        {
                            "record_id": record_id,
                            "field": field,
                            "reason": (
                                f"{field} is human-touched but its current model "
                                "assertion remains unreviewed"
                            ),
                        }
                    )

            evidence = (
                record.get("metadata_evidence")
                if isinstance(record.get("metadata_evidence"), dict)
                else {}
            )
            # Evidence remains bound to immutable extraction blocks. SourceUnits
            # are topology/provenance coordinates and do not invalidate existing
            # block-level evidence when a block is split.
            valid_evidence_ids = {
                str(value)
                for value in record.get("source_block_ids") or []
                if str(value)
            }
            for field in (
                profile.get("attribution_evidence_fields")
                or ATTRIBUTION_EVIDENCE_FIELDS
            ):
                value = record.get(field)
                if value in (None, "", []):
                    continue
                info = (
                    evidence.get(field)
                    if isinstance(evidence.get(field), dict)
                    else None
                )
                if not info:
                    evidence_errors.append(
                        {
                            "record_id": record_id,
                            "field": field,
                            "reason": "missing evidence",
                        }
                    )
                    continue
                bound = [
                    str(value)
                    for value in info.get("block_ids") or []
                    if str(value) in valid_evidence_ids
                ]
                # Explicit external spans from the same source and human
                # own-knowledge attestations remain valid alternatives.
                bound += [
                    str(value)
                    for value in info.get("external_block_ids") or []
                    if str(value) in source_index
                ]
                attested = (
                    info.get("source_kind") == "reviewer_knowledge"
                    and info.get("reviewed_by") == "human"
                )
                try:
                    confidence = float(info.get("confidence") or 0)
                except (TypeError, ValueError):
                    confidence = 0.0
                if attested:
                    continue
                if not bound:
                    evidence_errors.append(
                        {
                            "record_id": record_id,
                            "field": field,
                            "reason": "no valid source block",
                        }
                    )
                elif confidence < min_conf:
                    evidence_errors.append(
                        {
                            "record_id": record_id,
                            "field": field,
                            "reason": (
                                f"confidence {confidence:.2f} below "
                                f"{min_conf:.2f}"
                            ),
                        }
                    )

            if record.get("work") and record.get("document_author"):
                if (
                    not str(record.get("inline_citation") or "").strip()
                    or not str(record.get("full_citation") or "").strip()
                ):
                    citation_errors.append(record_id)

            length = len(record.get("text") or "")
            if (
                length < int(profile.get("soft_min_chars") or 0)
                or length > int(profile.get("soft_max_chars") or 10**9)
            ):
                suspicious.append(
                    {
                        "record_id": record_id,
                        "text_length": length,
                        "reason": (
                            "Length is an audit warning only; it did not create "
                            "or change a semantic boundary."
                        ),
                    }
                )

        conservation_errors: list[str] = []
        if check_corpus_conservation:
            original_text = "\n\n".join(
                str(block_map[block_id].get("text") or "").strip()
                for block_id in source_ids
                if str(block_map[block_id].get("text") or "").strip()
            )
            projected_text = "\n\n".join(
                value
                for value in projected_source_parts
                if value
            )

            def conservation_key(value: str) -> str:
                return "".join(_normalize_text(value).split())

            if conservation_key(original_text) != conservation_key(projected_text):
                conservation_errors.append("corpus")

        source_valid = not any(
            (
                missing,
                missing_source_unit_ids,
                duplicates,
                unknown_source_unit_ids,
                reference_errors,
                fidelity_errors,
                order_errors,
                page_errors,
                conservation_errors,
            )
        )
        metadata_valid = not any(
            (
                evidence_errors,
                citation_errors,
                printed_page_errors,
                metadata_schema_errors,
                relationship_errors,
                human_ownership_errors,
                record_content_errors,
            )
        )

        validation_issues: list[dict[str, str]] = []
        seen_issues: set[tuple[str, str, str, str]] = set()

        def add_issue(
            code: str,
            item: Any,
            *,
            default_reason: str = "",
        ) -> None:
            if isinstance(item, dict):
                record_value = str(item.get("record_id") or "")
                field_value = str(item.get("field") or "")
                reason_value = str(
                    item.get("reason")
                    or default_reason
                    or code.replace("_", " ")
                )
            else:
                record_value = str(item or "")
                field_value = ""
                reason_value = default_reason or code.replace("_", " ")
            key = (
                code,
                record_value,
                field_value,
                reason_value,
            )
            if key in seen_issues:
                return
            seen_issues.add(key)
            validation_issues.append(
                {
                    "code": code,
                    "record_id": record_value,
                    "field": field_value,
                    "reason": reason_value,
                }
            )

        for block_id in missing:
            add_issue(
                "source_coverage",
                {
                    "field": str(block_id),
                    "reason": (
                        "immutable source block is not represented by the "
                        "current SourceUnit topology"
                    ),
                },
            )
        for unit_id in missing_source_unit_ids:
            add_issue(
                "source_coverage",
                {
                    "field": unit_id,
                    "reason": "active source unit is not covered by any Record",
                },
            )
        for unit_id in duplicates:
            owners = owners_by_unit.get(unit_id) or [""]
            for record_id in owners:
                add_issue(
                    "source_duplicate",
                    {
                        "record_id": record_id,
                        "field": unit_id,
                        "reason": (
                            "active source unit is assigned to more than one Record"
                        ),
                    },
                )
        for item in reference_errors:
            add_issue("source_reference", item)
        for record_id in sorted(set(fidelity_errors)):
            add_issue(
                "source_fidelity",
                record_id,
                default_reason=(
                    "record extraction no longer matches its declared "
                    "SourceUnits"
                ),
            )
        for record_id in sorted(set(order_errors)):
            add_issue(
                "source_order",
                record_id,
                default_reason=(
                    "record SourceUnits are discontinuous or out of document "
                    "order"
                ),
            )
        for record_id in sorted(set(page_errors)):
            add_issue(
                "source_page_mapping",
                record_id,
                default_reason=(
                    "record page or time mapping does not match its declared "
                    "SourceUnits"
                ),
            )
        for _ in conservation_errors:
            add_issue(
                "source_conservation",
                {
                    "reason": (
                        "the ordered SourceUnit extraction no longer reproduces "
                        "the declared source scope"
                    )
                },
            )

        for item in evidence_errors:
            add_issue("metadata_evidence", item)
        for item in metadata_schema_errors:
            add_issue("metadata_schema", item)
        for item in relationship_errors:
            add_issue("metadata_relationship", item)
        for item in human_ownership_errors:
            add_issue("metadata_human_ownership", item)
        for item in record_content_errors:
            add_issue("record_content", item)
        for record_value in sorted(set(citation_errors)):
            add_issue(
                "citation",
                record_value,
                default_reason="citation is missing or incomplete",
            )
        for record_value in sorted(set(printed_page_errors)):
            add_issue(
                "printed_page_label",
                record_value,
                default_reason="printed page label is missing",
            )

        return {
            "source_block_count": len(source_ids),
            "source_unit_count": (
                len(relevant_active_unit_ids)
                if use_source_units
                else len(source_ids)
            ),
            "used_block_count": len(covered_root_ids),
            "used_source_unit_count": len(set(used_ids)),
            "coverage": (
                len(covered_root_ids & source_id_set) / len(source_ids)
                if source_ids
                else 1.0
            ),
            "missing_block_ids": missing,
            "missing_source_unit_ids": missing_source_unit_ids,
            "duplicate_block_ids": duplicates,
            "duplicate_source_unit_ids": duplicates if use_source_units else [],
            "unknown_source_unit_ids": unknown_source_unit_ids,
            "source_reference_errors": reference_errors,
            "source_conservation_errors": conservation_errors,
            "text_fidelity_errors": fidelity_errors,
            "source_order_errors": sorted(set(order_errors)),
            "page_mapping_errors": sorted(set(page_errors)),
            "printed_page_label_errors": sorted(set(printed_page_errors)),
            "metadata_evidence_errors": evidence_errors,
            "metadata_schema_errors": metadata_schema_errors,
            "relationship_errors": relationship_errors,
            "human_ownership_errors": human_ownership_errors,
            "record_content_errors": record_content_errors,
            "citation_errors": sorted(set(citation_errors)),
            "validation_issues": validation_issues,
            "suspicious_record_sizes": suspicious,
            "source_valid": source_valid,
            "metadata_valid": metadata_valid,
            "valid": source_valid and metadata_valid,
        }


    def regenerate_manifest(self, build_id: str, request: dict[str, Any]) -> dict[str, Any]:
        """Ask the model for the document analysis again and fill only what is still empty.

        A build whose first analysis failed (a model that was still loading, a restart) falls back to the PDF's own
        properties. This tries again with the current provider without touching anything a person has entered or
        that an earlier analysis already found; values that are missing are added through the ordinary manifest save,
        so records inherit them and the affected ones are reopened as for any manifest edit.
        """
        build = self.repo.get_build(build_id)
        if build.get("status") in {"queued", "running"}:
            raise ValueError("Wait for the active corpus operation to finish before analysing the document again.")
        if build.get("status") == "published":
            raise ValueError("Published builds are immutable.")
        asset = self.repo.get_asset(str(build.get("asset_id") or ""))
        blocks = self.repo.load_blocks(str(build.get("asset_id") or ""))
        active_request = self._interactive_llm_request(build_id, request or None)
        # A successful fresh proposal still publishes for ordinary repeated
        # builds, so this pass can acquire the build's stage-cache client even
        # though it bypasses the layer read. It is the build's last use: the
        # terminal boundary closes the client on every exit — the nothing-to-
        # fill early return included — so the published counts reach build.json
        # and the registry holds only in-flight builds (external review F4).
        try:
            # An explicit re-evaluation: bypass the cross-build layer read so
            # the reviewer gets a freshly executed judgement (§4.5).
            fresh = self._document_manifest(asset, blocks, active_request, build_id, allow_cache_read=False)
            if bool(active_request.get("auto_enrich_work_metadata", True)):
                fresh = self._catalog_enrich_manifest(fresh, active_request, build_id)
            current = dict(build.get("manifest") or {})
            empty: tuple[object, ...] = (None, "", [])
            filled = {
                key: fresh[key] for key in DocumentManifestModel.model_fields
                if current.get(key) in empty and fresh.get(key) not in empty
            }
            if not filled:
                return {"build": build, "filled": []}
            return {"build": self.patch_manifest(build_id, filled), "filled": sorted(filled)}
        finally:
            self._close_stage_cache(build_id)


    @_serialize_record_mutation
    def patch_manifest(self, build_id: str, changes: dict[str, Any], expected_revision: int | None = None) -> dict[str, Any]:
        # Serialized with enrichment's own record writes: this rewrites every record's inherited fields, and a
        # pass merging results at the same moment must not have its results overwritten by a stale copy.
        # The manager lock also serializes this method's build.json rewrite against every other writer.
        build = self.repo.get_build(build_id)
        if build.get("status") in {"queued", "running"}:
            stage = str(build.get("stage") or "")
            if stage not in {"enriching", "metadata_retry", "metadata_enrichment_rerun"}:
                raise ValueError("Document metadata becomes editable after segmentation is complete.")
            if {"main_text_start_page", "main_text_end_page"} & set(changes):
                raise ValueError("Main-text page boundaries are structural and cannot change while background enrichment is running.")
        if {"main_text_start_page", "main_text_end_page"} & set(changes):
            asset = self.repo.get_asset(str(build.get("asset_id") or ""))
            if asset.get("media_kind", "pdf") not in {"pdf", "image"}:
                raise ValueError("Page boundaries are unavailable for this source format.")
        current_revision = int(build.get("manifest_revision") or 1)
        if expected_revision is not None and int(expected_revision) != current_revision:
            raise ValueError("This document manifest changed after it was opened. Reload it before saving.")
        allowed = set(DocumentManifestModel.model_fields)
        unknown = sorted(set(changes) - allowed)
        if unknown:
            raise ValueError(f"Unknown document manifest field(s): {', '.join(unknown)}")
        current = dict(build.get("manifest") or {})
        candidate = {key: current.get(key) for key in allowed}
        candidate.update(changes)
        validated = DocumentManifestModel.model_validate(candidate).model_dump(mode="json")
        manifest = {**current, **validated}
        manifest["source_asset_id"] = build.get("asset_id")
        start_changed = "main_text_start_page" in changes and validated.get("main_text_start_page") != current.get("main_text_start_page")
        if start_changed:
            manifest.pop("main_text_start_inference", None)  # its clues describe a value that is no longer the one in use
            self._write_start_page_to_layout(str(build.get("asset_id") or ""), validated.get("main_text_start_page"))
        build["manifest"] = manifest
        build["manifest_revision"] = current_revision + 1
        build["manifest_reviewed_at"] = iso_now()
        self.repo.save_checkpoint(build_id, "manifest", manifest)
        self.repo.save_build(build)

        records = self.repo.load_records(build_id)
        if records:
            for record in records:
                # The page range also classifies the record (main text, front matter, back matter), so a change to it
                # must count as a change here even though those fields are not inherited from the manifest.
                before = ({field: record.get(field) for field in MANIFEST_INHERITED_FIELDS}, record.get("inline_citation"), record.get("full_citation"), record.get("primary_text"), record.get("region_type"))
                schema = self._schema_for(build_id)
                migrate_record_assertions(record, schema)
                if start_changed:
                    # A changed reviewed page range supersedes prior layout-derived
                    # structural assertions; human-owned record decisions remain sealed.
                    for field in ("region_type", "primary_text"):
                        assertion = current_assertion_by_name(record, field)
                        if (
                            assertion is not None
                            and assertion.authority_status not in {"human_confirmed", "human_override"}
                            and assertion.method == "human_document_layout"
                        ):
                            create_unresolved_assertion(
                                record,
                                field,
                                schema=schema,
                                derivation_method="other",
                                evaluation_status="not_evaluated",
                                method="manifest_relayout",
                                reason="The reviewed document page range changed; structural classification must be regenerated.",
                            )
                            record.pop(field, None)
                for field in MANIFEST_INHERITED_FIELDS:
                    assertion = current_assertion_by_name(record, field)
                    if assertion is not None and assertion.authority_status in {"human_override", "human_confirmed"}:
                        continue
                    record.pop(field, None)
                    create_inherited_assertion(
                        record,
                        field,
                        None,
                        schema=schema,
                        method="document_manifest",
                        reason="The current reviewed document manifest does not supply this value.",
                    )
                project_record_assertions(record)
                _apply_manifest_metadata(record, manifest)
                inline, full = _citation_strings(record)
                record["inline_citation"] = inline
                record["full_citation"] = full
                after = ({field: record.get(field) for field in MANIFEST_INHERITED_FIELDS}, inline, full, record.get("primary_text"), record.get("region_type"))
                # A record whose inherited values did not actually change has nothing new to review: leave its
                # acceptance alone instead of reopening every record for an edit that did not touch it.
                if after == before:
                    continue
                record["accepted"] = False
                record["needs_review"] = True
                record["review_reason"] = "Document manifest changed during human review; inherited metadata and citations were regenerated."
                record["record_revision"] = declared_record_revision(record, operation="the manifest-change regeneration") + 1
            self._rewrite_and_validate(build_id, records)
            build = self.repo.get_build(build_id)
        return build
