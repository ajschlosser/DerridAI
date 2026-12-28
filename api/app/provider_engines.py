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

"""Central provider-engine knowledge for DerridAI's inference paths.

DerridAI talks to two families of inference engine over the wire:

* **Ollama** — its native API (``/api/chat``, ``/api/embed``, ``/api/tags``).
* **OpenAI-compatible** — any server speaking the OpenAI API
  (``/v1/chat/completions``, ``/v1/embeddings``, ``/v1/models``). This family covers
  `Basalt <https://github.com/jesdga95/basalt>`_, vLLM, llama.cpp servers, and remote
  APIs, so a local Basalt server needs no dedicated engine code to drive generation.

The two wire identities — ``"ollama"`` and ``"openai"`` — are a *stable contract*: they
appear in request models, persisted provider profiles, and the frontend, so this module
deliberately does **not** rename them. What it removes is the duplicated
``... if provider == "openai" else <ollama> ...`` knowledge that used to be scattered at
every call site. Engine resolution (default model, default base URL), the accepted
provider set, readiness-probe paths, and default concurrency now live here once, so
feature code asks the registry instead of hard-coding engine specifics.

Adding a further native engine later is a registry entry here plus a transport branch in
:mod:`llm_transport`, not a sweep across every caller.
"""
from __future__ import annotations

from .config import settings

# --- Wire provider identities (stable API / persistence / frontend contract) --------
OLLAMA = "ollama"
OPENAI = "openai"
PROVIDER_TYPES: tuple[str, ...] = (OLLAMA, OPENAI)
DEFAULT_PROVIDER = OLLAMA

# Readiness / model-list probe path per family, used by status and diagnostics.
PROBE_PATHS: dict[str, str] = {
    OLLAMA: "/api/tags",
    OPENAI: "/models",
}


def normalize(provider: object) -> str:
    """Trim/lower-case a wire provider identity, falling back to the default.

    Accepts ``None``/blank/unknown values without raising so callers can normalize
    user- or profile-supplied strings defensively.
    """
    value = str(provider or "").strip().lower()
    return value if value in PROVIDER_TYPES else DEFAULT_PROVIDER


def is_valid(provider: object) -> bool:
    """True when ``provider`` is one of the accepted wire identities."""
    return str(provider or "").strip().lower() in PROVIDER_TYPES


def is_openai_compatible(provider: object) -> bool:
    """True for the OpenAI-compatible family (Basalt, vLLM, llama.cpp, remote APIs)."""
    return normalize(provider) == OPENAI


def default_model(provider: object, requested: object = None) -> str:
    """Resolve the generation model: an explicit request wins, else the engine default."""
    explicit = str(requested or "").strip()
    if explicit:
        return explicit
    return settings.openai_compat_model if is_openai_compatible(provider) else settings.ollama_model


def default_base_url(provider: object, requested: object = None) -> str:
    """Resolve the engine base URL: an explicit request wins, else the configured default.

    Configured defaults are already trimmed of trailing slashes at load time; an explicit
    ``requested`` value is returned as supplied so callers keep their own trailing-slash
    handling.
    """
    explicit = str(requested or "").strip()
    if explicit:
        return explicit
    return settings.openai_compat_base_url if is_openai_compatible(provider) else settings.ollama_base_url


def default_concurrency(provider: object) -> int:
    """Default request concurrency for an engine family.

    A local Ollama server loads one model at a time, so it defaults to a single slot;
    OpenAI-compatible engines may be remote and batched, so they default higher. Saved
    provider profiles refine this per endpoint.
    """
    return 1 if normalize(provider) == OLLAMA else 32


def probe_path(provider: object) -> str:
    """Readiness/model-list probe path for an engine family."""
    return PROBE_PATHS[normalize(provider)]
