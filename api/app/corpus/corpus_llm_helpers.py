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

"""Pure LLM request/response helpers: generation options, budgets, JSON repair, transport errors,
and touch-up output sanitization.

Deterministic parsing and validation around a corpus-build LLM call, independent of any
particular provider session or build state. Moved verbatim out of PdfCorpusBuildManager
(extracted during the 0.70 decomposition); the stateful methods that call these (_chat_json, _segment, etc.) stay
on the manager.
"""

from __future__ import annotations

import re
from typing import Any

import httpx
from pydantic import ValidationError

from .. import provider_engines
from ..llm_failures import FailureDisposition, combine_failure_dispositions
from ..models import OllamaTouchupOptions
from ..structured_json import parse_json_object


class StructuredOutputError(ValueError):
    """Every provider role failed to return a validated structured answer.

    Human-readable ``failures`` remain available for administrator diagnostics.
    ``failure_details`` carries only stable operational facts so graph execution
    and recovery policy never need to parse those rendered messages.
    """

    def __init__(
        self,
        message: str,
        *,
        failures: list[str],
        timed_out: bool = False,
        truncated: bool = False,
        failure_details: list[FailureDisposition] | None = None,
    ) -> None:
        super().__init__(message)
        self.failures = failures
        self.timed_out = timed_out
        self.truncated = truncated
        self.failure_details = list(failure_details or [])
        disposition = combine_failure_dispositions(self.failure_details)
        self.failure_disposition = disposition
        self.failure_code = disposition.code
        self.failure_class = disposition.failure_class
        self.retryable = disposition.retryable
        self.retry_after_seconds = disposition.retry_after_seconds
        self.capability_mismatch = disposition.capability_mismatch


_TRANSPORT_MARKERS = (
    "disconnected", "connection reset", "connection refused", "connection aborted", "broken pipe", "errno 97", "errno 104",
    "errno 111", "temporarily unavailable", "remote end closed", "eof occurred",
)


def _generation_options(request: dict[str, Any]) -> OllamaTouchupOptions:
    generation = request.get("generation")
    if isinstance(generation, OllamaTouchupOptions):
        return generation
    if isinstance(generation, dict):
        return OllamaTouchupOptions.model_validate(generation)
    return OllamaTouchupOptions()


def _context_window(request: dict[str, Any]) -> int | None:
    try:
        value = _generation_options(request).num_ctx
        return int(value) if value else None
    except (TypeError, ValueError, ValidationError):
        return None


def _validate_execution_budget(request: dict[str, Any]) -> None:
    """Reject an explicitly impossible segmentation context before work starts.

    Context size is a model execution constraint, never a record-boundary rule.
    Unknown remote-provider context limits are allowed; explicit local limits
    must be large enough for the configured source window plus structured
    output and conservative schema/system overhead.
    """
    context = _context_window(request)
    if not context:
        return
    limits = _stage_limits(request)
    required = int(limits["segmentation_window_tokens"]) + int(limits["segmentation_num_predict"]) + 1536
    if context < required:
        raise ValueError(
            f"Corpus build context is too small for the configured segmentation turn: "
            f"num_ctx={context}, approximate minimum={required}. Increase the provider/build context "
            "or reduce the segmentation input/output budgets."
        )


def _is_transport_error(exc: Exception) -> bool:
    """A dropped connection, not a bad answer or a timeout: worth trying again once the server is ready."""
    if isinstance(exc, (httpx.TimeoutException, InterruptedError)):
        return False
    text = f"{type(exc).__name__} {exc}".casefold()
    if "timeout" in text or "timed out" in text:
        return False
    return isinstance(exc, (httpx.TransportError, ConnectionError, OSError)) or any(marker in text for marker in _TRANSPORT_MARKERS)


def _llm_config(request: dict[str, Any]) -> tuple[str, str, str | None, str | None, OllamaTouchupOptions | None]:
    provider = str(request.get("provider") or "ollama")
    model = provider_engines.default_model(provider, request.get("model"))
    generation = request.get("generation")
    if isinstance(generation, dict):
        generation = OllamaTouchupOptions.model_validate(generation)
    return provider, model, request.get("base_url"), request.get("api_key"), generation


