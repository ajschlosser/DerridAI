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

"""Version-2 run envelope for headless Corpus Builder execution.

Owner ruling D22 removed the v1 CorpusProcessingConfig compatibility bridge:
the v2 run envelope is the only accepted corpus-run contract. It separates
run-envelope concerns from executable pipeline definitions and pins the
pipeline identities/strategy versions that were current when the file was
exported.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..corpus_cli_config import (
    AutomaticReviewConfig,
    EnrichmentConfig,
    MetadataConfig,
    ProcessingConfig,
    ProviderConfig,
    PublicationConfig,
    SourceConfig,
)
from ..pipelines.compatibility import (
    PIPELINE_CONTRACT_VERSION,
    pipeline_strategy_requirements,
    validate_pipeline_contract_version,
    validate_pipeline_strategy_requirements,
)
from ..pipelines.models import (
    InputBinding,
    PipelineConfigOverrideSet,
    PipelineDefinition,
    PipelineStageDefinition,
)
from ..pipelines.overrides import resolve_pipeline_config
from ..pipelines.service import pipeline_hash, pipeline_service

RUN_ENVELOPE_FORMAT: Literal["derridai-corpus-run"] = "derridai-corpus-run"
RUN_ENVELOPE_VERSION: Literal[2] = 2

# Assignments the unattended Corpus Builder can exercise during a normal
# source -> enrichment -> publication run. Reviewer-only actions are excluded.
HEADLESS_CORPUS_PIPELINE_FEATURES: tuple[str, ...] = (
    "corpus_document_manifest",
    "corpus_segmentation",
    "corpus_metadata_enrichment",
    "evidence_recovery",
    "corpus_text_touchup",
    "metadata_prefill",
    "metadata_precedents",
)


class _StrictConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _reject_unknown_model_keys(
    value: Any,
    model: type[BaseModel],
    *,
    label: str,
) -> None:
    if not isinstance(value, Mapping):
        return
    unknown = sorted(set(value) - set(model.model_fields))
    if unknown:
        raise ValueError(
            f"{label} contains unknown field(s): {', '.join(unknown)}"
        )


class CorpusPipelineBinding(_StrictConfigModel):
    """One feature binding frozen to an exact executable definition."""

    definition: PipelineDefinition
    pipeline_hash: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    required_strategies: dict[str, int] = Field(min_length=1, max_length=64)
    overrides: PipelineConfigOverrideSet | None = None

    @field_validator("definition", mode="before")
    @classmethod
    def reject_unknown_definition_fields(cls, value: Any) -> Any:
        _reject_unknown_model_keys(value, PipelineDefinition, label="Pipeline definition")
        if isinstance(value, Mapping):
            for index, stage in enumerate(value.get("stages") or []):
                _reject_unknown_model_keys(
                    stage,
                    PipelineStageDefinition,
                    label=f"Pipeline stage {index}",
                )
                if isinstance(stage, Mapping):
                    for port, bindings in (stage.get("inputs") or {}).items():
                        for binding_index, binding in enumerate(bindings or []):
                            _reject_unknown_model_keys(
                                binding,
                                InputBinding,
                                label=(
                                    f"Pipeline stage {index} input {port!r} "
                                    f"binding {binding_index}"
                                ),
                            )
        return value

    @field_validator("required_strategies")
    @classmethod
    def validate_strategy_versions_shape(cls, value: dict[str, int]) -> dict[str, int]:
        normalized: dict[str, int] = {}
        for strategy_id, version in value.items():
            key = str(strategy_id).strip()
            if not key:
                raise ValueError("Strategy IDs cannot be empty.")
            version = int(version)
            if version < 1:
                raise ValueError("Strategy versions must be positive integers.")
            normalized[key] = version
        return dict(sorted(normalized.items()))

    @model_validator(mode="after")
    def validate_binding(self) -> CorpusPipelineBinding:
        if self.definition.status != "active":
            raise ValueError(
                "Portable corpus-run bindings must contain active pipeline definitions."
            )

        actual_hash = pipeline_hash(self.definition)
        if self.pipeline_hash != actual_hash:
            raise ValueError(
                f"Pipeline hash mismatch for {self.definition.pipeline_id}@"
                f"{self.definition.version}: expected {actual_hash}."
            )

        stage_strategies = {stage.strategy for stage in self.definition.stages}
        if set(self.required_strategies) != stage_strategies:
            missing = sorted(stage_strategies - set(self.required_strategies))
            extra = sorted(set(self.required_strategies) - stage_strategies)
            details = []
            if missing:
                details.append("missing " + ", ".join(missing))
            if extra:
                details.append("unexpected " + ", ".join(extra))
            raise ValueError(
                "Pipeline strategy requirements do not match the definition"
                + (": " + "; ".join(details) if details else ".")
            )
        validate_pipeline_strategy_requirements(self.required_strategies)

        if self.overrides is not None:
            if (
                self.overrides.pipeline_id != self.definition.pipeline_id
                or self.overrides.pipeline_version != self.definition.version
            ):
                raise ValueError(
                    "Pipeline overrides must target the embedded pipeline ID/version."
                )
            resolve_pipeline_config(
                self.definition,
                run_overrides=self.overrides,
            )
        return self


class CorpusPipelineBundle(_StrictConfigModel):
    """Feature -> immutable pipeline binding for one corpus run."""

    assignments: dict[str, CorpusPipelineBinding] = Field(
        min_length=1,
        max_length=32,
    )

    @field_validator("assignments")
    @classmethod
    def validate_assignment_names(
        cls,
        value: dict[str, CorpusPipelineBinding],
    ) -> dict[str, CorpusPipelineBinding]:
        normalized: dict[str, CorpusPipelineBinding] = {}
        for feature, binding in value.items():
            name = str(feature).strip()
            if not name:
                raise ValueError("Pipeline feature names cannot be empty.")
            normalized[name] = binding
        return dict(sorted(normalized.items()))


class CorpusRunConfigV2(_StrictConfigModel):
    """Portable run envelope around canonical pipeline definitions."""

    format: Literal["derridai-corpus-run"]
    version: Literal[2]
    pipeline_contract_version: int = Field(
        default=PIPELINE_CONTRACT_VERSION,
        ge=1,
    )
    source: SourceConfig = Field(default_factory=SourceConfig)
    processing: ProcessingConfig = Field(default_factory=ProcessingConfig)
    metadata: MetadataConfig = Field(default_factory=MetadataConfig)
    enrichment: EnrichmentConfig = Field(default_factory=EnrichmentConfig)
    provider: ProviderConfig = Field(default_factory=ProviderConfig)
    review: AutomaticReviewConfig = Field(default_factory=AutomaticReviewConfig)
    publication: PublicationConfig = Field(default_factory=PublicationConfig)
    pipelines: CorpusPipelineBundle

    @model_validator(mode="after")
    def validate_pipeline_bundle(self) -> CorpusRunConfigV2:
        validate_pipeline_contract_version(self.pipeline_contract_version)

        missing = sorted(
            set(HEADLESS_CORPUS_PIPELINE_FEATURES)
            - set(self.pipelines.assignments)
        )
        if missing:
            raise ValueError(
                "The v2 run envelope is missing required Corpus Builder pipeline "
                "binding(s): " + ", ".join(missing)
            )

        for feature, binding in self.pipelines.assignments.items():
            if binding.definition.purpose != feature:
                raise ValueError(
                    f"Pipeline feature {feature!r} requires purpose {feature!r}, "
                    f"not {binding.definition.purpose!r}."
                )
            validation = pipeline_service.validate(binding.definition)
            errors = [
                issue.message
                for issue in validation.issues
                if issue.level == "error"
            ]
            if errors:
                raise ValueError(
                    f"Pipeline feature {feature!r} contains an invalid definition: "
                    + "; ".join(errors)
                )
        return self

    def build_request(
        self,
        *,
        environ: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """Project the run envelope into the shared Corpus Builder request vocabulary.

        Source ingestion settings are intentionally not included here; the headless
        runner applies them while registering the source, then adds asset_id.
        """
        environment = os.environ if environ is None else environ
        segmentation = self.processing.segmentation
        guidance = {
            name: item.model_dump(mode="json")
            for name, item in self.metadata.guidance.items()
        }
        request: dict[str, Any] = {
            "profile_id": self.processing.profile_id,
            "provider": self.provider.type,
            "model": self.provider.model,
            "base_url": self.provider.base_url,
            "max_concurrent_requests": self.provider.concurrency,
            "record_sizing": {
                "preferred_record_chars": segmentation.preferred_record_chars,
                "record_length_tolerance": segmentation.record_length_tolerance,
                "long_record_chars": segmentation.long_record_chars,
                "absolute_record_chars": segmentation.absolute_record_chars,
            },
            "topology_policy": {
                "mode": segmentation.mode,
                "source_units_per_record": segmentation.source_units_per_record,
                "records_per_page": segmentation.records_per_page,
            },
            "schema_id": self.metadata.schema_id,
            "run_guidance": guidance,
            "auto_clean_text": self.processing.text.clean,
            "llm_touchup_during_enrichment": self.processing.text.llm_touchup,
            "enrichment_mode": self.enrichment.mode,
            "semantic_indexing": self.enrichment.semantic_indexing,
            "document_intelligence_profile": self.processing.document_intelligence.profile,
            "document_nlp_provider": self.processing.document_intelligence.provider,
            "document_nlp_include_events": self.processing.document_intelligence.include_events,
            "work_metadata": dict(self.metadata.work),
            "document_metadata": dict(self.metadata.document),
            "autonomous": {
                "enabled": True,
                "passes": self.enrichment.passes,
                "min_confidence": self.review.min_confidence,
                "unresolved": self.review.unresolved,
                "accept_records": True,
                "publish": False,
            },
        }
        if self.provider.api_key_env:
            api_key = str(environment.get(self.provider.api_key_env) or "").strip()
            if not api_key:
                raise ValueError(
                    f"Provider credential environment variable "
                    f"{self.provider.api_key_env!r} is not set"
                )
            request["api_key"] = api_key
        return {key: value for key, value in request.items() if value is not None}

    def public_snapshot(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    def execution_pipeline_bindings(self) -> dict[str, dict[str, Any]]:
        """Return the validated, secret-free bindings persisted with a headless build."""

        return {
            feature: binding.model_dump(mode="json")
            for feature, binding in self.pipelines.assignments.items()
        }

    def pipeline_identity_snapshot(self) -> dict[str, dict[str, Any]]:
        """Return compact baseline/effective identities for reproducibility manifests."""

        snapshot: dict[str, dict[str, Any]] = {}
        for feature, binding in self.pipelines.assignments.items():
            resolution = resolve_pipeline_config(
                binding.definition,
                run_overrides=binding.overrides,
            )
            snapshot[feature] = {
                "pipeline_id": binding.definition.pipeline_id,
                "pipeline_version": binding.definition.version,
                "baseline_hash": binding.pipeline_hash,
                "effective_hash": resolution.effective_hash,
                "required_strategies": dict(binding.required_strategies),
                "overridden": binding.overrides is not None,
            }
        return snapshot

    def assert_runtime_pipeline_capabilities(self) -> None:
        """Recheck executable strategy versions before source extraction.

        The run envelope owns its definitions and overrides, so mutable system
        assignments are intentionally irrelevant once the file has been loaded.
        """

        for binding in self.pipelines.assignments.values():
            validate_pipeline_strategy_requirements(binding.required_strategies)
            if binding.overrides is not None:
                resolve_pipeline_config(
                    binding.definition,
                    run_overrides=binding.overrides,
                )


def _binding_for_feature(
    feature: str,
    *,
    use_system_assignments: bool,
) -> CorpusPipelineBinding:
    if use_system_assignments:
        from ..pipelines.manager import pipeline_manager

        resolved = pipeline_manager.resolve(feature)
        definition = PipelineDefinition.model_validate(resolved["pipeline"])
        resolved_hash = str(
            resolved.get("pipeline_hash") or pipeline_hash(definition)
        )
    else:
        from ..pipelines.defaults import built_in_assignment, built_in_pipeline

        assignment = built_in_assignment(feature)
        if assignment is None:
            raise KeyError(feature)
        definition = built_in_pipeline(
            assignment.pipeline_id,
            assignment.pipeline_version,
        )
        if definition is None:
            raise KeyError(
                f"{assignment.pipeline_id}@{assignment.pipeline_version}"
            )
        resolved_hash = pipeline_hash(definition)

    return CorpusPipelineBinding(
        definition=definition,
        pipeline_hash=resolved_hash,
        required_strategies=pipeline_strategy_requirements(definition),
    )


def default_run_envelope(
    *,
    use_system_assignments: bool = True,
) -> CorpusRunConfigV2:
    """Build the current v2 run envelope with default settings and bindings.

    Server-side exports (Pipeline Studio) and tests use this to obtain a valid
    envelope directly, without a v1 input file. ``use_system_assignments=False``
    binds the code-owned defaults compiled into the binary instead of consulting
    server persistence.
    """

    bindings: dict[str, CorpusPipelineBinding] = {}
    for feature in HEADLESS_CORPUS_PIPELINE_FEATURES:
        try:
            bindings[feature] = _binding_for_feature(
                feature,
                use_system_assignments=use_system_assignments,
            )
        except KeyError as exc:
            raise ValueError(
                f"Cannot build the default run envelope: required pipeline "
                f"feature {feature!r} is unavailable."
            ) from exc

    return CorpusRunConfigV2(
        format=RUN_ENVELOPE_FORMAT,
        version=RUN_ENVELOPE_VERSION,
        pipelines=CorpusPipelineBundle(assignments=bindings),
    )


def load_run_config(path: str | Path) -> CorpusRunConfigV2:
    """Load the current v2 corpus-run envelope.

    Owner ruling D22 removed the v1 CorpusProcessingConfig bridge: only the
    current v2 run envelope is accepted. A legacy ``version: 1`` file, an
    unsupported format/version marker, or any other document is rejected
    clearly; the file on disk is never modified or deleted (finding R18: never
    silently relabel unsupported data as current).
    """

    config_path = Path(path)
    try:
        payload = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"Unable to read configuration {config_path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid YAML in {config_path}: {exc}") from exc

    if not isinstance(payload, dict):
        raise ValueError("Corpus run configuration must be a YAML mapping")

    declared_format = payload.get("format")
    declared_version = payload.get("version")
    if declared_version == 1 or (
        declared_format == RUN_ENVELOPE_FORMAT
        and declared_version != RUN_ENVELOPE_VERSION
    ):
        raise ValueError(
            f"{config_path.name} declares an unsupported run-contract version "
            f"(version {declared_version!r}). DerridAI accepts only the current "
            f"v{RUN_ENVELOPE_VERSION} run envelope (format "
            f"{RUN_ENVELOPE_FORMAT!r}); the v1 compatibility bridge has been "
            "removed. The file has been left untouched."
        )
    return CorpusRunConfigV2.model_validate(payload)


def dump_run_config(config: CorpusRunConfigV2) -> str:
    """Serialize a v2 run envelope deterministically without runtime secrets."""

    return yaml.safe_dump(
        config.public_snapshot(),
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )
