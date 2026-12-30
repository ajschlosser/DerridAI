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

"""Shared plumbing for the corpus router family.

The corpus API surface is split into per-workspace modules (setup,
segmentation, build, metadata, review, semantics, publication, diagnostics)
that the corpus façade composes. Two things are shared by handlers in
several of those modules and live here instead:

- Provider resolution: turning a request's provider profile references into
  the credentials, generation options, and concurrency the build workers use.
  Saved researcher profiles are resolved on the server; browser-inline
  administrator profiles travel on the request. A request value wins over a
  stored one, and secrets are stripped before anything is persisted.
- Build-continuation concurrency: when an operation continues or re-runs
  work on an existing build (manifest confirm/regenerate, metadata retry),
  an omitted ``max_concurrent_requests`` must carry the build's stored value
  instead of the request model's default of one slot.

Dependencies are one-directional: the workspace modules import from here;
nothing here imports from them. The leading underscores mark these names as
internal to the router package — they are not a public API, even though
sibling modules import them.
"""

from __future__ import annotations

from typing import Any

from ..concurrency import provider_limit
from ..corpus.corpus_builder import PdfCorpusBuildManager
from ..models import PdfCorpusRecordRerun
from ..provider_engines import default_concurrency
from ..provider_profile_options import profile_generation_options
from ..system_store import system_store


