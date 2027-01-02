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

import pytest
from app.pipelines.contracts import input_ports, output_ports
from app.pipelines.defaults import BUILT_IN_PIPELINES
from app.pipelines.models import PipelineDefinition
from app.pipelines.registry import strategy_registry
from app.pipelines.service import PipelineService, pipeline_hash
from pydantic import ValidationError


def test_legacy_strategy_ports_keep_their_declared_types() -> None:
    spec = strategy_registry.require("retrieve.lexical_bm25").model_copy(
        update={"inputs": [], "outputs": []}
    )
    assert input_ports(spec)[0].model_dump()["data_type"] == spec.input_type
    assert output_ports(spec)[0].model_dump()["data_type"] == spec.output_type
    assert input_ports(spec)[0].required is True
    any_input = spec.model_copy(update={"input_type": "any"})
    assert input_ports(any_input)[0].required is False


@pytest.mark.parametrize("direction", ["input", "output"])
def test_legacy_strategy_ports_reject_unknown_types(direction: str) -> None:
    spec = strategy_registry.require("retrieve.lexical_bm25").model_copy(
        update={"inputs": [], "outputs": [], f"{direction}_type": "not-a-port-type"}
    )
    with pytest.raises(ValidationError) as exc:
        (input_ports if direction == "input" else output_ports)(spec)
    assert exc.value.errors()[0]["loc"] == ("data_type",)


def test_built_in_pipeline_catalog_is_graph_valid() -> None:
    service = PipelineService()

    results = {
        (item.pipeline_id, item.version): service.validate(item)
        for item in BUILT_IN_PIPELINES
    }

    assert results
    for pipeline_key, result in results.items():
        assert result.valid, (pipeline_key, result.model_dump())

    reviewer = results[("evidence.reviewer.current", 2)]
    reviewer_codes = {issue.code for issue in reviewer.issues}
    assert "evidence_without_support_gate" not in reviewer_codes
    assert "evidence_without_provenance_gate" not in reviewer_codes

    legacy = results[("evidence.reviewer.current", 1)]
    legacy_codes = {issue.code for issue in legacy.issues}
    assert "evidence_without_support_gate" in legacy_codes
    assert "evidence_without_provenance_gate" in legacy_codes


def test_pipeline_validator_rejects_unknown_strategy_and_cycles() -> None:
    service = PipelineService()
    pipeline = PipelineDefinition.model_validate(
        {
            "pipeline_id": "broken",
            "version": 1,
            "name": "Broken",
            "purpose": "test",
            "entry_stage_ids": ["a"],
            "stages": [
                {
                    "id": "a",
                    "strategy": "retrieve.lexical_bm25",
                    "next": ["b"],
                },
                {
                    "id": "b",
                    "strategy": "missing.strategy",
                    "next": ["a"],
                },
            ],
        }
    )

    result = service.validate(pipeline)

    assert result.valid is False
    codes = {issue.code for issue in result.issues}
    assert "unknown_strategy" in codes
    assert "cycle" in codes


def test_pipeline_validator_checks_stage_contract_types() -> None:
    service = PipelineService()
    pipeline = PipelineDefinition.model_validate(
        {
            "pipeline_id": "bad-types",
            "version": 1,
            "name": "Bad types",
            "purpose": "test",
            "entry_stage_ids": ["retrieve"],
            "stages": [
                {
                    "id": "retrieve",
                    "strategy": "retrieve.chroma_similarity",
                    "next": ["generate"],
                },
                {
                    "id": "generate",
                    "strategy": "llm.generate_answer",
                },
            ],
        }
    )

    result = service.validate(pipeline)

    assert result.valid is False
    assert any(issue.code == "incompatible_stage_types" for issue in result.issues)


def test_pipeline_hash_is_stable_for_equivalent_model_dumps() -> None:
    pipeline = next(item for item in BUILT_IN_PIPELINES if item.pipeline_id == "research.current")
    reconstructed = PipelineDefinition.model_validate(pipeline.model_dump(mode="json"))

    assert pipeline_hash(pipeline) == pipeline_hash(reconstructed)


def test_builtin_resolution_exposes_assignment_pipeline_and_validation() -> None:
    result = PipelineService().resolve_builtin("research")

    assert result["assignment"]["pipeline_id"] == "research.current"
    assert result["pipeline"]["purpose"] == "research"
    assert result["validation"]["valid"] is True
    assert len(result["pipeline_hash"]) == 64


