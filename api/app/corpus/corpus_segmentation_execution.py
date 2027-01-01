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

"""Boundary-segmentation execution: LLM candidate batches and second-reader adjudication.

Moved verbatim out of PdfCorpusBuildManager as a mixin (see corpus_review_actions.py's
module docstring for why a mixin, not free functions, and corpus_build_lifecycle.py's for
why every mixin's mypy stub block must be wrapped in `if TYPE_CHECKING:`).
"""

from __future__ import annotations

import copy
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

from ..concurrency import provider_limit
from ..language_segmentation import profile_metadata
from ..pipelines.corpus_segmentation import SEGMENTATION_FEATURE, SegmentationSession
from .corpus_llm_helpers import (
    _generation_options,
    _llm_config,
    _provider_roles,
    _stage_limits,
)
from .corpus_models import (
    SEGMENTATION_PROMPT_VERSION,
    BoundaryAuditResponseModel,
    BoundaryBatchResponseModel,
    segmentation_dimensions_for_profile,
)
from .corpus_record_quality import iso_now
from .corpus_segmentation import (
    _apply_boundary_adjudication_to_records,
    _boundary_audit_candidates,
    _candidate_route,
    _deterministic_boundary_candidates,
    _normalize_topology,
    _record_sizing_policy,
)
from .stage_cache import (
    LayerKeyRequest,
    ModelIdentity,
    PublishEntry,
    build_layer_key,
    tag_model_identity,
)

# The boundary stage's response-contract identity (plan §4.3): the schema name
# the provider call declares, and the response model that validates it. Both
# are key inputs — a contract change is a miss, never a reinterpretation.
_BOUNDARY_RESPONSE_SCHEMA = "derridai_boundary_batch_v6"


def _manifest_prompt_context(manifest: dict[str, Any]) -> dict[str, Any]:
    """Return only source-document context that is appropriate for LLM boundary prompts."""
    return {
        key: manifest.get(key)
        for key in ("title", "document_author", "translator", "language", "document_type")
        if manifest.get(key) not in (None, "")
    }


def _boundary_dimension_prompt_phrase(dimensions: tuple[str, ...]) -> str:
    """Render profile-owned segmentation dimensions without changing prompt semantics."""
    labels = [dimension.replace("_", " ") for dimension in dimensions]
    if len(labels) == 1:
        return labels[0]
    return f"{', '.join(labels[:-1])}, or {labels[-1]}"


# The fallback pair a transition receives when the batch did not answer it:
# either the model omitted it or the whole call failed. Topology safety says a
# boundary without an adjudication stays where it is; the entry records WHY it
# is a fallback so the reuse gate can ask again later instead of treating the
# fallback as an adjudicated result.
_OMISSION_SOURCE = "deterministic_keep_after_omission"


def _stable_pipeline_identity(request: dict[str, Any]) -> dict[str, Any] | None:
    """The reuse-comparable subset of the segmentation pipeline's identity, or None.

    A session identity also carries a per-run trace id and thread-local stage
    paths, which change per pass and per call and are therefore excluded from
    comparison. What the comparison binds is the part that says "the same
    pipeline": feature, pipeline id, version, and resolved hash. None means the
    pipeline could not be resolved on this pass. Segmentation has no
    pipeline-independent mode, so None always means resolution failed: opening
    a session (the same resolution) would fail, and the reuse gate treats every
    cached decision as unverifiable — the pass's questions become its visible
    classifier failures rather than silent cache hits.
    """
    try:
        from ..pipelines.execution_resolution import resolve_execution_pipeline
        from ..pipelines.models import PipelineDefinition
        from ..pipelines.service import pipeline_hash

        resolved = resolve_execution_pipeline(SEGMENTATION_FEATURE, request)
        pipeline = PipelineDefinition.model_validate(resolved["pipeline"])
        return {
            "feature": SEGMENTATION_FEATURE,
            "pipeline_id": pipeline.pipeline_id,
            "pipeline_version": pipeline.version,
            "pipeline_hash": str(resolved.get("pipeline_hash") or pipeline_hash(pipeline)),
        }
    except Exception:  # noqa: BLE001 - an unavailable pipeline is a runtime state, reported as failure below
        return None


def _boundary_layer_identity(request: dict[str, Any]) -> ModelIdentity:
    """The resolved tag-level model identity of the boundary call (§4.4).

    The identity binds the RESOLVED provider/model (the model the call would
    actually use through ``default_model``), not raw request spellings, so two
    configurations that resolve to the same model share a layer. Digest
    discovery is not landed: the identity is tag-level and reuse carries the
    recorded limitation (§4.4 rule 3).
    """
    provider, model, base_url, _api_key, _generation = _llm_config(request)
    return tag_model_identity(
        provider,
        base_url,
        model,
        provider_profile_id=str(request.get("provider_profile_id") or ""),
        model_version=str(request.get("model_version") or ""),
    )


def _boundary_provider_role_blocks(request: dict[str, Any]) -> list[dict[str, str]]:
    """The resolved provider blocks of every role the chain configures.

    A decision may be answered by the review role after escalation, so the key
    binds every role the chain configures: two builds with different review
    providers compute under different responder sets and must not share a
    layer. The primary identity in ``model_identity`` stays the publisher's
    established identity.
    """
    blocks: list[dict[str, str]] = []
    reviewer = request.get("_review_provider")
    for role in sorted(_provider_roles(request)):
        config = reviewer if role == "review" and isinstance(reviewer, dict) else request
        provider, model, base_url, _api_key, _generation = _llm_config(config)
        blocks.append({
            "role": role,
            "provider": provider,
            "model": model,
            "base_url": str(base_url or ""),
        })
    return blocks