def _supplied_secret(value: Any) -> str | None:
    """A blank string was not sent. Only a real value should override a stored secret."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _profile_concurrency_cap(profile: dict[str, Any]) -> int:
    """The request concurrency a stored provider profile allows.

    Saved profiles carry their cap; a row that predates the field falls back to
    its engine family's default (Ollama 1, OpenAI-compatible 32), mirroring how
    the profile store normalizes profiles on write.
    """
    return provider_limit(
        profile.get("max_concurrent_requests"),
        default=default_concurrency(profile.get("type")),
        maximum=64,
    )


def _resolve_pdf_corpus_provider(payload: dict[str, Any]) -> dict[str, Any]:
    """Resolve server-owned researcher profiles without rejecting admin profiles.

    Administrator profiles keep the OpenAI key in the browser and send it on the
    request. A published researcher profile keeps its key on the server. A key or
    endpoint on the request wins; a stored value is used only when the request
    omits it. Secrets are stripped before the public build manifest is saved.
    """
    resolved = dict(payload)
    # Experiment conditions travel as flat request keys inside the pipeline.
    experiment = resolved.pop("experiment", None)
    if isinstance(experiment, dict):
        resolved.update({key: value for key, value in experiment.items() if value not in (None, [], "")})
    # Build-level generation overrides are intentionally distinct from the saved
    # profile.  Resolve server-owned credentials/options first, then layer only
    # the explicitly supplied per-build values over the profile defaults.
    generation_override = resolved.get("generation")
    if hasattr(generation_override, "model_dump"):
        generation_override = generation_override.model_dump(exclude_none=True)
    if not isinstance(generation_override, dict):
        generation_override = {}
    direct_review = resolved.pop("review_provider", None)
    if hasattr(direct_review, "model_dump"):
        direct_review = direct_review.model_dump(exclude_none=True)

    requested_model = str(resolved.get("model") or "").strip() or None
    profile_id = str(resolved.get("provider_profile_id") or "").strip()
    if profile_id:
        profile = system_store.researcher_profile(profile_id)
        if profile is not None:
            profile_generation = profile_generation_options(profile) or {}
            profile_generation.update({key: value for key, value in generation_override.items() if value is not None})
            resolved.update({
                "provider": profile.get("type") or resolved.get("provider") or "ollama",
                "model": requested_model or profile.get("model"),
                "base_url": _supplied_secret(resolved.get("base_url")) or profile.get("base_url"),
                "api_key": _supplied_secret(resolved.get("api_key")) or profile.get("api_key"),
                "generation": profile_generation or None,
                "provider_profile_id": profile_id,
            })
            # The profile is the authority on how many requests a background job
            # may run in parallel ("background jobs respect this cap"). An
            # omitted concurrency adopts the profile's value instead of silently
            # starting at one slot; an explicit value above the profile's cap is
            # clamped down to it. Only a server-resolved profile caps anything:
            # browser-inline provider configurations keep the supplied value.
            profile_concurrency = _profile_concurrency_cap(profile)
            resolved["max_concurrent_requests"] = provider_limit(
                resolved.get("max_concurrent_requests"),
                default=profile_concurrency,
                maximum=profile_concurrency,
            )
        elif not (resolved.get("provider") and (resolved.get("model") or resolved.get("base_url"))):
            raise ValueError("The selected LLM provider profile is not available.")

    review_profile_id = str(resolved.get("review_provider_profile_id") or "").strip()
    if review_profile_id:
        review_profile = system_store.researcher_profile(review_profile_id)
        if review_profile is not None:
            supplied = direct_review if isinstance(direct_review, dict) else {}
            resolved["_review_provider"] = {
                "provider": review_profile.get("type") or supplied.get("provider") or "ollama",
                "model": supplied.get("model") or review_profile.get("model"),
                "base_url": _supplied_secret(supplied.get("base_url")) or review_profile.get("base_url"),
                "api_key": _supplied_secret(supplied.get("api_key")) or review_profile.get("api_key"),
                "generation": profile_generation_options(review_profile) or supplied.get("generation") or None,
                "provider_profile_id": review_profile_id,
            }
        elif isinstance(direct_review, dict) and direct_review.get("provider"):
            resolved["_review_provider"] = {**direct_review, "provider_profile_id": review_profile_id}
        else:
            raise ValueError("The selected escalation provider profile is not available.")
    elif isinstance(direct_review, dict) and direct_review.get("provider"):
        resolved["_review_provider"] = direct_review

    return {key: value for key, value in resolved.items() if value is not None}


def _stored_build_concurrency(build_id: str, builds: PdfCorpusBuildManager) -> int | None:
    """The concurrency the saved build contract already carries, if any.

    Builds created before profile adoption may not carry the key at all;
    ``None`` means "nothing stored to preserve", so the resolver's usual
    defaults apply instead. The caller passes the build manager its handler
    already uses, so the lookup reads the same build store as the operation
    that follows.
    """
    build = builds.repo.get_build(build_id)
    request = build.get("request") if isinstance(build.get("request"), dict) else {}
    try:
        return int(request.get("max_concurrent_requests"))
    except (TypeError, ValueError):
        return None


def _resolved_build_operation_payload(
    build_id: str, body: PdfCorpusRecordRerun, builds: PdfCorpusBuildManager
) -> dict[str, Any]:
    """Resolve a build-continuation body, preserving the build's stored concurrency.

    Confirm-manifest, manifest regenerate, and metadata retry continue or re-run
    work on an existing build. The request model's default of 1 must not leak
    into those operations as if the caller had asked for a single slot: when
    the client omits ``max_concurrent_requests``, the stored build value is
    carried into the resolved payload, so the resolver re-caps it against the
    currently resolved profile and the worker sees the effective value. An
    explicit value — including 1 — is honored up to the profile cap like every
    other operation. The endpoints that run their own scoped work (record
    rerun, enrichment rerun, autonomous run, schema preview, text touch-up)
    keep their own conservative default and do not use this helper.

    A provider switch committed between this resolution and the worker's start
    can let the resolved value govern that operation instead of the
    switched-to limit: the worker pins the epoch it started under, and the
    injected value rides along as part of its request. The window is a single
    dispatch and the consequence is bounded — the operation runs at a real
    configured concurrency for the build, never the silent drop to one slot —
    and every later operation resolves against the switched-to state.
    """
    payload = body.model_dump(exclude_none=True)
    if "max_concurrent_requests" not in body.model_fields_set:
        payload.pop("max_concurrent_requests", None)
        stored = _stored_build_concurrency(build_id, builds)
        if stored is not None:
            payload["max_concurrent_requests"] = stored
    return _resolve_pdf_corpus_provider(payload)