def test_pipeline_validator_rejects_unknown_config_keys() -> None:
    service = PipelineService()
    pipeline = PipelineDefinition.model_validate(
        {
            "pipeline_id": "bad-config",
            "version": 1,
            "name": "Bad config",
            "purpose": "test",
            "entry_stage_ids": ["retrieve"],
            "stages": [
                {
                    "id": "retrieve",
                    "strategy": "retrieve.lexical_bm25",
                    "config": {"fetch_kk": 25},
                    "next": ["select"],
                },
                {
                    "id": "select",
                    "strategy": "select.top_k",
                    "config": {"limit": 5},
                },
            ],
        }
    )

    result = service.validate(pipeline)

    assert result.valid is False
    assert any(issue.code == "unknown_config_key" for issue in result.issues)


def test_active_evidence_pipeline_without_required_gates_is_invalid() -> None:
    service = PipelineService()
    legacy = next(
        item
        for item in BUILT_IN_PIPELINES
        if item.pipeline_id == "evidence.reviewer.current" and item.version == 1
    )
    active = legacy.model_copy(
        update={
            "pipeline_id": "evidence.unsafe",
            "status": "active",
            "built_in": False,
        }
    )

    result = service.validate(active)

    assert result.valid is False
    codes = {issue.code for issue in result.issues}
    assert "evidence_without_support_gate" in codes
    assert "evidence_without_provenance_gate" in codes


@pytest.mark.parametrize(
    "dtype",
    [
        "embedding",
        "metadata_candidate_set",
        "metadata_hypothesis_set",
        "metadata_inference_request_set",
        "metadata_proposal_set",
    ],
)
def test_metadata_artifact_types_are_explicit_port_contracts(dtype):
    from app.pipelines.models import PortSpec

    assert PortSpec(name="artifact", data_type=dtype).data_type == dtype


def test_trait_contracts_normalize_and_preserve_legacy_serialization():
    from app.pipelines.models import PortSpec
    from app.pipelines.purposes import RunInputSpec

    legacy = PortSpec(name="items", data_type="candidate_set").model_dump()
    assert "required_traits" not in legacy and "produced_traits" not in legacy
    assert (
        "produced_traits"
        not in RunInputSpec(name="items", data_type="candidate_set").model_dump()
    )
    port = PortSpec(
        name="items",
        data_type="candidate_set",
        produced_traits=["source_bound", "support_validated", "source_bound"],
    )
    assert port.produced_traits == ["source_bound", "support_validated"]
    assert (
        PortSpec.model_validate(port.model_dump()).produced_traits
        == port.produced_traits
    )
    with pytest.raises(ValidationError):
        PortSpec(
            name="items", data_type="candidate_set", required_traits=["invalid trait"]
        )


@pytest.mark.parametrize(
    "authority", ["human_confirmed", "human_override", "reviewer_approval"]
)
def test_computational_output_traits_cannot_create_reviewer_authority(authority):
    from app.pipelines.models import PortSpec

    with pytest.raises(ValidationError, match="reviewer authority"):
        PortSpec(name="items", data_type="candidate_set", produced_traits=[authority])


# --- R33/T33: contract versioning discipline ---------------------------------
#
# A pipeline definition is identified by name@version plus a content hash, and
# every exported binding pins the strategy versions it needs. These tests pin
# the versioning mechanics the run envelope relies on: content changes are
# visible, strategy drift is refused, and contract labels stay versioned.


def test_changed_definition_content_under_the_same_name_changes_the_hash() -> None:
    """A changed prompt or parameter under an unchanged name is still a change.

    The hash-pinned run envelope can only refuse a stale binding if the hash
    actually moves when definition content (for example a stage's config,
    which is where prompts and parameters live) changes under the same
    pipeline_id@version. The graph shape alone staying identical is not
    enough for the binding to be accepted.
    """
    pipeline = next(
        item
        for item in BUILT_IN_PIPELINES
        if item.pipeline_id == "research.current" and item.version == 1
    )
    baseline = pipeline_hash(pipeline)

    stage = next(item for item in pipeline.stages if item.id == "rerank")
    changed_config = {**stage.config, "top_k": stage.config["top_k"] + 1}
    stages = [
        stage.model_copy(update={"config": changed_config})
        if item is stage
        else item
        for item in pipeline.stages
    ]
    changed = pipeline.model_copy(update={"stages": stages})

    assert changed.pipeline_id == pipeline.pipeline_id
    assert changed.version == pipeline.version
    assert [item.id for item in changed.stages] == [
        item.id for item in pipeline.stages
    ]
    assert pipeline_hash(changed) != baseline