def _provider_roles(request: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """Provider/model identity of each provider role the request configures."""
    roles = {"primary": _llm_config(request)[:2]}
    reviewer = request.get("_review_provider")
    if isinstance(reviewer, dict) and reviewer:
        roles["review"] = _llm_config(reviewer)[:2]
    return roles


def provider_role_blocks(request: dict[str, Any]) -> dict[str, Any]:
    """The resolved per-role provider blocks a structured corpus stage runs through.

    Every corpus stage-cache key that can escalate to a review role (boundary,
    document manifest, metadata families) binds these blocks so all of them
    share one computation identity: for every configured role — the primary
    request and, when set, the review escalation — the provider, model,
    normalized base URL, provider profile id, model-version label, and the
    full generation-options dump. The generation dump is not optional
    decoration: the execution path runs each role's own generation settings
    (``_chat_json`` passes the whole role configuration through), so two
    builds whose review roles differ only in decoding parameters compute
    under different responder settings and must not share a layer. No
    credential is included (the secret is discarded here).
    """
    providers: dict[str, Any] = {}
    roles = {"primary": request}
    reviewer = request.get("_review_provider")
    if isinstance(reviewer, dict) and reviewer:
        roles["review"] = reviewer
    for role, configuration in roles.items():
        provider, model, base_url, _secret, generation = _llm_config(configuration)
        providers[role] = {
            "provider": provider, "model": model,
            "base_url": provider_engines.default_base_url(provider, base_url).rstrip("/"),
            "provider_profile_id": configuration.get("provider_profile_id"),
            "model_version": configuration.get("model_version"),
            "generation": generation.model_dump(mode="json") if generation is not None else None,
        }
    return providers


def _parse_json_robust(raw: str) -> dict[str, Any]:
    """Parse one model JSON object through the shared repair-first policy.

    Syntax-level defects are repaired locally before the caller spends another
    model turn. Structurally incomplete or token-limited output raises a
    StructuredJsonTruncatedError instead of being repaired into apparently
    complete data.
    """
    return parse_json_object(raw)


def _stage_limits(request: dict[str, Any]) -> dict[str, int]:
    defaults = {
        "manifest_num_predict": 1800,
        "segmentation_num_predict": 1200,
        "reconciliation_num_predict": 1000,
        "discourse_num_predict": 1600,
        "quotation_num_predict": 1500,
        "indexing_num_predict": 1200,
        "segmentation_window_tokens": 5000,
    }
    supplied = request.get("stage_limits")
    if hasattr(supplied, "model_dump"):
        supplied = supplied.model_dump()
    if isinstance(supplied, dict):
        for key, default in list(defaults.items()):
            try:
                value = int(supplied.get(key, default))
            except (TypeError, ValueError):
                value = default
            if key == "segmentation_window_tokens":
                defaults[key] = max(1024, min(24000, value))
            else:
                defaults[key] = max(256, min(8192, value))
    return defaults


def _stage_timeouts(request: dict[str, Any]) -> dict[str, int]:
    """Per-call read deadlines for long-running corpus LLM stages.

    These are deliberately much shorter than the provider-wide emergency
    network ceiling so one unhealthy generation cannot monopolize a corpus
    worker indefinitely. Values remain configurable per build.
    """
    defaults = {
        "manifest": 300, "segmentation": 300, "reconciliation": 240,
        "discourse": 240, "quotation": 240, "indexing": 180,
    }
    supplied = request.get("stage_timeouts")
    if isinstance(supplied, dict):
        for key, default in list(defaults.items()):
            try:
                value = int(supplied.get(key, default))
            except (TypeError, ValueError):
                value = default
            defaults[key] = max(30, min(1800, value))
    return defaults


# Text-touch-up output sanitization: strip model-added wrappers.
_PROMPT_TAG_RE = re.compile(r"</?\s*SOURCE[_ ]?TEXT\s*/?\s*>", re.I)
_EDGE_TAG_RE = re.compile(r"^\s*(</?\s*[A-Za-z_][\w-]{0,30}\s*/?\s*>)\s*|\s*(</?\s*[A-Za-z_][\w-]{0,30}\s*/?\s*>)\s*$")
_EDGE_LABEL_RE = re.compile(r"^\s*(?:\[?\s*(?:SOURCE[_ ]TEXT|TOUCHED[- _]?UP(?: TEXT)?|CORRECTED(?: TEXT)?|OUTPUT|RESULT)\s*\]?\s*:)\s*", re.I)


def _strip_added_markup(proposed: str, source: str) -> str:
    """Trim tags and labels a model echoed from the prompt around its answer.

    The test is the one a person would use: material at the very start or end of the answer that is not at the
    start or end of the source was added by the model. So a tag or label is removed only when the source does not
    itself begin or end with it; a real "<b>" in the text is kept.
    """
    value = proposed
    # The prompt's own delimiter is never text, wherever the model put it (a small model may even write it self-closing).
    if not _PROMPT_TAG_RE.search(source):
        value = _PROMPT_TAG_RE.sub("", value)
    for _ in range(6):  # a tag, then a label, then another tag: peel until nothing more is added
        before = value
        label = _EDGE_LABEL_RE.match(value)
        if label and not source.lstrip().lower().startswith(label.group(0).strip().lower()):
            value = value[label.end():]
        for match in (_EDGE_TAG_RE.search(value),):
            if not match:
                continue
            tag = (match.group(1) or match.group(2) or "").strip()
            at_start = bool(match.group(1))
            if tag and not (source.lstrip().startswith(tag) if at_start else source.rstrip().endswith(tag)):
                value = value[match.end():] if at_start else value[: match.start()]
        value = value.strip()
        if value == before:
            break
    return value


def _sanitize_touchup_output(proposed: str, source: str) -> str:
    """Remove model-added outer wrappers without touching source punctuation."""
    value = _strip_added_markup(str(proposed or "").strip(), str(source or "").strip())
    source_value = str(source or "").strip()
    lines = value.splitlines()
    source_lines = source_value.splitlines()
    if len(lines) >= 3:
        first, last = lines[0].strip(), lines[-1].strip()
        source_first = source_lines[0].strip() if source_lines else ""
        source_last = source_lines[-1].strip() if source_lines else ""
        if first == "---" and last == "---" and not (source_first == "---" and source_last == "---"):
            value = "\n".join(lines[1:-1]).strip()
            lines = value.splitlines()
        if len(lines) >= 3 and lines[0].strip().startswith("~~~") and lines[-1].strip() == "~~~":
            if not (source_first.startswith("~~~") and source_last == "~~~"):
                value = "\n".join(lines[1:-1]).strip()
        if len(lines) >= 3 and lines[0].strip().startswith("```") and lines[-1].strip() == "```":
            if not (source_first.startswith("```") and source_last == "```"):
                value = "\n".join(lines[1:-1]).strip()
    return value