def _boundary_layer_key(
    candidate: dict[str, Any],
    left: dict[str, Any],
    right: dict[str, Any],
    request: dict[str, Any],
    manifest: dict[str, Any] | None,
    *,
    boundary_dimensions: tuple[str, ...],
    profile: dict[str, Any],
    pipeline: dict[str, Any],
) -> str:
    """One transition's cross-build layer key (plan §4.3, boundary set).

    The per-transition superset of the within-build fingerprint: prompt
    version, both blocks' ids and rendered text/language, manifest context,
    the profile's effective boundary dimensions and id/version, candidate
    signals, the response contract (schema name + response-model identity),
    the stage limits actually used, the FULL generation dump, the resolved
    provider role blocks, and the pipeline certification. Batch composition,
    sibling transitions, and the confidence threshold are deliberate
    non-dependencies: the sibling-sensitivity gate (I6) resolved them as
    transport and acceptance-time concerns (§4.3). Text digests bind the
    RENDERED windows — what the computation actually sees — while the
    within-build fingerprint keeps its own semantics unchanged.
    """
    limits = _stage_limits(request)
    manifest_context = _manifest_prompt_context(manifest or {})
    # Mirror the prompt's language resolution exactly (raw manifest language
    # as the fallback); the prompt renders an empty language as "unknown", so
    # the key binds the rendered value and two raw spellings that render
    # identically share a key.
    fallback_language = (manifest or {}).get("language")
    left_language = str(left.get("thread_language") or fallback_language or "").strip() or "unknown"
    right_language = str(right.get("thread_language") or fallback_language or "").strip() or "unknown"
    inputs: dict[str, Any] = {
        "left_block_id": str(left.get("block_id") or ""),
        "left_text_sha256": hashlib.sha256(str(left.get("text") or "")[-3200:].encode("utf-8")).hexdigest(),
        "left_language": left_language,
        "right_block_id": str(right.get("block_id") or ""),
        "right_text_sha256": hashlib.sha256(str(right.get("text") or "")[:3200].encode("utf-8")).hexdigest(),
        "right_language": right_language,
        "manifest_context": manifest_context,
        "boundary_dimensions": list(boundary_dimensions),
        "profile_id": str(profile.get("id") or ""),
        "profile_version": str(profile.get("version") or ""),
        "candidate_signals": [str(item) for item in (candidate.get("signals") or [])],
        "response_model": f"{BoundaryBatchResponseModel.__module__}.{BoundaryBatchResponseModel.__qualname__}",
        "stage_limits": {"segmentation_num_predict": int(limits["segmentation_num_predict"])},
        "generation": _generation_options(request).model_dump(mode="json"),
        "provider_roles": _boundary_provider_role_blocks(request),
    }
    # The pipeline certification binds as strings: the resolved pipeline's
    # version is an int, and the key derivation requires named, string values
    # so the canonical form stays unambiguous. Stringifying is lossless for
    # the certification's comparison semantics.
    return build_layer_key(
        LayerKeyRequest(
            stage="boundary",
            contract_versions={
                "segmentation_prompt": SEGMENTATION_PROMPT_VERSION,
                "boundary_response_schema": _BOUNDARY_RESPONSE_SCHEMA,
            },
            inputs=inputs,
            model_identity=_boundary_layer_identity(request),
            pipeline={key: str(value) for key, value in pipeline.items()},
        )
    )


def _boundary_layer_pair(payload: bytes, candidate: dict[str, Any]) -> dict[str, Any] | None:
    """Install-gate validation of a consulted boundary layer payload (§4.6).

    A hit skips the model call, never the validation: the payload must parse,
    carry the current response contract's decision vocabulary, bind to this
    candidate's seam, and normalize to the pair shape the checkpoint path
    installs. Anything else is a safe miss — the caller re-asks the
    transition.
    """
    try:
        parsed = json.loads(payload)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    after = str(parsed.get("after_block_id") or "")
    if after != str(candidate.get("after_block_id") or ""):
        return None
    decision = str(parsed.get("decision") or "")
    if decision not in {"split", "keep"}:
        return None
    try:
        confidence = max(0.0, min(1.0, float(parsed.get("confidence") or 0)))
    except (TypeError, ValueError):
        return None
    changes = parsed.get("changes") or []
    if not isinstance(changes, list):
        return None
    return {
        "after_block_id": after,
        "decision": decision,
        "confidence": confidence,
        "changes": [str(item) for item in changes],
        "source": "local_batch_classifier",
    }