def test_strategy_requirements_are_pinned_and_drift_is_refused() -> None:
    """Strategy implementation drift under an unchanged id is a visible refusal.

    A strategy version change is an implementation contract change. An export
    pins the versions it was built against; running it against a different
    version must fail loudly rather than silently reinterpret the definition.
    """
    from app.pipelines.compatibility import (
        pipeline_strategy_requirements,
        validate_pipeline_strategy_requirements,
    )

    pipeline = next(
        item
        for item in BUILT_IN_PIPELINES
        if item.pipeline_id == "research.current" and item.version == 1
    )
    requirements = pipeline_strategy_requirements(pipeline)
    assert requirements

    # The pinned versions match the current registry exactly.
    validate_pipeline_strategy_requirements(requirements)

    drifted = {
        strategy_id: version + 1 for strategy_id, version in requirements.items()
    }
    with pytest.raises(ValueError, match="this DerridAI installation provides v"):
        validate_pipeline_strategy_requirements(drifted)

    missing = {
        strategy_id: version - 1
        for strategy_id, version in requirements.items()
        if version > 1
    }
    if missing:
        with pytest.raises(ValueError, match="this DerridAI installation provides v"):
            validate_pipeline_strategy_requirements(missing)


def test_pipeline_contract_version_boundaries_are_both_directions() -> None:
    """Unsupported contract versions are refused whether older or newer."""
    from app.pipelines.compatibility import (
        PIPELINE_CONTRACT_VERSION,
        validate_pipeline_contract_version,
    )

    validate_pipeline_contract_version(PIPELINE_CONTRACT_VERSION)

    with pytest.raises(ValueError, match="older than this DerridAI runtime"):
        validate_pipeline_contract_version(PIPELINE_CONTRACT_VERSION - 1)

    with pytest.raises(ValueError, match="newer than this DerridAI runtime"):
        validate_pipeline_contract_version(PIPELINE_CONTRACT_VERSION + 1)


def test_run_envelope_refuses_a_binding_whose_purpose_is_not_its_feature() -> None:
    """An incompatible run config is refused before any source is touched.

    Each headless feature must bind a pipeline whose purpose matches the
    feature. Swapping in a differently-purposed definition (hash and strategy
    requirements recomputed so the earlier checks pass) must still fail on
    the purpose mismatch rather than execute the wrong pipeline.
    """
    from app.corpus.corpus_run_config import (
        HEADLESS_CORPUS_PIPELINE_FEATURES,
        default_run_envelope,
    )
    from app.pipelines.compatibility import pipeline_strategy_requirements
    from app.pipelines.defaults import built_in_pipeline
    from app.pipelines.service import pipeline_hash

    envelope = default_run_envelope(use_system_assignments=False)
    payload = envelope.public_snapshot()
    feature = HEADLESS_CORPUS_PIPELINE_FEATURES[0]
    assignment = payload["pipelines"]["assignments"][feature]

    foreign = built_in_pipeline("research.current", 1)
    assert foreign is not None
    assert foreign.purpose != feature
    assignment["definition"] = foreign.model_dump(mode="json")
    assignment["pipeline_hash"] = pipeline_hash(foreign)
    assignment["required_strategies"] = pipeline_strategy_requirements(foreign)

    from app.corpus.corpus_run_config import CorpusRunConfigV2

    with pytest.raises(ValueError, match=f"requires purpose {feature!r}"):
        CorpusRunConfigV2.model_validate(payload)


def test_routing_contracts_carry_their_version_label_and_refuse_others() -> None:
    """Versioned interchange contracts reject a different version's label.

    ``metadata-candidate-routing-v1`` and ``metadata-candidate-collection-v1``
    are the versioned alternative to bare stage labels: the contract identity
    travels with every request, and a payload claiming another version is
    refused instead of reinterpreted.
    """
    from app.pipelines.metadata_candidate_collection import CandidateBinding
    from app.pipelines.metadata_candidate_routing import InferenceRequest

    binding_payload = {
        "record_id": "r1",
        "record_revision": 1,
        "source_fingerprint": "fingerprint",
        "schema_hash": "schema-hash",
        "context_hash": "context-hash",
    }
    binding = CandidateBinding.model_validate(binding_payload)
    assert binding.contract == "metadata-candidate-collection-v1"
    with pytest.raises(ValidationError):
        CandidateBinding.model_validate(
            {**binding_payload, "contract": "metadata-candidate-collection-v2"}
        )

    request = InferenceRequest(
        binding=binding,
        field_name="position_holder",
        route="INFER",
        text="Derrida writes about the trace.",
        source_document_id="doc-1",
        field_definition={"type": "string"},
    )
    assert request.contract == "metadata-candidate-routing-v1"
    assert (
        request.model_dump()["contract"] == "metadata-candidate-routing-v1"
    )
    with pytest.raises(ValidationError):
        InferenceRequest.model_validate(
            {**request.model_dump(), "contract": "metadata-candidate-routing-v2"}
        )