def _boundary_chunk_entries(
    chunk: list[tuple[dict[str, Any], str]],
    results: dict[str, dict[str, Any]],
    failure: str | None,
    pipeline_identity: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Build the decision entries for one completed boundary chunk.

    A transition the batch did not answer — omitted by the model, or lost to a
    failed call — receives the deterministic KEEP fallback. The entry carries
    the failure string or omission source so the reuse gate distinguishes a
    real adjudication from a fallback that should be re-asked.
    """
    entries: dict[str, dict[str, Any]] = {}
    for candidate, fingerprint in chunk:
        bid = str(candidate["after_block_id"])
        pair = results.get(bid) or {
            "after_block_id": bid,
            "decision": "keep",
            "confidence": 0.0,
            "changes": [],
            "source": _OMISSION_SOURCE,
        }
        entries[bid] = {
            "pair": pair,
            "failure": failure,
            "fingerprint": fingerprint,
            "pipeline": pipeline_identity,
        }
    return entries


def _boundary_decision_reusable(
    cached: Any,
    fingerprint: str,
    current_pipeline: dict[str, Any] | None,
) -> bool:
    """Whether a cached boundary decision may be reused instead of re-asked.

    Reuse requires an adjudicated result of the current pipeline:

    - the fingerprint matches (prompt version, evidence text, model, knobs);
    - the decision did not fail — a provider failure was not an adjudication,
      and reusing it would silently settle a boundary (CORE-ID-014);
    - the transition was not omitted — a successful batch that skipped a
      transition stored a deterministic KEEP fallback; a retry could yield a
      real decision, so omissions are re-asked like failures;
    - the pipeline identity matches — a decision adjudicated under a different
      pipeline (id, version, or resolved hash) is not evidence about this
      pipeline's behavior. When the pipeline is unresolvable on this pass,
      equivalence cannot be established at all: no cached decision is reused
      (an unverifiable cache hit would silently settle a boundary as if the
      current pipeline had adjudicated it), and the questions become the
      pass's visible classifier failures instead.
    """
    if not isinstance(cached, dict):
        return False
    if cached.get("fingerprint") != fingerprint:
        return False
    pair = cached.get("pair")
    if not isinstance(pair, dict):
        return False
    if cached.get("failure"):
        return False
    if pair.get("source") == _OMISSION_SOURCE:
        return False
    if current_pipeline is None:
        # Segmentation has no pipeline-independent mode, so None always means
        # resolution failed on this pass. Every cached decision is therefore
        # unverifiable evidence: it joins the pending set, which surfaces as
        # the same visible failure an unresolvable pipeline produces with
        # nothing cached. Entries are preserved, so a later pass whose
        # pipeline resolves again can still reuse them.
        return False
    stored = cached.get("pipeline")
    if not isinstance(stored, dict):
        return False
    if any(stored.get(key) != value for key, value in current_pipeline.items()):
        return False
    return True


class BuildSegmentationExecutionMixin:
    """Mixin members declared here exist on PdfCorpusBuildManager, not on this mixin itself.

    See corpus_review_actions.py's identical block for the full explanation, including why
    everything below is wrapped in `if TYPE_CHECKING:`.
    """

    if TYPE_CHECKING:
        repo: Any
        _lock: Any

        def _append_warning(self, build_id: str, message: str) -> None: ...
        def _cancelled(self, build_id: str) -> bool: ...
        def _chat_json(self, request: dict[str, Any], prompt: str, *, response_model: type[Any], max_tokens: int = ..., schema_name: str = ..., attempts: int = ..., build_id: str = ..., roles: tuple[str, ...] = ..., escalated: bool = ...) -> dict[str, Any]: ...
        def _increment_metric(self, build_id: str, key: str, amount: int = 1) -> None: ...
        def _profile_for(self, build_id: str) -> dict[str, Any]: ...
        def _stage_cache_client(self, build_id: str) -> Any: ...
        def _update(self, build_id: str, **changes: Any) -> dict[str, Any]: ...

    def _boundary_cache_fingerprint(
        self,
        left: dict[str, Any],
        right: dict[str, Any],
        request: dict[str, Any],
        manifest: dict[str, Any] | None = None,
    ) -> str:
        generation = _generation_options(request)
        payload = {
            "prompt": SEGMENTATION_PROMPT_VERSION,
            "left_id": left.get("block_id"), "left_text": left.get("text"),
            "left_thread_language": left.get("thread_language"),
            "right_id": right.get("block_id"), "right_text": right.get("text"),
            "right_thread_language": right.get("thread_language"),
            "document_context": _manifest_prompt_context(manifest or {}),
            "provider": request.get("provider"), "model": request.get("model"),
            "temperature": generation.temperature, "top_p": generation.top_p,
            "top_k": generation.top_k, "seed": generation.seed,
        }
        return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()


    def _consult_boundary_layer(
        self,
        candidate: dict[str, Any],
        left: dict[str, Any],
        right: dict[str, Any],
        request: dict[str, Any],
        manifest: dict[str, Any] | None,
        *,
        boundary_dimensions: tuple[str, ...],
        profile: dict[str, Any],
        pipeline: dict[str, Any],
        build_id: str,
    ) -> dict[str, Any] | None:
        """Cross-build layer consult for one pending transition (I6, plan §4.5).

        Returns the validated pair to install, or None when the transition
        must be asked. The client owns the discipline: a scratch build
        bypasses the read entirely (zero store reads), store failures degrade
        to warned misses, and hit/miss accounting rides the build's ledger.
        The install gate re-validates the payload (§4.6): a corrupt or
        foreign payload is a visible safe miss, and the candidate is re-asked.
        """
        client = self._stage_cache_client(build_id)
        layer_key = _boundary_layer_key(
            candidate, left, right, request, manifest,
            boundary_dimensions=boundary_dimensions, profile=profile, pipeline=pipeline,
        )
        result = client.consult("boundary", layer_key, current_identity=_boundary_layer_identity(request))
        if not result.hit:
            return None
        pair = _boundary_layer_pair(result.payload or b"", candidate)
        if pair is None:
            self._append_warning(
                build_id,
                f"A boundary layer hit for seam {candidate.get('after_block_id')} failed install-gate "
                f"validation; the transition was re-asked (key digest {(result.key_digest or '')[:12]}).",
            )
            return None
        return pair


    def _publish_boundary_layer(
        self,
        chunk: list[tuple[dict[str, Any], str]],
        results: dict[str, dict[str, Any]],
        failure: str | None,
        blocks: list[dict[str, Any]],
        request: dict[str, Any],
        manifest: dict[str, Any],
        *,
        boundary_dimensions: tuple[str, ...],
        profile: dict[str, Any],
        pipeline: dict[str, Any] | None,
        build_id: str,
    ) -> None:
        """Publish one chunk's validated adjudications as cross-build layers.

        Only the model's answers publish (§4.5): a failed call (empty results)
        and an omitted transition's deterministic KEEP fallback are never
        layers. The client owns the rest — a scratch build still publishes
        its own validated results (decision 2), publication failures degrade
        to a visible skip, and first-valid-publisher-wins keeps an existing
        row against a concurrent publisher (§4.11).
        """
        if failure or pipeline is None or not results:
            return
        identity = _boundary_layer_identity(request)
        entries: list[PublishEntry] = []
        for candidate, _fingerprint in chunk:
            bid = str(candidate.get("after_block_id") or "")
            pair = results.get(bid)
            if pair is None:
                # Omitted: the deterministic fallback is not an adjudication.
                continue
            i = int(candidate["index"])
            layer_key = _boundary_layer_key(
                candidate, blocks[i], blocks[i + 1], request, manifest,
                boundary_dimensions=boundary_dimensions, profile=profile, pipeline=pipeline,
            )
            entries.append(PublishEntry(
                layer_key=layer_key,
                stage="boundary",
                model_identity=identity,
                meta={"response_schema": _BOUNDARY_RESPONSE_SCHEMA, "prompt_version": SEGMENTATION_PROMPT_VERSION},
                payload=json.dumps(pair, ensure_ascii=False, sort_keys=True).encode("utf-8"),
            ))
        if not entries:
            return
        self._stage_cache_client(build_id).publish("boundary", entries)


    def _boundary_call(
        self, session: SegmentationSession, request: dict[str, Any], prompt: str, *,
        response_model: type[Any], max_tokens: int, schema_name: str, build_id: str,
    ) -> dict[str, Any]:
        """Ask one boundary question through the corpus_segmentation pipeline, one provider role per stage."""

        def invoke(role: str, attempts: int, escalated: bool) -> dict[str, Any]:
            if role not in _provider_roles(request):
                raise LookupError("No review provider is configured for this build.")
            return self._chat_json(
                request, prompt, response_model=response_model, max_tokens=max_tokens,
                schema_name=schema_name, attempts=attempts, build_id=build_id,
                roles=(role,), escalated=escalated,
            )

        return session.run(invoke, response_contract=schema_name, providers=_provider_roles(request))


    def _segment_candidate_batch(
        self,
        batch: list[dict[str, Any]],
        blocks: list[dict[str, Any]],
        manifest: dict[str, Any],
        request: dict[str, Any],
        build_id: str,
        *,
        session: SegmentationSession,
        boundary_dimensions: tuple[str, ...] | None = None,
    ) -> tuple[dict[str, dict[str, Any]], str | None]:
        """Adjudicate a small set of already-filtered transitions in one call.

        The schema is intentionally binary. If the model cannot support SPLIT,
        returns malformed output, omits an item, or attempts an `uncertain` value,
        the transition deterministically remains KEEP.
        """
        if boundary_dimensions is None:
            # Direct callers (including prompt characterization and pipeline parity
            # tests) do not necessarily have a persisted build. The active profile
            # still owns the semantics; build orchestration passes its resolved
            # profile dimensions explicitly below.
            from .corpus_models import CORPUS_PROFILES, PROFILE_VERSION

            boundary_dimensions = segmentation_dimensions_for_profile(
                CORPUS_PROFILES[PROFILE_VERSION]
            )
        dimension_phrase = _boundary_dimension_prompt_phrase(boundary_dimensions)
        items=[]
        for c in batch:
            i=int(c["index"])
            left,right=blocks[i],blocks[i+1]
            left_language = str(
                left.get("thread_language") or manifest.get("language") or ""
            ).strip()
            right_language = str(
                right.get("thread_language") or manifest.get("language") or ""
            ).strip()
            items.append(
                f"TRANSITION {left['block_id']} -> {right['block_id']}\n"
                f"Signals: {', '.join(c.get('signals') or [])}\n"
                f"Language context: left={left_language or 'unknown'}, "
                f"right={right_language or 'unknown'}\n"
                f"LEFT:\n{str(left.get('text') or '')[-3200:]}\nRIGHT:\n{str(right.get('text') or '')[:3200]}"
            )
        context = _manifest_prompt_context(manifest)
        prompt=f"""You are a conservative semantic-boundary adjudicator for an auditable scholarly corpus.
Python has already filtered out ordinary prose and protected attribution-sensitive seams. For each listed transition choose SPLIT only when the right block clearly begins a new coherent discourse/argument unit because of a meaningful change in {dimension_phrase}. Otherwise choose KEEP. Page changes and text length are never evidence. When in doubt, KEEP.

Document context: {json.dumps(context, ensure_ascii=False)}
When document_author is present, use it only as source-document authorship context. Do not assume it is the speaker or position holder, and do not invent an author or work when the document context does not supply one.

{"\n\n---\n\n".join(items)}

Return one compact decision per transition using its exact left-hand block ID in `after`. Do not return prose or source text."""
        limits=_stage_limits(request)
        try:
            result=self._boundary_call(session,request,prompt,response_model=BoundaryBatchResponseModel,max_tokens=min(limits["segmentation_num_predict"],1400),schema_name=_BOUNDARY_RESPONSE_SCHEMA,build_id=build_id)
        except InterruptedError:
            raise
        except Exception as exc:
            return {},str(exc)
        valid_ids={str(c.get("after_block_id") or "") for c in batch}
        out={}
        for item in result.get("decisions") or []:
            after=str(item.get("after") or "")
            if after not in valid_ids:
                continue
            out[after]={
                "after_block_id":after,
                "decision":str(item.get("decision") or "keep"),
                "confidence":max(0.0,min(1.0,float(item.get("confidence") or 0))),
                "changes":list(item.get("changes") or []),
                "source":"local_batch_classifier",
            }
        return out,None


    def _boundary_editorial_examples(self, build_id: str, limit: int = 3) -> list[dict[str, Any]]:
        checkpoint = self.repo.load_checkpoint(build_id, "boundary_editorial_memory", {})
        if not isinstance(checkpoint, dict):
            return []
        examples = checkpoint.get("examples") if isinstance(checkpoint.get("examples"), list) else []
        return [dict(item) for item in examples[-max(0, limit):] if isinstance(item, dict)]


    def _record_boundary_editorial_example(
        self,
        build_id: str,
        *,
        left: dict[str, Any],
        right: dict[str, Any],
        action: str,
        transaction_id: str,
    ) -> None:
        checkpoint = self.repo.load_checkpoint(build_id, "boundary_editorial_memory", {})
        if not isinstance(checkpoint, dict):
            checkpoint = {}
        examples = list(checkpoint.get("examples") or [])
        examples.append({
            "at": iso_now(),
            "action": action,
            "transaction_id": transaction_id,
            "left_record_id": left.get("record_id"),
            "right_record_id": right.get("record_id"),
            "left_excerpt": str(left.get("text") or "")[-900:],
            "right_excerpt": str(right.get("text") or "")[:900],
            "source": "human_confirmed_boundary",
        })
        self.repo.save_checkpoint(build_id, "boundary_editorial_memory", {"examples": examples[-40:]})


    def _adjudicate_record_boundary_pair(
        self,
        left: dict[str, Any],
        right: dict[str, Any],
        manifest: dict[str, Any],
        request: dict[str, Any],
        build_id: str,
        *,
        session: SegmentationSession | None = None,
    ) -> dict[str, Any]:
        """Second-reader verdict on one record seam. Without ``session`` (a reviewer's request) the call gets its own trace."""
        left_ids = [str(value) for value in (left.get("source_block_ids") or []) if value]
        right_ids = [str(value) for value in (right.get("source_block_ids") or []) if value]
        if not left_ids or not right_ids:
            return {
                "decision": "uncertain", "confidence": 0.0,
                "reason": "The adjacent records do not expose source-block boundaries for adjudication.",
                "source": "llm_boundary_audit",
            }
        current_after = left_ids[-1]
        boundary_id = f"{left.get('record_id')}->{right.get('record_id')}"
        candidates = _boundary_audit_candidates(left, right)
        examples = self._boundary_editorial_examples(build_id, 3)
        examples_text = ""
        if examples:
            rendered=[]
            for example in examples:
                rendered.append(
                    f"HUMAN-CONFIRMED EXAMPLE ({example.get('action','boundary edit')}):\n"
                    f"LEFT END: {str(example.get('left_excerpt') or '')[-700:]}\n"
                    f"RIGHT START: {str(example.get('right_excerpt') or '')[:700]}"
                )
            examples_text = "\n\nRelevant editorial examples from this build:\n" + "\n---\n".join(rendered)
        context = _manifest_prompt_context(manifest)
        prompt = f"""You are the second-reader boundary adjudicator for an auditable scholarly corpus.
A deterministic segmentation system has already created two adjacent records. Decide whether the current boundary is semantically coherent.

Use KEEP when the left record ends a coherent discourse unit and the right record begins another.
Use MOVE_EARLIER only when material at the end of the left record clearly belongs with the right record.
Use MOVE_LATER only when material at the start of the right record clearly belongs with the left record.
Use UNCERTAIN when the evidence is genuinely ambiguous.

Strong signals include sentence/paragraph continuation, unfinished quotation framing, speaker or position-holder continuation, a heading stranded with the wrong unit, or an argumentative move that is visibly cut in half. Page boundaries and record length are never semantic evidence. Never rewrite, summarize, or invent text. If recommending a move, choose `suggested_after_block_id` only from the allowed seam IDs.

Document context: {json.dumps(context, ensure_ascii=False)}
When document_author is present, use it only as source-document authorship context. Do not assume it is the speaker or position holder, and do not invent an author or work when the document context does not supply one.
Boundary id: {boundary_id}
Current seam after block: {current_after}
Allowed seam IDs: {json.dumps(candidates, ensure_ascii=False)}

LEFT RECORD END:
{str(left.get('text') or '')[-4200:]}

RIGHT RECORD START:
{str(right.get('text') or '')[:4200]}
{examples_text}

Return one decision for the exact boundary id. `signals` should contain compact labels such as sentence_continuation, quotation_continuation, heading_attachment, attribution_continuation, argumentative_transition, or coherent_boundary."""
        limits = _stage_limits(request)
        opened: SegmentationSession | None = None
        try:
            if session is None:
                session = opened = (
                    SegmentationSession.open(request)
                    if request.get("_pipeline_bindings")
                    else SegmentationSession.open()
                )
            result = self._boundary_call(
                session, request, prompt, response_model=BoundaryAuditResponseModel,
                max_tokens=min(int(limits.get("reconciliation_num_predict") or 1000), 1200),
                schema_name="derridai_boundary_second_reader_v1", build_id=build_id,
            )
        except InterruptedError:
            if opened is not None:
                opened.finish(cancelled=True)
            raise
        except Exception as exc:
            if opened is not None:
                opened.finish()
            return {
                "boundary_id": boundary_id, "decision": "uncertain", "confidence": 0.0,
                "reason": f"Boundary second-reader call failed: {exc}",
                "source": "llm_boundary_audit", "error": str(exc),
                **({"pipeline": session.identity()} if session is not None else {}),
            }
        if opened is not None:
            opened.finish()
        pipeline = session.identity()
        item = next((row for row in (result.get("decisions") or []) if str(row.get("boundary_id") or "") == boundary_id), None)
        if not isinstance(item, dict):
            return {
                "boundary_id": boundary_id, "decision": "uncertain", "confidence": 0.0,
                "reason": "The boundary second reader returned no usable decision.",
                "source": "llm_boundary_audit", "pipeline": pipeline,
            }
        decision = str(item.get("decision") or "uncertain")
        suggested = str(item.get("suggested_after_block_id") or "").strip() or None
        if decision == "move_earlier":
            valid = [value for value in candidates if value in left_ids and value != current_after]
            if suggested not in valid:
                decision, suggested = "uncertain", None
        elif decision == "move_later":
            valid = [value for value in candidates if value in right_ids[:-1] or value in right_ids[:2]]
            if suggested not in valid:
                decision, suggested = "uncertain", None
        else:
            suggested = current_after if decision == "keep" else None
        return {
            "boundary_id": boundary_id,
            "left_record_id": left.get("record_id"),
            "right_record_id": right.get("record_id"),
            "decision": decision,
            "suggested_after_block_id": suggested,
            "current_after_block_id": current_after,
            "confidence": max(0.0, min(1.0, float(item.get("confidence") or 0.0))),
            "signals": list(item.get("signals") or []),
            "reason": str(item.get("reason") or "").strip(),
            "source": "llm_boundary_audit",
            "editorial_examples_used": len(examples),
            "adjudicated_at": iso_now(),
            "pipeline": pipeline,
        }


    def _audit_suspicious_record_boundaries(
        self, records: list[dict[str, Any]], manifest: dict[str, Any], request: dict[str, Any], build_id: str,
    ) -> dict[str, int]:
        threshold = float(self._profile_for(build_id).get("min_boundary_confidence") or 0.72)
        pairs=[]
        for index, (left, right) in enumerate(zip(records, records[1:])):
            left_flags = list(left.get("boundary_quality_issues") or [])
            right_flags = list(right.get("boundary_quality_issues") or [])
            heuristic = any(str(item.get("code") or "") == "boundary_suspect" and str(item.get("edge") or "") == "end" for item in left_flags) or any(str(item.get("code") or "") == "boundary_suspect" and str(item.get("edge") or "") == "start" for item in right_flags)
            unresolved = bool(left.get("boundary_review_after") or right.get("boundary_review_before"))
            if heuristic or unresolved:
                pairs.append((index, left, right))
        # This is a second-reader pass, not another book-scale segmentation pass.
        # Keep it bounded even on pathologically noisy extraction.
        pairs = pairs[:24]
        metrics = {"audited": 0, "keep": 0, "move": 0, "uncertain": 0, "failed": 0}
        decisions=[]
        session: SegmentationSession | None = None
        if pairs:
            try:
                session = (
                    SegmentationSession.open(request)
                    if request.get("_pipeline_bindings")
                    else SegmentationSession.open()
                )
            except RuntimeError:
                session = None

        def ask(pair: tuple[int, dict[str, Any], dict[str, Any]]) -> dict[str, Any]:
            _, left, right = pair
            # Inference reads immutable snapshots. Authoritative Record topology is
            # mutated only below, in source order, after every concurrent call settles.
            return self._adjudicate_record_boundary_pair(
                copy.deepcopy(left),
                copy.deepcopy(right),
                manifest,
                request,
                build_id,
                session=session,
            )

        try:
            if self._cancelled(build_id):
                raise InterruptedError("Corpus build cancelled")
            workers = min(
                len(pairs),
                provider_limit(request.get("max_concurrent_requests"), default=1, maximum=64),
            ) if pairs else 0
            if session is not None and workers > 1:
                with ThreadPoolExecutor(
                    max_workers=workers,
                    thread_name_prefix="pdf-corpus-boundary-audit",
                ) as pool:
                    futures = [pool.submit(ask, pair) for pair in pairs]
                    ordered_decisions = [future.result() for future in futures]
            else:
                ordered_decisions = [ask(pair) for pair in pairs]

            for (_, left, right), decision in zip(pairs, ordered_decisions):
                if self._cancelled(build_id):
                    raise InterruptedError("Corpus build cancelled")
                decisions.append(decision)
                metrics["audited"] += 1
                choice = str(decision.get("decision") or "uncertain")
                if decision.get("error"):
                    metrics["failed"] += 1
                if choice == "keep":
                    metrics["keep"] += 1
                elif choice in {"move_earlier", "move_later"}:
                    metrics["move"] += 1
                else:
                    metrics["uncertain"] += 1
                _apply_boundary_adjudication_to_records(left, right, decision, threshold=threshold)
        except InterruptedError:
            if session is not None:
                session.finish(cancelled=True)
            raise
        if session is not None:
            session.finish()
        self.repo.save_checkpoint(build_id, "boundary_second_reader", {"decisions": decisions, "metrics": metrics, "completed_at": iso_now()})
        return metrics

    def _segment(self, blocks: list[dict[str, Any]], manifest: dict[str, Any], request: dict[str, Any], build_id: str) -> list[dict[str, Any]]:
        """Build topology with deterministic-first routing and bounded LLM work.

        Human review is no longer an output of ordinary model uncertainty. The
        builder owns the topology: protected/weak seams KEEP, obvious structural
        seams SPLIT, and only a budgeted ambiguous subset reaches the LLM. The
        binary classifier's omission/failure/low confidence also means KEEP.
        """
        profile=self._profile_for(build_id)
        language = str(
            manifest.get("language")
            or manifest.get("document_language")
            or ""
        ).strip() or None
        threshold=float(profile.get("min_boundary_confidence") or 0.72)
        sizing_policy=_record_sizing_policy(request,profile)
        index_by_id={str(block.get("block_id") or ""):i for i,block in enumerate(blocks)}
        candidates=(
            _deterministic_boundary_candidates(blocks,profile,language)
            if language
            else _deterministic_boundary_candidates(blocks,profile)
        )
        state=self.repo.load_checkpoint(build_id,"local_boundary_state",{})
        if not isinstance(state,dict): state={}
        decisions=state.get("decisions") if isinstance(state.get("decisions"),dict) else {}

        accepted=[]
        boundary_reviews=[]
        llm_candidates=[]
        deterministic_split_count=0
        deterministic_keep_count=0
        for candidate in candidates:
            route=_candidate_route(candidate,profile)
            if route=="split":
                accepted.append({**candidate,"decision":"split","confidence":1.0,"changes":[],"source":"deterministic_structural_split"})
                deterministic_split_count+=1
            elif route=="keep":
                deterministic_keep_count+=1
            else:
                llm_candidates.append(candidate)

        import math
        max_adjudications=min(16,max(4,int(math.ceil(max(1,len(blocks))*float(profile.get("max_llm_boundary_calls_per_100_atoms") or 6)/100.0))))
        llm_candidates=sorted(llm_candidates,key=lambda c:float(c.get("candidate_score") or 0),reverse=True)
        budget_skipped=max(0,len(llm_candidates)-max_adjudications)
        llm_candidates=llm_candidates[:max_adjudications]
        batch_size=max(1,min(12,int(profile.get("boundary_batch_size") or 6)))
        llm_split_count=0
        llm_keep_count=budget_skipped
        batch_call_count=0
        classifier_failures=0
        omitted_transitions=0

        # Reuse only provenance-compatible local decisions. The fingerprint binds
        # the prompt version, evidence text, model, and relevant generation knobs.
        # Failed, omitted, pipeline-mismatched, and unverifiable decisions (the
        # pipeline is unresolvable on this pass, so no equivalence can be
        # established) are never reused: they join the pending set on this pass
        # (subject to the budget below).
        current_pipeline=_stable_pipeline_identity(request)
        boundary_dimensions=segmentation_dimensions_for_profile(profile)
        pending=[]
        for candidate in llm_candidates:
            i=int(candidate["index"])
            left,right=blocks[i],blocks[i+1]
            bid=str(candidate["after_block_id"])
            fingerprint=self._boundary_cache_fingerprint(
                left,right,request,manifest=manifest
            )
            cached=decisions.get(bid)
            if _boundary_decision_reusable(cached,fingerprint,current_pipeline):
                pair=cached["pair"]
                if pair.get("decision")=="split" and float(pair.get("confidence") or 0)>=threshold:
                    accepted.append({**candidate,**pair,"source":"cached_local_classifier"}); llm_split_count+=1
                else: llm_keep_count+=1
                continue
            # Cross-build layer consult (I6). When this pass cannot resolve
            # the pipeline, no equivalence can be established, so the layer
            # is never consulted against an unverifiable certification: the
            # transition joins pending and becomes its visible failure below.
            if current_pipeline is not None:
                layer_pair=self._consult_boundary_layer(
                    candidate,left,right,request,manifest,
                    boundary_dimensions=boundary_dimensions,profile=profile,
                    pipeline=current_pipeline,build_id=build_id,
                )
                if layer_pair is not None:
                    # A layer hit installs through the same acceptance path as
                    # a cached local decision (split only at or above the
                    # confidence threshold), with a distinct source marker so
                    # the two reuse sources stay distinguishable. Layer hits
                    # are NOT written into the build-local checkpoint: the
                    # checkpoint binds this build's own resume semantics, and
                    # the layer is the cross-build source.
                    if layer_pair.get("decision")=="split" and float(layer_pair.get("confidence") or 0)>=threshold:
                        accepted.append({**candidate,**layer_pair,"source":"cross_build_layer_classifier"}); llm_split_count+=1
                    else: llm_keep_count+=1
                    continue
            pending.append((candidate,fingerprint))

        completed=len(llm_candidates)-len(pending)
        # One pipeline trace for the pass's batch calls. Without a resolvable pipeline no
        # boundary question is asked: the ambiguous transitions stay KEEP, are counted as
        # classifier failures, and are not cached, so a later run asks them again.
        session: SegmentationSession | None = None
        if pending:
            try:
                session=(
                    SegmentationSession.open(request)
                    if request.get("_pipeline_bindings")
                    else SegmentationSession.open()
                )
            except RuntimeError as exc:
                classifier_failures+=len(pending); llm_keep_count+=len(pending)
                self._increment_metric(build_id,"local_boundary_classifier_failures",len(pending))
                self._append_warning(build_id,f"{exc} {len(pending)} ambiguous boundary transition(s) were kept without a model call.")
                pending=[]
        try:
            chunks = [
                pending[offset:offset + batch_size]
                for offset in range(0, len(pending), batch_size)
            ]

            def run_chunk(chunk: list[tuple[dict[str, Any], str]]) -> tuple[dict[str, dict[str, Any]], str | None]:
                if self._cancelled(build_id):
                    raise InterruptedError("Corpus build cancelled")
                batch = [item[0] for item in chunk]
                results, failure = self._segment_candidate_batch(
                    batch,
                    blocks,
                    manifest,
                    request,
                    build_id,
                    session=session,
                    boundary_dimensions=boundary_dimensions,
                )
                # Commit on arrival: this chunk's decisions become durable as soon
                # as its call completes, not after every chunk has been collected.
                # A crash mid-pass therefore loses only in-flight work; every
                # durably committed result is never repeated. The repository lock
                # spans mutation AND serialization of the shared decisions dict,
                # so two workers completing concurrently cannot interleave one's
                # dict mutation with the other's serialization.
                entries = _boundary_chunk_entries(
                    chunk, results, failure, session.identity() if session is not None else {}
                )

                def commit() -> dict[str, Any]:
                    decisions.update(entries)
                    return {"decisions": decisions}

                self.repo.commit_checkpoint(build_id, "local_boundary_state", commit)
                # Publish on arrival: this chunk's model adjudications become
                # cross-build layers once they are durable locally. Only
                # genuine model answers publish — a failed call and an omitted
                # transition's deterministic KEEP fallback are never layers
                # (the discipline lives in _publish_boundary_layer). A
                # publication failure degrades to a visible skip inside the
                # client; it never fails the chunk or the build.
                self._publish_boundary_layer(
                    chunk,results,failure,blocks,request,manifest,
                    boundary_dimensions=boundary_dimensions,profile=profile,
                    pipeline=current_pipeline,build_id=build_id,
                )
                return results, failure

            workers = min(
                len(chunks),
                provider_limit(request.get("max_concurrent_requests"), default=1, maximum=64),
            ) if chunks else 0
            if session is not None and workers > 1:
                with ThreadPoolExecutor(
                    max_workers=workers,
                    thread_name_prefix="pdf-corpus-boundary-batch",
                ) as pool:
                    futures = [pool.submit(run_chunk, chunk) for chunk in chunks]
                    chunk_results = [future.result() for future in futures]
            else:
                chunk_results = [run_chunk(chunk) for chunk in chunks]

            # Provider completion order is intentionally ignored for topology:
            # decisions were committed durably as each chunk completed, above,
            # and this loop only applies them. Out-of-order completion changes
            # what became durable first, never the order in which records are
            # constructed.
            for chunk, (results, failure) in zip(chunks, chunk_results):
                batch = [item[0] for item in chunk]
                batch_call_count += 1
                if failure:
                    classifier_failures += len(batch)
                    self._increment_metric(build_id, "local_boundary_classifier_failures", len(batch))
                else:
                    omitted = sum(1 for item in batch if str(item.get("after_block_id") or "") not in results)
                    if omitted:
                        # An omission was silent until now: a successful batch
                        # that skipped a transition left a deterministic KEEP
                        # with no signal. Counted like a failure so the contract
                        # miss stays visible (CORE-ID-014).
                        omitted_transitions += omitted
                        self._increment_metric(build_id, "local_boundary_classifier_omissions", omitted)
                for candidate in batch:
                    bid = str(candidate["after_block_id"])
                    pair = results.get(bid) or {
                        "after_block_id": bid,
                        "decision": "keep",
                        "confidence": 0.0,
                        "changes": [],
                        "source": _OMISSION_SOURCE,
                    }
                    if pair.get("decision") == "split" and float(pair.get("confidence") or 0) >= threshold:
                        accepted.append({**candidate, **pair, "source": "local_batch_classifier"})
                        llm_split_count += 1
                    else:
                        llm_keep_count += 1
                completed += len(chunk)
                self._update(
                    build_id,
                    stage="segmenting",
                    progress=0.12 + 0.23 * (completed / max(1, len(llm_candidates))),
                    boundary_candidates_completed=min(
                        len(candidates),
                        deterministic_split_count + deterministic_keep_count + completed,
                    ),
                    boundary_candidate_count=len(candidates),
                )
        except InterruptedError:
            if session is not None:
                session.finish(cancelled=True)
            raise
        if session is not None: session.finish()

        def grouped(boundaries:list[dict[str,Any]])->list[list[dict[str,Any]]]:
            split_ids={str(item.get("after_block_id") or "") for item in boundaries}
            out=[]; current=[]
            for block in blocks:
                current.append(block)
                if str(block.get("block_id") or "") in split_ids:
                    out.append(current); current=[]
            if current: out.append(current)
            return out

        # Semantic topology is now normalized deterministically toward the soft
        # retrieval-size policy. Existing semantic boundaries are preserved; new
        # size-optimized boundaries record that they are retrieval boundaries, not
        # claims that the argument itself ends there.
        accepted, normalization_reviews, normalization_metrics = _normalize_topology(
            blocks, accepted, sizing_policy, language
        )
        boundary_reviews.extend(normalization_reviews)
        provisional=[item for item in accepted if item.get("boundary_kind") in {"retrieval_size_optimized","absolute_size_safety"}]
        accepted.sort(key=lambda item:index_by_id.get(str(item.get("after_block_id") or ""),10**9))
        review_map={(str(i.get("after_block_id") or ""),str(i.get("next_block_id") or ""),str(i.get("kind") or "")):i for i in boundary_reviews}
        boundary_reviews=list(review_map.values())

        # The end-of-pass summary is a build.json read-modify-write, and an HTTP
        # cancel/pause/provider-switch during segmentation is a designed concurrent
        # operation: an unlocked snapshot could clobber the concurrent writer's
        # durable flags — or be clobbered by it — the same stale-snapshot class the
        # operation methods serialize. Hold the same manager+repository double lock
        # as _update across read-mutate-write. The language profile is pure string
        # work, computed outside the lock to keep the critical section to the write.
        language_profile=profile_metadata(
            language,
            "\n".join(str(block.get("text") or "") for block in blocks[:8]),
        )
        with self._lock, self.repo._lock:
            build=self.repo.get_build(build_id)
            build.update({
                "segmentation_blocked":False,
                "segmentation_unresolved_regions":boundary_reviews[:500],
                "segmentation_boundary_reviews":boundary_reviews[:500],
                "boundary_review_count":len(boundary_reviews),
                "segmentation_failed_windows":0,"segmentation_total_windows":0,"segmentation_recovered_windows":0,
                "segmentation_degraded":bool(boundary_reviews),
                "boundary_candidate_count":len(candidates),"boundary_count":len(accepted),
                "provisional_boundary_count":len(provisional),
                "size_optimized_boundary_count":int(normalization_metrics.get("size_optimized_splits") or 0),
                "absolute_safety_boundary_count":int(normalization_metrics.get("absolute_safety_splits") or 0),
                "long_exception_record_count":int(normalization_metrics.get("long_exception_records") or 0),
                "record_sizing_policy":sizing_policy,
                "segmentation_language_profile":language_profile,
                "boundary_deterministic_split_count":deterministic_split_count,
                "boundary_deterministic_keep_count":deterministic_keep_count,
                "boundary_llm_adjudication_count":len(llm_candidates),
                "boundary_llm_batch_call_count":batch_call_count,
                "boundary_llm_split_count":llm_split_count,
                "boundary_llm_keep_count":llm_keep_count,
                "boundary_budget_skipped_count":budget_skipped,
                "boundary_classifier_failure_count":classifier_failures,
                "boundary_classifier_omission_count":omitted_transitions,
            })
            self.repo.save_build(build)
        self.repo.save_checkpoint(build_id,"boundaries_partial",accepted)
        if boundary_reviews:
            self._append_warning(build_id,f"Corpus topology contains {len(boundary_reviews)} demonstrated provenance hazard(s) requiring boundary review. Ordinary uncertainty has already resolved conservatively to KEEP.")
        self._update(build_id,stage="reconciling",progress=0.40)
        return accepted

