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
import functools
import gc
import hashlib
import heapq
import json
import logging
import math
import re
import shutil
import time
import uuid
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import chromadb
import httpx

from . import operation_events
from .chroma_connection import (
    DEFAULT_DATABASE,
    DEFAULT_HTTP_URL,
    DEFAULT_TENANT,
    connection_identity,
    http_client_kwargs,
    normalize_mode,
    parse_http_endpoint,
    public_http_config,
)
from .config import APP_VERSION, settings
from .retrieval_selection import cosine_similarity, distance_to_relevance

logger = logging.getLogger(__name__)

_JSON_PREFIX = "__json__:"


class StoreAlreadyExistsError(ValueError):
    """Raised when strict collection creation collides with an existing name."""


def encode_metadata(
    record: dict[str, Any],
    *,
    document_field: str,
    embedding_field: str,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    for key, value in record.items():
        if key in {document_field, embedding_field, "_chroma_id"} or key.startswith("_chroma_"):
            continue
        if value is None:
            continue
        if key == "updates" and isinstance(value, list):
            metadata["_updates_count"] = len(value)
        if isinstance(value, (str, int, float, bool)):
            metadata[key] = value
        else:
            metadata[key] = _JSON_PREFIX + json.dumps(
                value,
                ensure_ascii=False,
                separators=(",", ":"),
            )
    return metadata


def decode_metadata(metadata: dict[str, Any] | None) -> dict[str, Any]:
    if not metadata:
        return {}
    out: dict[str, Any] = {}
    for key, value in metadata.items():
        if isinstance(value, str) and value.startswith(_JSON_PREFIX):
            try:
                out[key] = json.loads(value[len(_JSON_PREFIX):])
            except json.JSONDecodeError:
                out[key] = value
        else:
            out[key] = value
    return out


def _first_embedding_batch(payload: dict[str, Any]) -> Any:
    """Return Chroma's first embedding batch without expanding NumPy arrays.

    Chroma commonly returns embeddings as a dense NumPy array. Calling tolist()
    on a deep candidate set converts every float32 element into a Python float,
    multiplying the transient heap footprint. Retrieval selectors only need a
    sequence, so preserve the backend's compact representation until selection
    finishes.
    """

    values = payload.get("embeddings")
    if values is None:
        return ()
    try:
        if len(values) == 0:
            return ()
        return values[0]
    except (TypeError, ValueError, IndexError):
        return ()


def compact_record_payload(record: dict[str, Any], *, include_updates: bool = False) -> dict[str, Any]:
    """Return a record suitable for ordinary API/RAG transport.

    ``updates`` is intentionally omitted unless a caller explicitly asks for
    history.  A tiny count is retained so list/search UIs can still indicate
    that history exists without shipping the history itself.
    """
    out = dict(record)
    updates = out.get("updates")
    if not include_updates:
        out.pop("updates", None)
        if isinstance(updates, list) and updates:
            out["_updates_count"] = len(updates)
    return out


def compact_nested_record_payloads(value: Any) -> Any:
    """Compact record objects nested inside transport/cache payloads.

    RAG evidence and selected-evidence request entries wrap records under a
    ``record`` key.  Older response-cache rows can therefore still contain a
    historical ``updates`` array even after ordinary store reads became
    compact.  Walk only those explicit record wrappers rather than deleting an
    unrelated field named ``updates`` from arbitrary application data.
    """
    if isinstance(value, list):
        return [compact_nested_record_payloads(item) for item in value]
    if not isinstance(value, dict):
        return value
    out: dict[str, Any] = {}
    for key, item in value.items():
        if key == "record" and isinstance(item, dict):
            out[key] = compact_record_payload(item, include_updates=False)
        else:
            out[key] = compact_nested_record_payloads(item)
    return out


class Embeddings:
    def __init__(self) -> None:
        self._default: Any = None

    def embed(
        self,
        texts: list[str],
        records: list[dict[str, Any]],
        embedding_field: str,
        *,
        provider: str | None = None,
        model: str | None = None,
    ) -> list[list[float]]:
        provider = (provider or settings.embedding_provider).strip()
        if not provider.startswith("profile:"):
            provider = provider.lower()

        if provider == "precomputed":
            vectors: list[list[float]] = []
            for index, record in enumerate(records):
                value = record.get(embedding_field)
                if not isinstance(value, list) or not value:
                    raise ValueError(
                        f"Record {index + 1} has no non-empty '{embedding_field}' array. "
                        "This collection uses precomputed vectors, so every record must carry "
                        "its own embedding. Use Ollama, Chroma's default, or a provider profile "
                        "to have DerridAI compute embeddings instead."
                    )
                vectors.append([float(x) for x in value])
            return vectors

        if provider == "ollama":
            return self._ollama(
                texts,
                model=(model or settings.ollama_embed_model).strip(),
            )

        if provider.startswith("profile:"):
            profile_id = provider.split(":", 1)[1].strip()
            if not profile_id:
                raise ValueError("The embedding provider profile ID is empty.")
            from .system_store import system_store

            profile = system_store.researcher_profile(profile_id)
            if not profile:
                raise ValueError(f"Embedding provider profile {profile_id!r} was not found.")
            profile_type = str(profile.get("type") or "").strip().lower()
            chosen_model = str(model or profile.get("model") or "").strip()
            base_url = str(profile.get("base_url") or "").strip()
            if profile_type == "ollama":
                return self._ollama(
                    texts,
                    model=chosen_model,
                    base_url=base_url or settings.ollama_base_url,
                )
            if profile_type == "openai":
                return self._openai_compatible(
                    texts,
                    model=chosen_model,
                    base_url=base_url,
                    api_key=str(profile.get("api_key") or ""),
                )
            raise ValueError(
                f"Provider profile {profile_id!r} has unsupported type {profile_type!r} for embeddings."
            )

        if provider != "chroma":
            raise ValueError(
                f"Unsupported embedding provider {provider!r}. "
                "Use chroma, precomputed, or profile:<provider-id>."
            )

        if self._default is None:
            from chromadb.utils.embedding_functions import DefaultEmbeddingFunction
            self._default = DefaultEmbeddingFunction()

        result = self._default(texts)
        return [list(map(float, row)) for row in result]

    def embed_query(
        self,
        query: str,
        *,
        provider: str | None = None,
        model: str | None = None,
    ) -> list[float]:
        provider = (provider or settings.embedding_provider).strip()
        if not provider.startswith("profile:"):
            provider = provider.lower()
        if provider == "precomputed":
            raise ValueError(
                "Semantic search cannot create a query embedding for a "
                "precomputed-vector collection. Use Chroma or a configured provider profile."
            )
        return self.embed(
            [query],
            [{}],
            "embedding",
            provider=provider,
            model=model,
        )[0]

    def _ollama(
        self,
        texts: list[str],
        *,
        model: str,
        base_url: str | None = None,
    ) -> list[list[float]]:
        if not model:
            raise ValueError("An Ollama embedding model is required.")
        # Ollama tokenizes each input over its own loopback connection, so one
        # request carrying thousands of source units exhausts ephemeral ports
        # and fails with 400 ("cannot assign requested address"). Bound it.
        batch_size = max(1, settings.ollama_embed_batch_size)
        vectors: list[list[float]] = []
        for start in range(0, len(texts), batch_size):
            vectors.extend(
                self._ollama_batch(texts[start : start + batch_size], model=model, base_url=base_url)
            )
        return vectors

    def _ollama_batch(
        self,
        texts: list[str],
        *,
        model: str,
        base_url: str | None = None,
    ) -> list[list[float]]:
        root = str(base_url or settings.ollama_base_url).rstrip("/")
        modern_endpoint = f"{root}/api/embed"
        legacy_endpoint = f"{root}/api/embeddings"
        timeout = httpx.Timeout(
            connect=settings.ollama_connect_timeout_seconds,
            read=settings.ollama_timeout_seconds,
            write=settings.ollama_timeout_seconds,
            pool=settings.ollama_connect_timeout_seconds,
        )
        with httpx.Client(timeout=timeout) as client:
            response = client.post(
                modern_endpoint,
                json={"model": model, "input": texts},
            )
            if response.status_code == 404:
                vectors: list[list[float]] = []
                modern_detail = response.text.strip()
                for text in texts:
                    legacy = client.post(
                        legacy_endpoint,
                        json={"model": model, "prompt": text},
                    )
                    if legacy.status_code == 404:
                        legacy_detail = legacy.text.strip()
                        detail_parts = [
                            part
                            for part in (
                                f"modern response: {modern_detail}" if modern_detail else "",
                                f"legacy response: {legacy_detail}" if legacy_detail else "",
                            )
                            if part
                        ]
                        detail = f" ({'; '.join(detail_parts)})" if detail_parts else ""
                        raise RuntimeError(
                            "Ollama embeddings are unavailable: both /api/embed and the "
                            "legacy /api/embeddings endpoint returned 404. Verify that the "
                            "configured base URL points to Ollama, the installed Ollama "
                            f"version supports embeddings, and embedding model '{model}' is installed"
                            f"{detail}."
                        )
                    legacy.raise_for_status()
                    embedding = legacy.json().get("embedding")
                    if not isinstance(embedding, list):
                        raise RuntimeError("Ollama returned an unexpected legacy embedding response.")
                    vectors.append(list(map(float, embedding)))
                return vectors
            if response.status_code >= 400:
                detail = response.text.strip()[:500]
                raise RuntimeError(
                    f"Ollama /api/embed returned HTTP {response.status_code} for model '{model}'"
                    f"{f': {detail}' if detail else ''}."
                )
            payload = response.json()

        vectors = payload.get("embeddings")
        if vectors is None and isinstance(payload.get("embedding"), list) and len(texts) == 1:
            vectors = [payload["embedding"]]
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise RuntimeError("Ollama returned an unexpected embedding response.")
        return [list(map(float, vector)) for vector in vectors]

    def _openai_compatible(
        self,
        texts: list[str],
        *,
        model: str,
        base_url: str,
        api_key: str = "",
    ) -> list[list[float]]:
        if not model:
            raise ValueError("An embedding model is required for this provider profile.")
        if not base_url:
            raise ValueError("The provider profile needs a base URL for embeddings.")
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        endpoint = f"{base_url.rstrip('/')}/embeddings"
        timeout = httpx.Timeout(
            connect=settings.openai_connect_timeout_seconds,
            read=settings.openai_timeout_seconds,
            write=settings.openai_timeout_seconds,
            pool=settings.openai_connect_timeout_seconds,
        )
        with httpx.Client(timeout=timeout) as client:
            response = client.post(
                endpoint,
                headers=headers,
                json={"model": model, "input": texts},
            )
            response.raise_for_status()
            payload = response.json()
        data = payload.get("data")
        if not isinstance(data, list):
            raise RuntimeError("The provider returned an unexpected embeddings response.")
        ordered = sorted(
            [item for item in data if isinstance(item, dict)],
            key=lambda item: int(item.get("index") or 0),
        )
        vectors = [item.get("embedding") for item in ordered]
        if len(vectors) != len(texts) or any(not isinstance(vector, list) for vector in vectors):
            raise RuntimeError("The provider returned an unexpected number of embeddings.")
        return [list(map(float, vector)) for vector in vectors]


def _notes_collection_change(*extra_resources: str):
    """Tell realtime clients that the vector-collection listing may be stale (key only, no values).

    ``extra_resources`` are noted too. A mutation addressed to the Response Library cache
    collection also notes ``response_library``.
    """

    def decorate(method):
        @functools.wraps(method)
        def wrapper(self, *args, **kwargs):
            target = args[0] if args else kwargs.get("name", kwargs.get("store"))
            response_cache_target = target in {
                "_response_cache",
                "derridai_response_cache",
            }
            try:
                result = method(self, *args, **kwargs)
            finally:
                # Response Library writes are operational state, not corpus
                # mutations. Clearing corpus-derived Research caches here made
                # every completed RAG run invalidate the Work/author inventory
                # it had just built, forcing the next run to rescan all corpus
                # metadata. Keep those caches warm across response-cache writes.
                if not response_cache_target:
                    inventory_cache = getattr(self, "_research_filter_cache", None)
                    if isinstance(inventory_cache, dict):
                        inventory_cache.clear()
                    scope_cache = getattr(self, "_research_scope_cache", None)
                    if isinstance(scope_cache, dict):
                        scope_cache.clear()
                    self._research_filter_epoch = (
                        getattr(self, "_research_filter_epoch", 0) + 1
                    )
            # Record-size samples are corpus-derived too. A response cache write
            # cannot change them and must not force another corpus sample.
            if not response_cache_target:
                size_cache = getattr(self, "_record_size_cache", None)
                if isinstance(size_cache, dict):
                    size_cache.clear()
            operation_events.note_resource_changed("vector_collections")
            for resource in extra_resources:
                operation_events.note_resource_changed(resource)
            if target == "_response_cache":
                operation_events.note_resource_changed("response_library")
            return result

        return wrapper

    return decorate


class ChromaStore:
    _RESPONSE_CACHE_PUBLIC = "_response_cache"
    _RESPONSE_CACHE_STORAGE = "derridai_response_cache"
    _PROVIDER_KEY = "__derridai_embedding_provider"
    _MODEL_KEY = "__derridai_embedding_model"
    _LANG_KEY = "__derridai_language_codes"
    _ROLE_KEY = "__derridai_collection_role"
    _SOURCE_KEY = "__derridai_source_collection"
    _MANIFEST_VERSION_KEY = "__derridai_manifest_version"
    _DESCRIPTION_KEY = "__derridai_description"
    _DIMENSION_KEY = "__derridai_embedding_dimension"
    _REVISION_KEY = "__derridai_embedding_revision"
    _DISTANCE_KEY = "__derridai_distance_metric"
    _RETRIEVAL_KEY = "__derridai_retrieval_mode"
    _TEXT_FIELD_KEY = "__derridai_text_field"
    _FILTER_FIELDS_KEY = "__derridai_filter_fields"
    _RECORD_FINGERPRINT_KEY = "__derridai_source_fingerprint"
    _STATUS_KEY = "__derridai_status"
    _BUILD_ID_KEY = "__derridai_build_id"
    _BUILD_CREATED_KEY = "__derridai_build_created_at"
    _LAST_SYNCED_KEY = "__derridai_last_synced_at"
    _SOURCE_KIND_KEY = "__derridai_source_kind"
    _SOURCE_LABEL_KEY = "__derridai_source_label"
    _SOURCE_COUNT_KEY = "__derridai_source_record_count"
    _SOURCE_HASH_KEY = "__derridai_source_snapshot_hash"
    _SOURCE_WORKS_KEY = "__derridai_source_works"
    _PROTECTED_KEY = "__derridai_protected"
    _APP_VERSION_KEY = "__derridai_app_version"
    _BUILD_HISTORY_KEY = "__derridai_build_history"

    def __init__(self) -> None:
        self._client: Any = None
        self._data_root = Path(settings.chroma_data_root).expanduser().resolve()
        self._path = str(self._normalize_path(settings.chroma_path))
        self._mode = normalize_mode(settings.chroma_mode)
        self._http: dict[str, Any] = {
            "url": str(settings.chroma_base_url or DEFAULT_HTTP_URL).rstrip("/"),
            "token": str(settings.chroma_token or ""),
            "tenant": str(settings.chroma_tenant or DEFAULT_TENANT),
            "database": str(settings.chroma_database or DEFAULT_DATABASE),
        }
        self.embeddings = Embeddings()
        self._record_size_cache: dict[tuple[str, int, int], dict[str, int]] = {}
        self._research_filter_cache: dict[
            tuple[tuple[str, int], ...], tuple[float, dict[str, Any]]
        ] = {}
        # Research source-scope inference needs only Work/author names. Keep a
        # separate compact metadata-only cache so every Research run does not
        # materialize entire corpus documents through work_stats().
        self._research_scope_cache: dict[
            tuple[int, tuple[str, ...]], list[dict[str, Any]]
        ] = {}
        self._research_filter_epoch = 0

    def default_embedding_spec(self) -> tuple[str, str | None]:
        """Resolve the server-owned default used when a collection omits a contract."""

        try:
            from .system_store import system_store

            defaults = system_store.embedding_defaults()
        except Exception:
            logger.warning(
                "Could not read persisted embedding defaults; using environment defaults.",
                exc_info=True,
            )
            defaults = {}

        provider = str(
            defaults.get("embedding_provider") or settings.embedding_provider
        ).strip()
        if not provider.startswith("profile:"):
            provider = provider.lower()
        model = str(defaults.get("embedding_model") or "").strip() or None
        if provider == "ollama" and not model:
            model = settings.ollama_embed_model
        return provider, model

    def _normalize_path(self, path: str) -> Path:
        root = self._data_root
        target = Path(path).expanduser()
        if not target.is_absolute():
            target = root / target
        target = target.resolve()
        if not target.is_relative_to(root):
            raise ValueError(
                f"Chroma storage must be inside {root}. "
                "That directory is the host-mounted persistent data root."
            )
        return target

    def _host_path_hint(self, target: Path | None = None) -> str:
        target = (target or Path(self._path)).resolve()
        relative = target.relative_to(self._data_root)
        return "./data" if str(relative) == "." else f"./data/{relative.as_posix()}"

    @property
    def path(self) -> str:
        return self._path

    @property
    def mode(self) -> str:
        return getattr(self, "_mode", "embedded")

    def _http_display(self) -> str:
        http = getattr(self, "_http", {}) or {}
        try:
            return str(parse_http_endpoint(str(http.get("url") or DEFAULT_HTTP_URL))["display"])
        except ValueError:
            return str(http.get("url") or "")

    @property
    def client(self):
        if self._client is None:
            self._client = self._open_client()
        return self._client

    def _open_client(self):
        if self.mode == "http":
            return self._open_http_client(getattr(self, "_http", {}) or {})
        target = Path(self._path).expanduser()
        target.mkdir(parents=True, exist_ok=True)
        return chromadb.PersistentClient(path=str(target))

    def _open_http_client(self, http: dict[str, Any]):
        kwargs: dict[str, Any] = http_client_kwargs(str(http.get("url") or DEFAULT_HTTP_URL))
        token = str(http.get("token") or "").strip()
        if token:
            kwargs["headers"] = {"Authorization": f"Bearer {token}"}
        tenant = str(http.get("tenant") or "").strip()
        database = str(http.get("database") or "").strip()
        if tenant:
            kwargs["tenant"] = tenant
        if database:
            kwargs["database"] = database
        return chromadb.HttpClient(**kwargs)

    def _probe_client(self, client) -> dict[str, Any]:
        heartbeat_ok = False
        version = getattr(chromadb, "__version__", None)
        if hasattr(client, "heartbeat"):
            client.heartbeat()
            heartbeat_ok = True
        if hasattr(client, "get_version"):
            try:
                version = client.get_version() or version
            except Exception:
                logger.debug("Chroma get_version() failed; using package version", exc_info=True)
        collections = client.list_collections()
        if not heartbeat_ok:
            heartbeat_ok = True
        return {
            "heartbeat_ok": heartbeat_ok,
            "chroma_version": str(version) if version else None,
            "collection_count": len(collections),
        }

    def set_path(self, path: str) -> dict[str, Any]:
        if self.mode != "embedded":
            raise ValueError(
                "A filesystem path is only used in embedded mode. "
                "Switch the Chroma backend to embedded storage first."
            )
        return self.set_connection(mode="embedded", path=path)

    def probe_connection(
        self,
        *,
        mode: str,
        path: str | None = None,
        url: str | None = None,
        token: str | None = None,
        tenant: str | None = None,
        database: str | None = None,
    ) -> dict[str, Any]:
        """Validate a backend without replacing the live client."""
        return self._connect(
            mode=mode,
            path=path,
            url=url,
            token=token,
            tenant=tenant,
            database=database,
            commit=False,
        )

    def set_connection(
        self,
        *,
        mode: str,
        path: str | None = None,
        url: str | None = None,
        token: str | None = None,
        tenant: str | None = None,
        database: str | None = None,
    ) -> dict[str, Any]:
        """Probe then adopt a backend. Collections are not migrated."""
        return self._connect(
            mode=mode,
            path=path,
            url=url,
            token=token,
            tenant=tenant,
            database=database,
            commit=True,
        )

    def _connect(
        self,
        *,
        mode: str,
        path: str | None,
        url: str | None,
        token: str | None,
        tenant: str | None,
        database: str | None,
        commit: bool,
    ) -> dict[str, Any]:
        normalized = normalize_mode(mode)
        current_http = dict(getattr(self, "_http", {}) or {})
        if normalized == "embedded":
            target = self._normalize_path(path or self._path)
            if (
                not commit
                and self.mode == "embedded"
                and str(target) == self._path
                and self._client is not None
            ):
                probed = self._probe_client(self._client)
                return self._health_from(
                    mode="embedded",
                    path=str(target),
                    probed=probed,
                    error=None,
                )
            target.mkdir(parents=True, exist_ok=True)
            probe = target / ".derridai-write-test"
            try:
                probe.write_text("ok", encoding="utf-8")
                probe.unlink()
            except OSError as exc:
                raise ValueError(f"Chroma path is not writable: {target}: {exc}") from exc
            client = chromadb.PersistentClient(path=str(target))
            probed = self._probe_client(client)
            if commit:
                self._mode = "embedded"
                self._path = str(target)
                self._client = client
            return self.health() if commit else self._health_from(
                mode="embedded",
                path=str(target),
                probed=probed,
                error=None,
            )

        next_http = {
            "url": str(url or current_http.get("url") or DEFAULT_HTTP_URL).rstrip("/"),
            "token": current_http.get("token") if token is None else str(token),
            "tenant": str(tenant or current_http.get("tenant") or DEFAULT_TENANT).strip()
            or DEFAULT_TENANT,
            "database": str(
                database or current_http.get("database") or DEFAULT_DATABASE
            ).strip()
            or DEFAULT_DATABASE,
        }
        client = self._open_http_client(next_http)
        probed = self._probe_client(client)
        if commit:
            self._mode = "http"
            self._http = next_http
            self._client = client
        return self.health() if commit else self._health_from(
            mode="http",
            path=None,
            http=next_http,
            probed=probed,
            error=None,
        )

    def _health_from(
        self,
        *,
        mode: str,
        path: str | None,
        probed: dict[str, Any] | None = None,
        http: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        probed = probed or {}
        http_public = public_http_config(http if mode == "http" else None)
        host_hint = self._host_path_hint(Path(path)) if mode == "embedded" and path else None
        identity = connection_identity(
            mode=mode,
            path=path,
            host_path_hint=host_hint,
            url=http_public.get("url"),
            tenant=http_public.get("tenant"),
            database=http_public.get("database"),
        )
        return {
            "available": error is None,
            "mode": mode,
            "path": path if mode == "embedded" else None,
            "host_path_hint": host_hint,
            "data_root": str(self._data_root),
            "url": http_public.get("url") if mode == "http" else None,
            "tenant": http_public.get("tenant") if mode == "http" else None,
            "database": http_public.get("database") if mode == "http" else None,
            "token_configured": bool(http_public.get("token_configured")) if mode == "http" else False,
            "writable": error is None,
            "heartbeat_ok": bool(probed.get("heartbeat_ok")) if error is None else False,
            "chroma_version": probed.get("chroma_version"),
            "collection_count": probed.get("collection_count"),
            "identity": identity,
            "error": error,
        }

    def health(self) -> dict[str, Any]:
        mode = self.mode
        try:
            probed = self._probe_client(self.client)
            return self._health_from(
                mode=mode,
                path=self._path if mode == "embedded" else None,
                http=getattr(self, "_http", None),
                probed=probed,
                error=None,
            )
        except Exception as exc:
            return self._health_from(
                mode=mode,
                path=self._path if mode == "embedded" else None,
                http=getattr(self, "_http", None),
                error=str(exc),
            )

    @staticmethod
    def _iso_now() -> str:
        return datetime.now(UTC).isoformat()

    def preflight_embedding(
        self,
        *,
        provider: str,
        model: str | None = None,
        embedding_dimension: int | None = None,
        distance_metric: str = "cosine",
    ) -> dict[str, Any]:
        """Resolve the immutable embedding contract before collection creation.

        A one-item probe catches missing Ollama models and records the actual vector
        dimension so dimension mismatches fail before a collection is populated.
        """
        if provider:
            provider = str(provider).strip()
            if not provider.startswith("profile:"):
                provider = provider.lower()
        else:
            provider, default_model = self.default_embedding_spec()
            if not model:
                model = default_model
        if provider not in {"chroma", "ollama", "precomputed"} and not provider.startswith("profile:"):
            raise ValueError(
                "Embedding provider must be chroma, precomputed, or profile:<provider-id>."
            )
        metric = str(distance_metric or "cosine").strip().lower()
        if metric not in {"cosine", "l2", "ip"}:
            raise ValueError("Distance metric must be cosine, l2, or ip.")
        normalized_model = str(model or "").strip() or None
        if provider == "ollama" and not normalized_model:
            normalized_model = settings.ollama_embed_model
        if provider.startswith("profile:"):
            profile_id = provider.split(":", 1)[1].strip()
            from .system_store import system_store

            profile = system_store.researcher_profile(profile_id)
            if not profile:
                raise ValueError(f"Embedding provider profile {profile_id!r} was not found.")
            if not normalized_model:
                normalized_model = str(profile.get("model") or "").strip() or None
            if not normalized_model:
                raise ValueError("Select an embedding model for the provider profile.")

        revision: str | None = None
        if provider == "precomputed":
            return {
                "ok": True,
                "embedding_provider": provider,
                "embedding_model": normalized_model,
                "embedding_revision": revision,
                "embedding_dimension": int(embedding_dimension) if embedding_dimension else None,
                "distance_metric": metric,
                "query_supported": False,
                "probed": False,
                "message": (
                    "Precomputed vectors cannot be probed until records are supplied; "
                    "their first vector establishes the dimension unless one is provided."
                ),
            }

        vector = self.embeddings.embed_query(
            "DerridAI embedding compatibility probe",
            provider=provider,
            model=normalized_model,
        )
        dimension = len(vector)
        if provider == "ollama":
            # Ollama's tags endpoint exposes a content digest. Persisting it means
            # a mutable model tag (for example ``:latest``) remains auditable.
            try:
                with httpx.Client(timeout=10.0) as client:
                    response = client.get(f"{settings.ollama_base_url}/api/tags")
                    response.raise_for_status()
                    models = response.json().get("models") or []
                target = str(normalized_model or "").strip()
                target_base = target.removesuffix(":latest")
                for item in models:
                    item_name = str(item.get("name") or item.get("model") or "").strip()
                    if item_name == target or item_name.removesuffix(":latest") == target_base:
                        revision = str(item.get("digest") or "").strip() or None
                        break
            except Exception:
                # Revision discovery is provenance enrichment, not a prerequisite
                # for a successful embedding probe.
                revision = None
        elif provider.startswith("profile:"):
            revision = provider
        elif provider == "chroma":
            revision = f"chromadb-{getattr(chromadb, '__version__', 'unknown')}"

        if embedding_dimension is not None and int(embedding_dimension) != dimension:
            raise ValueError(
                f"Embedding preflight returned dimension {dimension}, not the requested "
                f"dimension {embedding_dimension}."
            )
        return {
            "ok": True,
            "embedding_provider": provider,
            "embedding_model": normalized_model,
            "embedding_revision": revision,
            "embedding_dimension": dimension,
            "distance_metric": metric,
            "query_supported": True,
            "probed": True,
            "message": f"Embedding probe succeeded with {dimension} dimensions.",
        }

    @staticmethod
    def _decode_json_metadata(value: Any, default: Any) -> Any:
        if not isinstance(value, str) or not value:
            return default
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError, json.JSONDecodeError):
            return default
        return parsed

    def _manifest_spec(
        self,
        collection,
        *,
        collection_count: int | None = None,
        resolve_count: bool = True,
    ) -> dict[str, Any]:
        metadata = dict(getattr(collection, "metadata", None) or {})
        count = collection_count
        if count is None and resolve_count:
            count = int(collection.count())
        dimension = metadata.get(self._DIMENSION_KEY)
        try:
            dimension = int(dimension) if dimension not in (None, "") else None
        except (TypeError, ValueError):
            dimension = None
        inferred_nonempty = bool(
            count
            if count is not None
            else metadata.get(self._SOURCE_COUNT_KEY)
        )
        status = str(
            metadata.get(self._STATUS_KEY)
            or ("ready" if inferred_nonempty else "empty")
        )
        history = self._decode_json_metadata(metadata.get(self._BUILD_HISTORY_KEY), [])
        if not isinstance(history, list):
            history = []
        works = self._decode_json_metadata(metadata.get(self._SOURCE_WORKS_KEY), [])
        if not isinstance(works, list):
            works = []
        filter_fields = self._decode_json_metadata(metadata.get(self._FILTER_FIELDS_KEY), [])
        if not isinstance(filter_fields, list):
            filter_fields = []
        return {
            "manifest_version": int(metadata.get(self._MANIFEST_VERSION_KEY) or 1),
            "description": str(metadata.get(self._DESCRIPTION_KEY) or ""),
            "embedding_dimension": dimension,
            "embedding_revision": metadata.get(self._REVISION_KEY),
            "distance_metric": str(metadata.get(self._DISTANCE_KEY) or "l2"),
            "retrieval_mode": str(metadata.get(self._RETRIEVAL_KEY) or "semantic"),
            "text_field": str(metadata.get(self._TEXT_FIELD_KEY) or "text"),
            "filter_fields": [str(value) for value in filter_fields],
            "status": status,
            "build_id": str(metadata.get(self._BUILD_ID_KEY) or ""),
            "build_created_at": metadata.get(self._BUILD_CREATED_KEY),
            "last_synced_at": metadata.get(self._LAST_SYNCED_KEY),
            "source_kind": metadata.get(self._SOURCE_KIND_KEY),
            "source_label": metadata.get(self._SOURCE_LABEL_KEY),
            "source_record_count": int(metadata.get(self._SOURCE_COUNT_KEY) or 0),
            "source_snapshot_hash": metadata.get(self._SOURCE_HASH_KEY),
            "source_works": [str(value) for value in works],
            "protected": bool(metadata.get(self._PROTECTED_KEY) or False),
            "app_version": str(metadata.get(self._APP_VERSION_KEY) or ""),
            "build_history": history[-20:],
        }

    @_notes_collection_change()
    def set_protection(self, name: str, protected: bool) -> dict[str, Any]:
        collection = self._collection(name)
        metadata = dict(collection.metadata or {})
        metadata[self._PROTECTED_KEY] = bool(protected)
        collection.modify(metadata=metadata)
        return self._public_store(collection)

    @_notes_collection_change()
    def begin_sync(
        self,
        name: str,
        *,
        source_kind: str = "browser_workspace",
        source_label: str | None = None,
        source_record_count: int = 0,
        source_works: list[str] | None = None,
        source_snapshot_hash: str | None = None,
    ) -> dict[str, Any]:
        collection = self._collection(name)
        metadata = dict(collection.metadata or {})
        build_id = f"build-{self._iso_now().replace(':', '').replace('-', '')[:15]}-{uuid.uuid4().hex[:8]}"
        metadata[self._STATUS_KEY] = "building"
        metadata[self._BUILD_ID_KEY] = build_id
        metadata[self._BUILD_CREATED_KEY] = self._iso_now()
        metadata.pop("__derridai_last_build_error", None)
        metadata[self._SOURCE_KIND_KEY] = str(source_kind or "browser_workspace")
        if source_label:
            metadata[self._SOURCE_LABEL_KEY] = str(source_label)
        metadata[self._SOURCE_COUNT_KEY] = int(max(0, source_record_count))
        metadata[self._SOURCE_WORKS_KEY] = json.dumps(list(dict.fromkeys(source_works or [])), ensure_ascii=False, separators=(",", ":"))
        if source_snapshot_hash:
            metadata[self._SOURCE_HASH_KEY] = str(source_snapshot_hash)
        collection.modify(metadata=metadata)
        return {"build_id": build_id, "store": self._public_store(collection)}

    @_notes_collection_change()
    def set_build_status(self, name: str, status: str) -> dict[str, Any]:
        allowed = {"empty", "queued", "building", "validating", "ready", "stale", "failed"}
        normalized = str(status or "").strip().lower()
        if normalized not in allowed:
            raise ValueError(f"Unsupported collection build status: {status!r}")
        collection = self._collection(name)
        metadata = dict(collection.metadata or {})
        metadata[self._STATUS_KEY] = normalized
        collection.modify(metadata=metadata)
        return self._public_store(collection)

    @_notes_collection_change("corpus_records")
    def finish_sync(self, name: str, *, status: str = "ready") -> dict[str, Any]:
        collection = self._collection(name)
        metadata = dict(collection.metadata or {})
        now = self._iso_now()
        metadata[self._STATUS_KEY] = status
        metadata[self._LAST_SYNCED_KEY] = now
        history = self._decode_json_metadata(metadata.get(self._BUILD_HISTORY_KEY), [])
        if not isinstance(history, list):
            history = []
        history.append({
            "build_id": metadata.get(self._BUILD_ID_KEY),
            "status": status,
            "created_at": metadata.get(self._BUILD_CREATED_KEY),
            "finished_at": now,
            "record_count": collection.count(),
            "source_record_count": int(metadata.get(self._SOURCE_COUNT_KEY) or 0),
            "source_snapshot_hash": metadata.get(self._SOURCE_HASH_KEY),
            "embedding_provider": metadata.get(self._PROVIDER_KEY),
            "embedding_model": metadata.get(self._MODEL_KEY),
            "embedding_dimension": metadata.get(self._DIMENSION_KEY),
            "embedding_revision": metadata.get(self._REVISION_KEY),
            "distance_metric": metadata.get(self._DISTANCE_KEY),
            "retrieval_mode": metadata.get(self._RETRIEVAL_KEY),
            "filter_fields": self._decode_json_metadata(metadata.get(self._FILTER_FIELDS_KEY), []),
            "source_kind": metadata.get(self._SOURCE_KIND_KEY),
            "source_label": metadata.get(self._SOURCE_LABEL_KEY),
            "source_works": self._decode_json_metadata(metadata.get(self._SOURCE_WORKS_KEY), []),
            "app_version": metadata.get(self._APP_VERSION_KEY),
        })
        metadata[self._BUILD_HISTORY_KEY] = json.dumps(history[-20:], ensure_ascii=False, separators=(",", ":"))
        collection.modify(metadata=metadata)
        return self._public_store(collection)

    @_notes_collection_change()
    def fail_sync(self, name: str, message: str | None = None) -> dict[str, Any]:
        collection = self._collection(name)
        metadata = dict(collection.metadata or {})
        metadata[self._STATUS_KEY] = "failed"
        if message:
            metadata["__derridai_last_build_error"] = str(message)[:2000]
        collection.modify(metadata=metadata)
        return self._public_store(collection)

    def _ensure_vector_dimension(self, collection, vectors: list[list[float]]) -> int | None:
        if not vectors:
            return None
        dimensions = {len(vector) for vector in vectors}
        if len(dimensions) != 1:
            raise ValueError("A single upsert batch contains vectors with different dimensions.")
        dimension = next(iter(dimensions))
        metadata = dict(getattr(collection, "metadata", None) or {})
        expected = metadata.get(self._DIMENSION_KEY)
        if expected not in (None, "") and int(expected) != dimension:
            raise ValueError(
                f"Embedding dimension mismatch: collection expects {int(expected)}, "
                f"but this batch produced {dimension}. Rebuild into a new collection "
                "with the intended embedding model."
            )
        if expected in (None, "") and hasattr(collection, "modify"):
            metadata[self._DIMENSION_KEY] = dimension
            collection.modify(metadata=metadata)
        return dimension

    def _embedding_spec(self, collection) -> tuple[str, str | None]:
        metadata = dict(getattr(collection, "metadata", None) or {})
        default_provider, default_model = self.default_embedding_spec()
        provider = str(metadata.get(self._PROVIDER_KEY) or default_provider).strip()
        if not provider.startswith("profile:"):
            provider = provider.lower()
        model_value = metadata.get(self._MODEL_KEY)
        model = str(model_value).strip() if model_value else default_model
        if provider == "ollama" and not model:
            model = settings.ollama_embed_model
        return provider, model

    def _distance_metric(self, collection) -> str | None:
        """Return the declared collection metric, or None for legacy collections.

        A missing metric intentionally stays unknown instead of assuming cosine:
        callers then preserve the pre-manifest inverse-distance behavior. New
        DerridAI collections always persist an explicit cosine/l2/ip contract.
        """

        metadata = dict(getattr(collection, "metadata", None) or {})
        metric = str(metadata.get(self._DISTANCE_KEY) or "").strip().lower()
        return metric if metric in {"cosine", "l2", "ip"} else None

    @staticmethod
    def _normalize_language_code(value: str) -> str | None:
        token = re.sub(
            r"[^\w]+",
            "_",
            str(value or "").strip().casefold(),
            flags=re.UNICODE,
        ).strip("_")
        english = {
            "en", "eng", "english", "anglais", "anglaise",
            "en_us", "enus", "english_us", "english_usa",
            "american_english", "us_english",
            "en_gb", "engb", "en_uk", "english_uk", "english_gb",
            "british_english", "uk_english",
        }
        french = {
            "fr", "fra", "fre", "french", "français", "francais",
            "fr_fr", "frfr", "french_france",
        }
        if token in english or token.startswith("en_"):
            return "en"
        if token in french or token.startswith("fr_"):
            return "fr"
        if token.startswith(("english_", "american_", "british_")):
            return "en"
        if token.startswith(("french_", "français_", "francais_")):
            return "fr"
        return None

    @classmethod
    def _infer_language_metadata(
        cls,
        name: str,
        language_codes: Sequence[str] | None,
        collection_role: str | None,
    ) -> tuple[list[str], str]:
        if language_codes is not None:
            codes: list[str] = []
            for value in language_codes:
                normalized = cls._normalize_language_code(value)
                if normalized and normalized not in codes:
                    codes.append(normalized)
        else:
            lowered = name.casefold()
            if lowered.endswith(("_en", "-en", "_en_us", "-en_us", "_en_gb", "-en_gb")):
                codes = ["en"]
            elif lowered.endswith(("_fr", "-fr", "_fr_fr", "-fr_fr")):
                codes = ["fr"]
            elif "primary" in lowered:
                codes = ["en", "fr"]
            else:
                codes = []

        if collection_role:
            role = collection_role
        else:
            lowered = name.casefold()
            if (
                lowered.endswith(("_en", "-en", "_fr", "-fr"))
                or any(
                    lowered.endswith(suffix)
                    for suffix in (
                        "_en_us", "-en_us", "_en-us", "-en-us",
                        "_en_gb", "-en_gb", "_en-gb", "-en-gb",
                        "_fr_fr", "-fr_fr", "_fr-fr", "-fr-fr",
                    )
                )
            ):
                role = "language"
            elif "primary" in lowered:
                role = "primary"
            else:
                role = "general"
        return codes, role

    def _language_spec(self, collection) -> tuple[list[str], str, str | None]:
        metadata = dict(getattr(collection, "metadata", None) or {})
        raw_codes = metadata.get(self._LANG_KEY)
        codes: list[str] = []
        if isinstance(raw_codes, str):
            try:
                parsed = json.loads(raw_codes)
                if isinstance(parsed, list):
                    codes = [
                        code
                        for code in (
                            self._normalize_language_code(value)
                            for value in parsed
                        )
                        if code
                    ]
            except json.JSONDecodeError:
                pass
        if not codes:
            codes, inferred_role = self._infer_language_metadata(
                collection.name,
                None,
                metadata.get(self._ROLE_KEY),
            )
        else:
            inferred_role = str(metadata.get(self._ROLE_KEY) or "general")
        source = metadata.get(self._SOURCE_KEY)
        return list(dict.fromkeys(codes)), inferred_role, str(source) if source else None

    def _storage_name(self, name: str) -> str:
        if name == self._RESPONSE_CACHE_PUBLIC:
            return self._RESPONSE_CACHE_STORAGE
        return name

    def _public_collection_name(self, collection) -> str:
        # The response cache has a stable public alias while using a reserved
        # internal storage name.
        if collection.name == self._RESPONSE_CACHE_STORAGE:
            return self._RESPONSE_CACHE_PUBLIC
        return collection.name

    def _public_store(
        self,
        collection,
        *,
        include_count: bool = True,
    ) -> dict[str, Any]:
        metadata = dict(getattr(collection, "metadata", None) or {})
        provider, model = self._embedding_spec(collection)
        language_codes, role, source_collection = self._language_spec(collection)
        private = {
            self._PROVIDER_KEY,
            self._MODEL_KEY,
            self._LANG_KEY,
            self._ROLE_KEY,
            self._SOURCE_KEY,
            self._MANIFEST_VERSION_KEY,
            self._DESCRIPTION_KEY,
            self._DIMENSION_KEY,
            self._REVISION_KEY,
            self._DISTANCE_KEY,
            self._RETRIEVAL_KEY,
            self._TEXT_FIELD_KEY,
            self._FILTER_FIELDS_KEY,
            self._STATUS_KEY,
            self._BUILD_ID_KEY,
            self._BUILD_CREATED_KEY,
            self._LAST_SYNCED_KEY,
            self._SOURCE_KIND_KEY,
            self._SOURCE_LABEL_KEY,
            self._SOURCE_COUNT_KEY,
            self._SOURCE_HASH_KEY,
            self._SOURCE_WORKS_KEY,
            self._PROTECTED_KEY,
            self._APP_VERSION_KEY,
            self._BUILD_HISTORY_KEY,
            "__derridai_last_build_error",
        }
        public_metadata = {
            key: value
            for key, value in metadata.items()
            if key not in private
        }
        collection_count = int(collection.count()) if include_count else None
        manifest = self._manifest_spec(
            collection,
            collection_count=collection_count,
            resolve_count=include_count,
        )
        result = {
            "name": self._public_collection_name(collection),
            "storage_name": collection.name,
            "metadata": public_metadata,
            "embedding_provider": provider,
            "embedding_model": model,
            "language_codes": language_codes,
            "collection_role": role,
            "source_collection": source_collection,
            **manifest,
            "last_build_error": metadata.get("__derridai_last_build_error"),
        }
        if include_count:
            result["count"] = int(collection_count or 0)
        return result

    def list_store_descriptors(self) -> list[dict[str, Any]]:
        """List collection routing metadata without loading vector segments.

        Research source routing only needs collection identity, language role,
        and manifest metadata. Calling count() for every collection can make
        embedded Chroma load every unrelated vector segment into the API process.
        Counts are resolved later only for collections the Research run actually
        searches.
        """

        stores: list[dict[str, Any]] = []
        for collection in self.client.list_collections():
            name = collection.name if hasattr(collection, "name") else str(collection)
            col = (
                collection
                if hasattr(collection, "metadata")
                else self.client.get_collection(name)
            )
            metadata = dict(getattr(col, "metadata", None) or {})
            if bool(metadata.get("derridai_hidden_system_collection")):
                continue
            stores.append(self._public_store(col, include_count=False))
        return sorted(stores, key=lambda item: item["name"].casefold())

    def collection_count(self, name: str) -> int:
        """Count one selected collection after Research routing is resolved."""

        return int(self._collection(name).count())

    @_notes_collection_change()
    def set_language_tags(
        self,
        name: str,
        *,
        language_codes: Sequence[str],
        collection_role: str | None = None,
    ) -> dict[str, Any]:
        collection = self._collection(name)
        codes, inferred_role = self._infer_language_metadata(
            name,
            language_codes,
            collection_role,
        )
        role = collection_role or inferred_role
        metadata = dict(collection.metadata or {})
        metadata[self._LANG_KEY] = json.dumps(
            codes,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        metadata[self._ROLE_KEY] = role
        collection.modify(metadata=metadata)
        return self._public_store(collection)


    @_notes_collection_change()
    def set_embedding(
        self,
        name: str,
        *,
        provider: str,
        model: str | None,
    ) -> dict[str, Any]:
        provider = provider.strip().lower()
        if provider not in {"chroma", "ollama", "precomputed"}:
            raise ValueError("Embedding provider must be chroma, ollama, or precomputed.")
        if provider == "ollama" and not (model or "").strip():
            raise ValueError("Choose an Ollama embedding model.")
        collection = self._collection(name)
        current_provider, current_model = self._embedding_spec(collection)
        normalized_model = (model or "").strip() or None
        metadata = dict(collection.metadata or {})
        changed = (
            current_provider != provider
            or (current_provider == "ollama" and current_model != normalized_model)
        )

        if changed and metadata.get(self._MANIFEST_VERSION_KEY):
            raise ValueError(
                "Embedding settings are immutable for manifest-backed collections. "
                "Create a new collection/build with the desired retrieval contract."
            )
        if collection.count() > 0 and changed:
            raise ValueError(
                "Embedding settings cannot be changed on a non-empty collection "
                "because existing vectors may have a different dimension. "
                "Create a new collection with the desired embedding model."
            )

        metadata[self._PROVIDER_KEY] = provider
        if normalized_model:
            metadata[self._MODEL_KEY] = normalized_model
        else:
            metadata.pop(self._MODEL_KEY, None)
        collection.modify(metadata=metadata)
        return self._public_store(collection)

    def list_stores(self) -> list[dict[str, Any]]:
        stores = []
        for collection in self.client.list_collections():
            name = collection.name if hasattr(collection, "name") else str(collection)
            col = self.client.get_collection(name)
            metadata = dict(getattr(col, "metadata", None) or {})
            if bool(metadata.get("derridai_hidden_system_collection")):
                continue
            stores.append(self._public_store(col))
        return sorted(stores, key=lambda item: item["name"].casefold())

    def get_store(self, name: str) -> dict[str, Any]:
        return self._public_store(
            self.client.get_collection(name=self._storage_name(name))
        )

    @_notes_collection_change()
    def create_store(
        self,
        name: str,
        metadata: dict[str, Any] | None = None,
        *,
        description: str | None = None,
        embedding_provider: str | None = None,
        embedding_model: str | None = None,
        embedding_dimension: int | None = None,
        distance_metric: str = "cosine",
        retrieval_mode: str = "hybrid",
        text_field: str = "text",
        filter_fields: list[str] | None = None,
        language_codes: Sequence[str] | None = None,
        collection_role: str | None = None,
        protected: bool = False,
    ) -> dict[str, Any]:
        requested_name = str(name or "").strip()
        # ``_response_cache`` is a stable logical alias exposed by DerridAI.
        # Chroma itself rejects leading underscores, so validate and create the
        # physical storage name instead. Public API models still reject arbitrary
        # user-created names that begin with underscores; this exception is only
        # reachable by the internal response-cache lifecycle.
        name = self._storage_name(requested_name)
        validation_name = (
            name
            if requested_name == self._RESPONSE_CACHE_PUBLIC
            else requested_name
        )
        if len(validation_name) < 3 or len(validation_name) > 128:
            raise ValueError("Collection names must contain 3 to 128 characters.")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*[A-Za-z0-9]", validation_name):
            raise ValueError(
                "Collection names must start and end with a letter or number and "
                "contain only letters, numbers, periods, underscores, or hyphens."
            )
        if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", validation_name):
            raise ValueError("Collection names cannot be IPv4 addresses.")

        existing = {
            item.name if hasattr(item, "name") else str(item)
            for item in self.client.list_collections()
        }
        if name in existing:
            raise StoreAlreadyExistsError(
                f"Collection {requested_name!r} already exists. Open the existing "
                "collection or choose a new name; Create never reuses an existing collection."
            )

        default_provider, default_model = self.default_embedding_spec()
        provider = str(embedding_provider or default_provider).strip()
        if not provider.startswith("profile:"):
            provider = provider.lower()
        model = (embedding_model or "").strip() or None
        if not model and provider == default_provider:
            model = default_model
        preflight = self.preflight_embedding(
            provider=provider,
            model=model,
            embedding_dimension=embedding_dimension,
            distance_metric=distance_metric,
        )
        provider = preflight["embedding_provider"]
        model = preflight.get("embedding_model")
        dimension = preflight.get("embedding_dimension")
        revision = preflight.get("embedding_revision")
        metric = preflight.get("distance_metric") or "cosine"
        retrieval_mode = str(retrieval_mode or "hybrid").strip().lower()
        if retrieval_mode not in {"semantic", "hybrid", "lexical"}:
            raise ValueError("Retrieval mode must be semantic, hybrid, or lexical.")

        codes, role = self._infer_language_metadata(
            requested_name,
            language_codes,
            collection_role,
        )

        now = self._iso_now()
        build_id = f"build-{now.replace(':', '').replace('-', '')[:15]}-{uuid.uuid4().hex[:8]}"
        collection_metadata = dict(metadata or {})
        collection_metadata.update({
            self._PROVIDER_KEY: provider,
            self._ROLE_KEY: role,
            self._LANG_KEY: json.dumps(codes, ensure_ascii=False, separators=(",", ":")),
            self._MANIFEST_VERSION_KEY: 1,
            self._DESCRIPTION_KEY: str(description or "").strip(),
            self._DISTANCE_KEY: metric,
            self._RETRIEVAL_KEY: retrieval_mode,
            self._TEXT_FIELD_KEY: str(text_field or "text").strip(),
            self._FILTER_FIELDS_KEY: json.dumps(list(dict.fromkeys(filter_fields or [])), ensure_ascii=False, separators=(",", ":")),
            self._STATUS_KEY: "empty",
            self._BUILD_ID_KEY: build_id,
            self._BUILD_CREATED_KEY: now,
            self._PROTECTED_KEY: bool(protected),
            self._APP_VERSION_KEY: APP_VERSION,
            self._BUILD_HISTORY_KEY: "[]",
        })
        if dimension:
            collection_metadata[self._DIMENSION_KEY] = int(dimension)
        if revision:
            collection_metadata[self._REVISION_KEY] = str(revision)
        if model:
            collection_metadata[self._MODEL_KEY] = model

        try:
            try:
                col = self.client.create_collection(
                    name=name,
                    metadata=collection_metadata,
                    configuration={"hnsw": {"space": metric}},
                )
            except TypeError:
                # Chroma 1.x releases do not all expose collection configuration
                # through the same constructor. The distance contract is already
                # retained in metadata, so creation remains deterministic on
                # clients that require the older constructor shape.
                col = self.client.create_collection(
                    name=name,
                    metadata=collection_metadata,
                )
        except Exception as exc:
            # Chroma's exception type differs across releases. Convert the race
            # between the explicit existence check and create into a 409-capable
            # domain error without weakening strict-create semantics.
            if "already exists" in str(exc).casefold() or "unique" in str(exc).casefold():
                raise StoreAlreadyExistsError(
                    f"Collection {requested_name!r} already exists."
                ) from exc
            raise
        return self._public_store(col)

    @_notes_collection_change("corpus_records")
    def delete_store(self, name: str, *, force: bool = False) -> None:
        collection = self._collection(name)
        if self._manifest_spec(collection).get("protected") and not force:
            raise PermissionError(
                "Deletion protection is enabled for this collection. Disable protection first."
            )
        self.client.delete_collection(name=self._storage_name(name))

    def _collection(self, name: str):
        return self.client.get_collection(name=self._storage_name(name))

    @_notes_collection_change()
    def upsert_many(
        self,
        store: str,
        records: list[dict[str, Any]],
        *,
        document_field: str = "text",
        id_field: str = "record_id",
        embedding_field: str = "embedding",
        id_prefix: str | None = None,
        audit_entries_by_id: dict[str, list[dict[str, Any]]] | None = None,
        replace_updates_by_id: dict[str, list[dict[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        col = self._collection(store)
        provider, model = self._embedding_spec(col)
        audit_entries_by_id = audit_entries_by_id or {}
        replace_updates_by_id = replace_updates_by_id or {}
        if not records:
            return {"upserted": 0, "count": col.count()}

        total = 0
        for start in range(0, len(records), settings.api_batch_size):
            batch = records[start:start + settings.api_batch_size]
            ids: list[str] = []
            docs: list[str] = []
            logical_ids: list[str] = []

            for row, record in enumerate(batch, start=start + 1):
                raw_id = record.get(id_field)
                if raw_id is None or str(raw_id).strip() == "":
                    raise ValueError(f"Record {row} is missing '{id_field}'.")

                logical_id = str(record.get("record_id") or raw_id)
                storage_id = str(raw_id)
                chroma_id = f"{id_prefix}::{storage_id}" if id_prefix else storage_id
                ids.append(chroma_id)
                docs.append(str(record.get(document_field) or ""))
                logical_ids.append(logical_id)

            # Chroma metadata upserts replace the whole metadata object. Preserve
            # an existing encoded audit trail server-side when the incoming
            # operation intentionally omits ``updates``. This avoids round-
            # tripping the history through the browser/API while retaining it.
            existing_updates: dict[str, Any] = {}
            existing_updates_count: dict[str, int] = {}
            existing_update_histories: dict[str, list[dict[str, Any]]] = {}
            if ids:
                existing_payload = col.get(ids=ids, include=["metadatas"])
                for existing_id, metadata in zip(
                    existing_payload.get("ids") or [],
                    existing_payload.get("metadatas") or [],
                ):
                    if not isinstance(metadata, dict):
                        continue
                    key = str(existing_id)
                    if "updates" in metadata:
                        existing_updates[key] = metadata["updates"]
                    raw_count = metadata.get("_updates_count")
                    if isinstance(raw_count, (int, float)):
                        existing_updates_count[key] = int(raw_count)
                    if key in audit_entries_by_id:
                        decoded = decode_metadata(metadata).get("updates")
                        if isinstance(decoded, list):
                            existing_update_histories[key] = list(decoded)

            metas: list[dict[str, Any]] = []
            for record, chroma_id, logical_id in zip(batch, ids, logical_ids):
                metadata = encode_metadata(
                    record,
                    document_field=document_field,
                    embedding_field=embedding_field,
                )
                if chroma_id in replace_updates_by_id:
                    replacement = list(replace_updates_by_id.get(chroma_id) or [])
                    metadata["updates"] = _JSON_PREFIX + json.dumps(
                        replacement, ensure_ascii=False, separators=(",", ":")
                    )
                    metadata["_updates_count"] = len(replacement)
                elif chroma_id in audit_entries_by_id:
                    history = list(existing_update_histories.get(chroma_id) or [])
                    history.extend(audit_entries_by_id.get(chroma_id) or [])
                    metadata["updates"] = _JSON_PREFIX + json.dumps(
                        history, ensure_ascii=False, separators=(",", ":")
                    )
                    metadata["_updates_count"] = len(history)
                elif "updates" not in record and chroma_id in existing_updates:
                    metadata["updates"] = existing_updates[chroma_id]
                    if chroma_id in existing_updates_count:
                        metadata["_updates_count"] = existing_updates_count[chroma_id]
                metadata["_record_id"] = logical_id
                metadata["_document_field"] = document_field
                metas.append(metadata)

            vectors = self.embeddings.embed(
                docs,
                batch,
                embedding_field,
                provider=provider,
                model=model,
            )
            self._ensure_vector_dimension(col, vectors)
            col.upsert(
                ids=ids,
                documents=docs,
                metadatas=metas,
                embeddings=vectors,
            )
            total += len(batch)

        return {"upserted": total, "count": col.count()}

    def _language_children(self, source_name: str) -> list[dict[str, Any]]:
        children: list[dict[str, Any]] = []
        for item in self.list_stores():
            if (
                item.get("collection_role") == "language"
                and item.get("source_collection") == source_name
                and item.get("language_codes")
            ):
                children.append(item)
        return children

    @staticmethod
    def _storage_id_for_record(
        record: dict[str, Any],
        *,
        id_field: str,
        id_prefix: str | None,
    ) -> str:
        raw_id = record.get(id_field)
        if raw_id is None or str(raw_id).strip() == "":
            raise ValueError(f"Record is missing '{id_field}'.")
        storage_id = str(raw_id)
        return f"{id_prefix}::{storage_id}" if id_prefix else storage_id

    @_notes_collection_change()
    def sync_language_children(
        self,
        source_name: str,
        records: list[dict[str, Any]],
        *,
        id_field: str = "record_id",
        id_prefix: str | None = None,
    ) -> dict[str, Any]:
        source = self._collection(source_name)
        _, source_role, _ = self._language_spec(source)
        if source_role != "primary":
            return {"source": source_name, "mirrored": {}, "record_routes": {}}

        children = self._language_children(source_name)
        if not children or not records:
            return {"source": source_name, "mirrored": {}, "record_routes": {}}

        ids = [
            self._storage_id_for_record(
                record,
                id_field=id_field,
                id_prefix=id_prefix,
            )
            for record in records
        ]
        payload = source.get(
            ids=ids,
            include=["documents", "metadatas", "embeddings"],
        )
        returned_ids = payload.get("ids") or []
        documents = payload.get("documents") or []
        metadatas = payload.get("metadatas") or []
        embeddings = payload.get("embeddings")
        embeddings_list = (
            embeddings.tolist()
            if hasattr(embeddings, "tolist")
            else embeddings
        ) or []

        source_rows: dict[str, dict[str, Any]] = {}
        for index, chroma_id in enumerate(returned_ids):
            source_rows[str(chroma_id)] = {
                "document": documents[index] if index < len(documents) else "",
                "metadata": metadatas[index] if index < len(metadatas) else {},
                "embedding": embeddings_list[index] if index < len(embeddings_list) else None,
            }

        record_by_id = {
            self._storage_id_for_record(record, id_field=id_field, id_prefix=id_prefix): record
            for record in records
        }
        record_routes: dict[str, list[str]] = {chroma_id: [] for chroma_id in ids}
        mirrored: dict[str, int] = {}

        for child in children:
            child_name = child["name"]
            child_codes = set(child.get("language_codes") or [])
            child_col = self._collection(child_name)
            matching_ids: list[str] = []

            for chroma_id in ids:
                record = record_by_id[chroma_id]
                language_value = record.get("document_language")
                if language_value is None:
                    language_value = record.get("document_languages")
                codes = self._record_language_codes(language_value)
                if codes & child_codes:
                    matching_ids.append(chroma_id)
                    record_routes[chroma_id].append(child_name)

            # Delete the current record versions from the child first. This keeps
            # language stores synchronized when a record's language metadata changes.
            child_col.delete(ids=ids)

            if matching_ids:
                child_col.upsert(
                    ids=matching_ids,
                    documents=[source_rows[chroma_id]["document"] for chroma_id in matching_ids],
                    metadatas=[source_rows[chroma_id]["metadata"] for chroma_id in matching_ids],
                    embeddings=[source_rows[chroma_id]["embedding"] for chroma_id in matching_ids],
                )
            mirrored[child_name] = len(matching_ids)

        return {
            "source": source_name,
            "mirrored": mirrored,
            "record_routes": record_routes,
        }

    def upsert_with_language_sync(
        self,
        store: str,
        records: list[dict[str, Any]],
        *,
        document_field: str = "text",
        id_field: str = "record_id",
        embedding_field: str = "embedding",
        id_prefix: str | None = None,
        mirror_languages: bool = True,
        audit_entries_by_id: dict[str, list[dict[str, Any]]] | None = None,
        replace_updates_by_id: dict[str, list[dict[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        result = self.upsert_many(
            store,
            records,
            document_field=document_field,
            id_field=id_field,
            embedding_field=embedding_field,
            id_prefix=id_prefix,
            audit_entries_by_id=audit_entries_by_id,
            replace_updates_by_id=replace_updates_by_id,
        )
        language_sync = (
            self.sync_language_children(
                store,
                records,
                id_field=id_field,
                id_prefix=id_prefix,
            )
            if mirror_languages
            else {"source": store, "mirrored": {}, "record_routes": {}}
        )
        return {**result, "language_sync": language_sync}

    @_notes_collection_change("corpus_records")
    def update_existing(
        self,
        store: str,
        chroma_id: str,
        record: dict[str, Any],
        *,
        document_field: str = "text",
        embedding_field: str = "embedding",
    ) -> dict[str, Any]:
        col = self._collection(store)
        provider, model = self._embedding_spec(col)
        existing = col.get(
            ids=[chroma_id],
            include=["documents", "metadatas", "embeddings"],
        )
        if not existing.get("ids"):
            raise KeyError(f"Record {chroma_id!r} was not found.")

        clean_record = {
            key: value
            for key, value in record.items()
            if key != "_chroma_id" and not key.startswith("_chroma_")
        }
        document = str(clean_record.get(document_field) or "")
        logical_id = clean_record.get("record_id")
        if logical_id is None:
            old_meta = decode_metadata((existing.get("metadatas") or [{}])[0])
            logical_id = old_meta.get("_record_id") or chroma_id

        metadata = encode_metadata(
            clean_record,
            document_field=document_field,
            embedding_field=embedding_field,
        )
        metadata["_record_id"] = str(logical_id)
        metadata["_document_field"] = document_field

        if provider == "precomputed" and not clean_record.get(embedding_field):
            existing_vectors = existing.get("embeddings")
            if existing_vectors is None or len(existing_vectors) == 0:
                raise ValueError(
                    "The existing record has no stored embedding and no "
                    f"'{embedding_field}' was supplied."
                )
            vector = [float(x) for x in existing_vectors[0]]
        else:
            vector = self.embeddings.embed(
                [document],
                [clean_record],
                embedding_field,
                provider=provider,
                model=model,
            )[0]

        col.upsert(
            ids=[chroma_id],
            documents=[document],
            metadatas=[metadata],
            embeddings=[vector],
        )
        return {
            "updated": chroma_id,
            "count": col.count(),
            "record": self.get_record(store, chroma_id, include_updates=False),
        }

    def get_records(
        self,
        store: str,
        *,
        limit: int = 100,
        offset: int = 0,
        work: str | None = None,
        sort_field: str | None = None,
        sort_dir: str = "asc",
        filters: dict[str, str] | None = None,
        include_updates: bool = False,
    ) -> dict[str, Any]:
        """Return one Record page without a collection-sized decoded working set."""

        col = self._collection(store)
        filters = {
            str(key): str(value)
            for key, value in (filters or {}).items()
            if str(value).strip()
        }

        def count_where(where: dict[str, Any]) -> int:
            total = 0
            scan_offset = 0
            page_size = 1000
            while True:
                payload = col.get(
                    where=where,
                    include=[],
                    limit=page_size,
                    offset=scan_offset,
                )
                ids = list(payload.get("ids") or [])
                total += len(ids)
                if len(ids) < page_size:
                    break
                scan_offset += len(ids)
            return total

        # Plain work-only browsing can stay fully delegated to Chroma. Counting
        # a filtered Work still pages ids only instead of materializing all of
        # that Work's metadata.
        if not filters and not sort_field:
            where = {"work": work} if work else None
            kwargs: dict[str, Any] = {
                "limit": limit,
                "offset": offset,
                "include": ["documents", "metadatas"],
            }
            if where:
                kwargs["where"] = where
            payload = col.get(**kwargs)
            count = count_where(where) if where else col.count()
            return {
                "records": self._decode_result(
                    payload,
                    include_updates=include_updates,
                ),
                "count": count,
                "limit": limit,
                "offset": offset,
                "work": work,
                "sort_field": sort_field,
                "sort_dir": sort_dir,
                "filters": filters,
            }

        def searchable(value: Any) -> str:
            if value is None:
                return ""
            if isinstance(value, (list, tuple, set)):
                return " ".join(searchable(item) for item in value)
            if isinstance(value, dict):
                return " ".join(
                    f"{key} {searchable(item)}"
                    for key, item in value.items()
                )
            return str(value)

        reverse = str(sort_dir).lower() == "desc"

        def sort_value(record: dict[str, Any]) -> tuple[int, int, Any]:
            value = record.get(sort_field) if sort_field else None
            if value is None:
                return (1, 2, "")
            if isinstance(value, bool):
                return (0, 0, 1.0 if value else 0.0)
            if isinstance(value, (int, float)):
                return (0, 0, float(value))
            return (0, 1, searchable(value).casefold())

        scan_kwargs: dict[str, Any] = {
            "include": ["documents", "metadatas"],
        }
        if work:
            scan_kwargs["where"] = {"work": work}

        scan_offset = 0
        page_size = 512
        matched_count = 0
        page_records: list[dict[str, Any]] = []
        sorted_window: list[dict[str, Any]] = []
        window_end = max(0, int(offset)) + max(0, int(limit))

        while True:
            payload = col.get(
                **scan_kwargs,
                limit=page_size,
                offset=scan_offset,
            )
            ids = list(payload.get("ids") or [])
            if not ids:
                break

            records = self._decode_result(
                payload,
                include_updates=include_updates,
            )
            for field, query in filters.items():
                needle = query.casefold().strip()
                records = [
                    record
                    for record in records
                    if needle in searchable(record.get(field)).casefold()
                ]

            previous_count = matched_count
            matched_count += len(records)
            if sort_field:
                if window_end:
                    sorted_window.extend(records)
                    sorted_window.sort(key=sort_value, reverse=reverse)
                    if len(sorted_window) > window_end:
                        del sorted_window[window_end:]
            elif records and window_end > offset:
                local_start = max(0, int(offset) - previous_count)
                local_end = min(
                    len(records),
                    window_end - previous_count,
                )
                if local_start < local_end:
                    page_records.extend(records[local_start:local_end])

            scan_offset += len(ids)
            if len(ids) < page_size:
                break

        if sort_field:
            page_records = sorted_window[offset:offset + limit]

        return {
            "records": page_records,
            "count": matched_count,
            "limit": limit,
            "offset": offset,
            "work": work,
            "sort_field": sort_field,
            "sort_dir": sort_dir,
            "filters": filters,
        }

    def list_works(self, store: str) -> list[str]:
        return [item["work"] for item in self.work_stats(store)]

    def research_filter_inventory(self, names: list[str]) -> dict[str, Any]:
        from .research_filter_catalog import indexed_filter_inventory

        collections = [self._collection(name) for name in dict.fromkeys(names)]
        key = tuple((str(getattr(col, "id", name)), col.count()) for name, col in zip(dict.fromkeys(names), collections))
        epoch = getattr(self, "_research_filter_epoch", 0)
        cache = getattr(self, "_research_filter_cache", None)
        if cache is None:
            cache = self._research_filter_cache = {}
        cached = cache.get(key)
        if cached and time.monotonic() - cached[0] < 30:
            return copy.deepcopy(cached[1])
        result = indexed_filter_inventory(collections)
        if epoch == getattr(self, "_research_filter_epoch", 0):
            if len(cache) >= 8:
                cache.clear()
            cache[key] = (time.monotonic(), result)
        return copy.deepcopy(result)

    def research_scope_inventory(self, names: Sequence[str]) -> list[dict[str, Any]]:
        """Return compact Work/author scope labels without loading source documents.

        Research scope inference runs on every ordinary Research request. Calling
        work_stats() there is pathological because that method intentionally loads
        every document to compute word counts. This inventory reads only Chroma
        metadata in bounded pages and caches the small result until a collection
        mutation invalidates it.
        """

        unique_names = [
            str(name).strip()
            for name in dict.fromkeys(names)
            if str(name).strip()
        ]
        if not unique_names:
            return []

        collections = [self._collection(name) for name in unique_names]
        epoch = int(getattr(self, "_research_filter_epoch", 0))
        key = (
            epoch,
            tuple(
                str(getattr(collection, "id", name))
                for name, collection in zip(unique_names, collections)
            ),
        )
        cache = getattr(self, "_research_scope_cache", None)
        if cache is None:
            cache = self._research_scope_cache = {}
        cached = cache.get(key)
        if cached is not None:
            return copy.deepcopy(cached)

        from .research_semantics import source_author, source_work_label

        works: dict[str, set[str]] = {}
        page_size = max(1, min(int(settings.api_batch_size), 1000))
        for collection in collections:
            offset = 0
            while True:
                payload = collection.get(
                    include=["metadatas"],
                    limit=page_size,
                    offset=offset,
                )
                metadatas = payload.get("metadatas") or []
                if not metadatas:
                    break
                for metadata in metadatas:
                    raw_metadata = metadata or {}
                    # Chroma returns the whole metadata object even when documents
                    # are excluded. Decode only the fields needed for scope routing;
                    # audit histories and unrelated JSON metadata can themselves be
                    # large enough to create avoidable per-run allocation spikes.
                    record = decode_metadata({
                        field: raw_metadata[field]
                        for field in (
                            "work",
                            "document_author",
                            "field_assertions",
                            "current_field_assertions",
                        )
                        if field in raw_metadata
                    })
                    work = source_work_label(record)
                    if not work:
                        continue
                    authors = works.setdefault(work, set())
                    author = source_author(record)
                    if author:
                        authors.add(author)
                offset += len(metadatas)
                if len(metadatas) < page_size:
                    break

        result = [
            {
                "scope_label": work,
                "source_authors": sorted(authors),
            }
            for work, authors in sorted(
                works.items(),
                key=lambda item: item[0].casefold(),
            )
        ]
        if len(cache) >= 8:
            cache.clear()
        cache[key] = result
        return copy.deepcopy(result)

    def work_stats(self, store: str) -> list[dict[str, Any]]:
        """Aggregate Work metadata without a collection-sized temporary payload.

        Only one value per Work/field is needed to decide whether that field is
        uniform or mixed. Keep that compact state while scanning Chroma in
        bounded pages instead of retaining every document and every distinct
        metadata value at once.
        """

        col = self._collection(store)
        fields = (
            "document_author",
            "year",
            "publication_year",
            "publisher",
            "publication_place",
            "translator",
            "edition",
            "isbn",
            "document_language",
            "original_language",
            "canonical_work_id",
            "full_citation",
            "cover_url",
        )
        grouped: dict[str, dict[str, Any]] = {}
        offset = 0
        page_size = 512

        while True:
            payload = col.get(
                include=["metadatas", "documents"],
                limit=page_size,
                offset=offset,
            )
            ids = list(payload.get("ids") or [])
            metadatas = list(payload.get("metadatas") or [])
            documents = list(payload.get("documents") or [])
            if not ids:
                break

            for index, metadata in enumerate(metadatas):
                decoded = decode_metadata(metadata or {})
                value = decoded.get("work")
                if value is None or not str(value).strip():
                    continue
                key = str(value)
                item = grouped.setdefault(
                    key,
                    {
                        "work": key,
                        "count": 0,
                        "total_words": 0,
                        "_values": {},
                        "_mixed": set(),
                    },
                )
                item["count"] += 1
                document = documents[index] if index < len(documents) else ""
                item["total_words"] += len(str(document or "").split())

                values = item["_values"]
                mixed = item["_mixed"]
                for field in fields:
                    if field in mixed:
                        continue
                    field_value = decoded.get(field)
                    if field_value is None or not str(field_value).strip():
                        continue
                    try:
                        token = json.dumps(
                            field_value,
                            ensure_ascii=False,
                            sort_keys=True,
                        )
                    except TypeError:
                        token = json.dumps(str(field_value), ensure_ascii=False)
                    prior = values.get(field)
                    if prior is None:
                        values[field] = token
                    elif prior != token:
                        values.pop(field, None)
                        mixed.add(field)

            offset += len(ids)
            if len(ids) < page_size:
                break

        output: list[dict[str, Any]] = []
        for work in sorted(grouped, key=str.casefold):
            item = grouped[work]
            result = {
                "work": work,
                "count": item["count"],
                "total_words": int(item.get("total_words") or 0),
                "average_record_length": round(
                    (item.get("total_words") or 0) / item["count"]
                )
                if item["count"]
                else 0,
            }
            for field in fields:
                if field in item["_mixed"]:
                    result[f"{field}_mixed"] = True
                elif field in item["_values"]:
                    result[field] = json.loads(item["_values"][field])
            output.append(result)
        return output

    @staticmethod
    def _flatten_language_values(value: Any) -> list[str]:
        output: list[str] = []
        if value is None:
            return output
        if isinstance(value, list):
            for item in value:
                output.extend(ChromaStore._flatten_language_values(item))
            return output
        if isinstance(value, dict):
            for item in value.values():
                output.extend(ChromaStore._flatten_language_values(item))
            return output
        return [str(value)]

    @classmethod
    def _record_language_codes(cls, value: Any) -> set[str]:
        codes: set[str] = set()
        for raw in cls._flatten_language_values(value):
            normalized = cls._normalize_language_code(raw)
            if normalized:
                codes.add(normalized)
        return codes

    @_notes_collection_change()
    def derive_language_stores(
        self,
        source_name: str,
        *,
        en_name: str | None = None,
        fr_name: str | None = None,
        overwrite: bool = True,
    ) -> dict[str, Any]:
        source = self._collection(source_name)
        _, source_role, _ = self._language_spec(source)
        lowered = source_name.casefold()
        looks_derived = any(
            lowered.endswith(suffix)
            for suffix in (
                "_en", "-en", "_fr", "-fr",
                "_en_us", "-en_us", "_en_gb", "-en_gb",
                "_fr_fr", "-fr_fr",
            )
        )
        if source_role == "language" or looks_derived:
            raise ValueError(
                "Language collections cannot be used to generate further "
                "language collections. Select a primary/general source collection."
            )

        names = {
            "en": (en_name or f"{source_name}_en").strip(),
            "fr": (fr_name or f"{source_name}_fr").strip(),
        }
        if any(not value for value in names.values()):
            raise ValueError("Derived collection names cannot be empty.")
        if len(set(names.values())) != 2:
            raise ValueError("English and French collection names must differ.")
        if source_name in set(names.values()):
            raise ValueError("Derived collection names must differ from the source.")

        existing = {
            item.name if hasattr(item, "name") else str(item)
            for item in self.client.list_collections()
        }

        for target in names.values():
            if target in existing:
                if not overwrite:
                    raise ValueError(
                        f"Collection {target!r} already exists. Enable overwrite "
                        "or choose another name."
                    )
                self.client.delete_collection(name=target)

        source_metadata = dict(source.metadata or {})
        targets: dict[str, Any] = {}
        for code, name in names.items():
            metadata = dict(source_metadata)
            metadata[self._ROLE_KEY] = "language"
            metadata[self._SOURCE_KEY] = source_name
            metadata[self._LANG_KEY] = json.dumps([code])
            targets[code] = self.client.get_or_create_collection(
                name=name,
                metadata=metadata,
            )

        totals = {"en": 0, "fr": 0, "skipped": 0}
        batch_size = max(1, settings.api_batch_size)
        source_count = source.count()

        for offset in range(0, source_count, batch_size):
            payload = source.get(
                limit=batch_size,
                offset=offset,
                include=["documents", "metadatas", "embeddings"],
            )
            ids = payload.get("ids") or []
            documents = payload.get("documents") or []
            metadatas = payload.get("metadatas") or []
            embeddings = payload.get("embeddings")
            embeddings_list = (
                embeddings.tolist()
                if hasattr(embeddings, "tolist")
                else embeddings
            ) or []

            buckets: dict[str, dict[str, list[Any]]] = {
                code: {
                    "ids": [],
                    "documents": [],
                    "metadatas": [],
                    "embeddings": [],
                }
                for code in targets
            }

            for index, chroma_id in enumerate(ids):
                metadata = metadatas[index] if index < len(metadatas) else {}
                decoded = decode_metadata(metadata or {})
                language_value = decoded.get("document_language")
                if language_value is None:
                    language_value = decoded.get("document_languages")
                codes = self._record_language_codes(language_value)

                matched = False
                for code in ("en", "fr"):
                    if code not in codes:
                        continue
                    matched = True
                    bucket = buckets[code]
                    bucket["ids"].append(chroma_id)
                    bucket["documents"].append(
                        documents[index] if index < len(documents) else ""
                    )
                    bucket["metadatas"].append(metadata)
                    if index >= len(embeddings_list):
                        raise RuntimeError(
                            "Source collection did not return embeddings required "
                            "for language-store derivation."
                        )
                    bucket["embeddings"].append(embeddings_list[index])
                    totals[code] += 1

                if not matched:
                    totals["skipped"] += 1

            for code, target in targets.items():
                bucket = buckets[code]
                if not bucket["ids"]:
                    continue
                target.upsert(
                    ids=bucket["ids"],
                    documents=bucket["documents"],
                    metadatas=bucket["metadatas"],
                    embeddings=bucket["embeddings"],
                )

        return {
            "source": source_name,
            "source_count": source_count,
            "collections": {
                code: {
                    "name": names[code],
                    "count": totals[code],
                    "language_codes": [code],
                }
                for code in ("en", "fr")
            },
            "skipped": totals["skipped"],
        }

    @staticmethod
    def _response_cache_embedding(
        text: str,
        dimensions: int = 64,
    ) -> list[float]:
        """Deterministic local cache vector; no embedding service required."""
        vector = [0.0] * dimensions
        tokens = re.findall(r"\w+", str(text or "").casefold())
        for token in tokens:
            digest = hashlib.blake2b(
                token.encode("utf-8"),
                digest_size=16,
            ).digest()
            bucket = int.from_bytes(
                digest[:4],
                "little",
            ) % dimensions
            sign = -1.0 if digest[4] & 1 else 1.0
            vector[bucket] += sign
        norm = sum(value * value for value in vector) ** 0.5
        if norm == 0:
            vector[0] = 1.0
            return vector
        return [value / norm for value in vector]

    @staticmethod
    def _is_missing_collection_error(exc: Exception) -> bool:
        """Recognize an absent collection without conflating it with storage failure."""
        name = exc.__class__.__name__.casefold()
        message = str(exc).casefold()
        return (
            name in {"notfounderror", "invalidcollectionexception"}
            or ("collection" in message and ("not found" in message or "does not exist" in message))
        )

    @staticmethod
    def _is_query_capability_error(exc: Exception) -> bool:
        """Return True only for query-shape/capability failures with a safe scan fallback."""
        if isinstance(exc, (TypeError, ValueError)):
            return True
        name = exc.__class__.__name__.casefold()
        message = str(exc).casefold()
        if name in {"invalidargumenterror", "invalidwhereerror"}:
            return True
        mentions_feature = any(token in message for token in ("where_document", "$contains", "limit"))
        mentions_capability = any(token in message for token in ("unsupported", "not supported", "invalid", "unexpected"))
        return mentions_feature and mentions_capability

    def get_legacy_response_summaries(self, owner: str, *, limit: int = 200, offset: int = 0) -> dict[str, Any]:
        """Owner-scoped, bounded metadata scan; never decode answer/evidence payloads."""
        try:
            collection = self.client.get_collection(name=self._RESPONSE_CACHE_STORAGE)
        except Exception as exc:
            if self._is_missing_collection_error(exc):
                return {"records": [], "scanned": 0}
            raise
        payload = collection.get(where={"owner": owner}, include=["metadatas"], limit=limit, offset=offset)
        metadata = payload.get("metadatas") or []
        summaries = []
        for storage_id, item in zip(payload.get("ids") or [], metadata, strict=True):
            item = item or {}
            if item.get("owner") != owner or item.get("research_thread"):
                continue
            if not item.get("question") or not item.get("response_id"):
                continue
            summaries.append({
                "record_id": item.get("record_id") or storage_id,
                "question": item["question"], "run_id": item["response_id"],
                "created_at": item.get("created_at"), "instructions": item.get("instructions"),
            })
        return {"records": summaries, "scanned": len(metadata)}

    def _response_cache_collection(self) -> Any | None:
        """Open the response-cache collection without materializing its records."""

        try:
            return self.client.get_collection(name=self._RESPONSE_CACHE_STORAGE)
        except Exception as exc:
            if self._is_missing_collection_error(exc):
                return None
            raise RuntimeError(f"Could not open response-cache collection: {exc}") from exc

    def response_cache_count(self) -> int:
        """Return the saved-response count without reading response payloads."""

        collection = self._response_cache_collection()
        return int(collection.count()) if collection is not None else 0

    def iter_response_cache_records(
        self,
        *,
        page_size: int = 100,
    ) -> Iterator[dict[str, Any]]:
        """Yield saved responses in bounded Chroma pages.

        Maintenance jobs do not need the Response Library sort order. Streaming
        directly from Chroma prevents cache-wide grading from hydrating every
        answer, evidence packet, and metadata object at once.
        """

        collection = self._response_cache_collection()
        if collection is None:
            return
        bounded_page = max(1, min(1000, int(page_size)))
        offset = 0
        while True:
            payload = collection.get(
                include=["documents", "metadatas"],
                limit=bounded_page,
                offset=offset,
            )
            ids = list(payload.get("ids") or [])
            if not ids:
                break
            for record in self._decode_result(payload):
                yield compact_nested_record_payloads(record)
            offset += len(ids)
            if len(ids) < bounded_page:
                break

    def get_response_cache_records(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        query: str | None = None,
    ) -> dict[str, Any]:
        """Read one Response Library page without hydrating the whole cache.

        Chroma does not expose an order-by-created-at query. Scan metadata in
        bounded pages, retain only the newest ``offset + limit`` identifiers,
        then hydrate just the requested page. The large answer/evidence payloads
        therefore never scale with total response-cache size.
        """

        bounded_limit = max(1, int(limit))
        bounded_offset = max(0, int(offset))
        collection = self._response_cache_collection()
        if collection is None:
            return {
                "records": [],
                "count": 0,
                "total": 0,
                "limit": bounded_limit,
                "offset": bounded_offset,
                "query": query or "",
                "exists": False,
            }

        try:
            total = int(collection.count())
            needle = str(query or "").strip().casefold()
            keep_count = min(total, bounded_offset + bounded_limit)
            newest: list[tuple[str, str]] = []
            match_count = 0
            scan_offset = 0
            scan_page = 512

            while scan_offset < total:
                batch_limit = min(scan_page, total - scan_offset)
                payload = collection.get(
                    include=["metadatas"],
                    limit=batch_limit,
                    offset=scan_offset,
                )
                ids = list(payload.get("ids") or [])
                metadatas = list(payload.get("metadatas") or [])
                if not ids:
                    break
                for index, chroma_id in enumerate(ids):
                    metadata = metadatas[index] if index < len(metadatas) else {}
                    metadata = metadata or {}
                    if needle and needle not in str(metadata.get("question") or "").casefold():
                        continue
                    match_count += 1
                    if keep_count <= 0:
                        continue
                    item = (
                        str(metadata.get("created_at") or metadata.get("updated_at") or ""),
                        str(chroma_id),
                    )
                    if len(newest) < keep_count:
                        heapq.heappush(newest, item)
                    elif item > newest[0]:
                        heapq.heapreplace(newest, item)
                scan_offset += len(ids)
                if len(ids) < batch_limit:
                    break

            selected_ids = [
                chroma_id
                for _created_at, chroma_id in sorted(newest, reverse=True)[
                    bounded_offset:bounded_offset + bounded_limit
                ]
            ]
            if selected_ids:
                payload = collection.get(
                    ids=selected_ids,
                    include=["documents", "metadatas"],
                )
                by_id = {
                    str(record.get("_chroma_id") or record.get("record_id") or ""): record
                    for record in self._decode_result(payload)
                }
                page = [
                    compact_nested_record_payloads(by_id[chroma_id])
                    for chroma_id in selected_ids
                    if chroma_id in by_id
                ]
            else:
                page = []
        except Exception as exc:
            raise RuntimeError(f"Could not read response-cache records: {exc}") from exc

        return {
            "records": page,
            "count": match_count,
            "total": total,
            "limit": bounded_limit,
            "offset": bounded_offset,
            "query": query or "",
            "exists": True,
        }

    @_notes_collection_change("response_library")
    def ensure_response_cache(self) -> dict[str, Any]:
        try:
            collection = self.client.get_collection(name=self._RESPONSE_CACHE_STORAGE)
            return self._public_store(collection)
        except Exception as exc:
            if not self._is_missing_collection_error(exc):
                raise RuntimeError(f"Could not inspect response-cache collection: {exc}") from exc
            return self.create_store(
                self._RESPONSE_CACHE_PUBLIC,
                embedding_provider="precomputed",
                embedding_model="derridai-response-cache-hash-v1",
                embedding_dimension=64,
                distance_metric="cosine",
                language_codes=[],
                collection_role="general",
                metadata={
                    "derridai_system_collection": "response_cache",
                    "derridai_cache_embedding": "deterministic-hash-vector-v1",
                },
            )

    @_notes_collection_change("response_library")
    def cache_rag_response(
        self,
        *,
        job_id: str,
        request: dict[str, Any],
        result: dict[str, Any],
        created_at: str,
        owner: str | None = None,
    ) -> dict[str, Any]:
        self.ensure_response_cache()
        record_id = f"rag-response::{job_id}"
        evidence = compact_nested_record_payloads(result.get("evidence") or [])
        compact_request = compact_nested_record_payloads(request)
        compact_evidence = [
            {
                "evidence_id": item.get("evidence_id"),
                "record_id": (item.get("record") or {}).get("record_id"),
                "work": (item.get("record") or {}).get("work"),
                "inline_citation": item.get("inline_citation"),
                "collection": item.get("collection"),
                "rerank_score": item.get("rerank_score"),
            }
            for item in evidence
        ]
        record = {
            "record_id": record_id,
            "response_id": job_id,
            "response_type": "rag",
            "owner": owner,
            "research_thread": result.get("research_thread"),
            "pipeline": result.get("pipeline"),
            "prompt_contract": result.get("prompt_contract"),
            "query_contract": result.get("query_contract"),
            "question": result.get("prompt") or request.get("prompt") or "",
            "instructions": request.get("instructions") or "",
            "text": result.get("answer") or "",
            "raw_answer": result.get("raw_answer") or "",
            "provider": result.get("provider") or request.get("provider"),
            "model": result.get("model") or request.get("model"),
            "source_collection": request.get("source_collection"),
            "collections": result.get("collections") or [],
            "query_metadata": result.get("query_metadata") or {},
            "retrieval": result.get("retrieval") or {},
            "pipeline_stages": result.get("stages") or [],
            "warnings": result.get("warnings") or [],
            "evidence_summary": compact_evidence,
            "evidence": evidence,
            "evidence_count": len(evidence),
            "elapsed_seconds": result.get("elapsed_seconds"),
            "rag_request": compact_request,
            "created_at": created_at,
            "updated_at": created_at,
            "grade": None,
            # Response-cache vectors are local/deterministic. The cache remains
            # writable even when the corpus embedding service is offline.
            "embedding": self._response_cache_embedding(
                result.get("answer") or ""
            ),
        }
        payload = self.upsert_many(
            "_response_cache",
            [record],
            document_field="text",
            id_field="record_id",
        )
        return {
            "store": "_response_cache",
            "record_id": record_id,
            "count": payload.get("count"),
        }

    @_notes_collection_change("response_library")
    def update_response_cache_grade(
        self,
        response_record_id: str,
        grade: dict[str, Any],
        *,
        provider: str | None = None,
        model: str | None = None,
        generation_provider: str | None = None,
        generation_model: str | None = None,
    ) -> dict[str, Any]:
        try:
            collection = self.client.get_collection(name=self._RESPONSE_CACHE_STORAGE)
            payload = collection.get(
                ids=[response_record_id],
                include=["documents", "metadatas"],
            )
            decoded = self._decode_result(payload)
        except Exception as exc:
            raise ValueError("Cached RAG response was not found.") from exc
        if not decoded:
            raise ValueError("Cached RAG response was not found.")
        record = dict(decoded[0])
        clean = dict(record)
        chroma_id = str(clean.pop("_chroma_id", response_record_id))
        graded_at = datetime.now(UTC).isoformat()
        entry = {
            "graded_at": graded_at,
            "provider": provider,
            "model": model,
            "generation_provider": generation_provider or clean.get("provider"),
            "generation_model": generation_model or clean.get("model"),
            "same_model_as_generation": bool(
                model
                and (generation_model or clean.get("model"))
                and str(model) == str(generation_model or clean.get("model"))
            ),
            "result": grade,
        }
        history = list(clean.get("grades") or [])
        history.append(entry)
        clean["grades"] = history[-50:]
        clean["grade"] = grade
        clean["latest_grade"] = entry
        clean["updated_at"] = graded_at
        metadata = encode_metadata(
            clean,
            document_field="text",
            embedding_field="embedding",
        )
        metadata["_record_id"] = str(clean.get("record_id") or response_record_id)
        metadata["_document_field"] = "text"
        # Grade updates only change metadata. Supplying ``documents`` here makes
        # Chroma invoke the collection embedding function; the response cache uses
        # deterministic 64-D precomputed vectors, while Chroma's default embedding
        # function is 384-D. Metadata-only updates preserve the existing cache
        # vector and avoid dimension mismatch failures during RAG grading.
        collection.update(
            ids=[chroma_id],
            metadatas=[metadata],
        )
        return clean

    def export_site_projection(
        self,
        store: str,
        works: Sequence[str],
    ) -> dict[str, Any]:
        """Export selected Works with their existing vectors for a static research site.

        This is a publication projection, not a new authoritative corpus. Records are
        decoded from the collection exactly as ordinary reads are, while embeddings
        remain a separate derived payload so callers cannot mistake them for scholarly
        Record metadata.
        """
        selected = {str(work).strip() for work in works if str(work).strip()}
        collection = self._collection(store)
        total = collection.count()
        output: list[dict[str, Any]] = []
        batch_size = min(1000, max(1, settings.api_batch_size * 4))
        for offset in range(0, total, batch_size):
            payload = collection.get(
                limit=min(batch_size, total - offset),
                offset=offset,
                include=["documents", "metadatas", "embeddings"],
            )
            ids = list(payload.get("ids") or [])
            documents = list(payload.get("documents") or [])
            metadatas = list(payload.get("metadatas") or [])
            raw_embeddings = payload.get("embeddings")
            if hasattr(raw_embeddings, "tolist"):
                raw_embeddings = raw_embeddings.tolist()
            embeddings = list(raw_embeddings or [])
            for index, chroma_id in enumerate(ids):
                metadata = decode_metadata(
                    metadatas[index] if index < len(metadatas) else {}
                )
                if selected and str(metadata.get("work") or "") not in selected:
                    continue
                document_field = metadata.pop("_document_field", "text")
                logical_id = metadata.pop("_record_id", None)
                record = dict(metadata)
                if logical_id is not None and "record_id" not in record:
                    record["record_id"] = logical_id
                record[document_field] = (
                    documents[index] if index < len(documents) else ""
                )
                record["_chroma_id"] = chroma_id
                output.append(
                    {
                        "record": compact_record_payload(record, include_updates=False),
                        "embedding": (
                            embeddings[index] if index < len(embeddings) else None
                        ),
                    }
                )
        return {"store": self._public_store(collection), "records": output}


    def export_records(
        self,
        store: str,
        *,
        work: str | None = None,
    ) -> list[dict[str, Any]]:
        total = self.get_records(
            store,
            limit=1,
            offset=0,
            work=work,
            include_updates=True,
        )["count"]
        output: list[dict[str, Any]] = []
        batch_size = min(1000, max(1, settings.api_batch_size * 4))
        for offset in range(0, total, batch_size):
            page = self.get_records(
                store,
                limit=batch_size,
                offset=offset,
                work=work,
                include_updates=True,
            )
            for record in page["records"]:
                clean = dict(record)
                clean.pop("_chroma_id", None)
                output.append(clean)
        return output

    @staticmethod
    def _backup_jsonable(value: Any) -> Any:
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        if isinstance(value, dict):
            return {
                str(key): ChromaStore._backup_jsonable(item)
                for key, item in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [ChromaStore._backup_jsonable(item) for item in value]
        if hasattr(value, "tolist"):
            return ChromaStore._backup_jsonable(value.tolist())
        return str(value)

    def write_logical_backup(self, root: Path) -> list[dict[str, Any]]:
        """Write a portable, embedding-preserving Chroma snapshot under root."""
        chroma_root = root / "chroma"
        chroma_root.mkdir(parents=True, exist_ok=True)
        inventory: list[dict[str, Any]] = []
        collections = sorted(
            self.client.list_collections(),
            key=lambda item: (item.name if hasattr(item, "name") else str(item)).casefold(),
        )
        for index, item in enumerate(collections, start=1):
            name = item.name if hasattr(item, "name") else str(item)
            collection = self.client.get_collection(name=name)
            count = collection.count()
            file_name = f"collection-{index:05d}.jsonl"
            file_path = chroma_root / file_name
            raw_metadata = self._backup_jsonable(dict(collection.metadata or {}))
            raw_configuration = self._backup_jsonable(
                getattr(collection, "configuration", None)
            )
            with file_path.open("w", encoding="utf-8") as handle:
                for offset in range(0, count, 1000):
                    payload = collection.get(
                        limit=min(1000, count - offset),
                        offset=offset,
                        include=["documents", "metadatas", "embeddings"],
                    )
                    ids = list(payload.get("ids") or [])
                    docs = list(payload.get("documents") or [])
                    metas = list(payload.get("metadatas") or [])
                    embeddings = payload.get("embeddings")
                    if embeddings is None:
                        embeddings = [None] * len(ids)
                    else:
                        embeddings = self._backup_jsonable(embeddings)
                    for row, chroma_id in enumerate(ids):
                        record = {
                            "id": str(chroma_id),
                            "document": docs[row] if row < len(docs) else None,
                            "metadata": metas[row] if row < len(metas) else None,
                            "embedding": embeddings[row] if row < len(embeddings) else None,
                        }
                        handle.write(json.dumps(
                            self._backup_jsonable(record),
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ) + "\n")
            inventory.append({
                "name": self._public_collection_name(collection),
                "storage_name": name,
                "count": count,
                "metadata": raw_metadata,
                "configuration": raw_configuration,
                "file": f"chroma/{file_name}",
                "public": self._public_store(collection),
            })
        return inventory

    @staticmethod
    def _flush_logical_restore_batch(
        collection: Any,
        name: str,
        ids: list[str],
        docs: list[str | None],
        metas: list[dict[str, Any] | None],
        embeddings: list[list[float] | None],
    ) -> None:
        if not ids:
            return
        grouped: dict[tuple[bool, bool, bool], list[int]] = {}
        for row_index in range(len(ids)):
            key = (
                docs[row_index] is not None,
                metas[row_index] is not None,
                embeddings[row_index] is not None,
            )
            grouped.setdefault(key, []).append(row_index)
        for (has_doc, has_meta, has_embedding), indexes in grouped.items():
            kwargs: dict[str, Any] = {
                "ids": [ids[index] for index in indexes],
            }
            if has_doc:
                kwargs["documents"] = [docs[index] for index in indexes]
            if has_meta:
                kwargs["metadatas"] = [metas[index] for index in indexes]
            if has_embedding:
                kwargs["embeddings"] = [embeddings[index] for index in indexes]
            elif has_doc:
                raise ValueError(
                    f"Collection {name!r} backup row is missing its stored embedding; "
                    "restore refuses to silently re-embed it."
                )
            collection.add(**kwargs)
        ids.clear()
        docs.clear()
        metas.clear()
        embeddings.clear()

    @_notes_collection_change("response_library")
    def restore_logical_backup(
        self,
        root: Path,
        inventory: list[dict[str, Any]],
        *,
        replace: bool = True,
    ) -> dict[str, Any]:
        """Restore a logical Chroma snapshot, preserving stored embeddings exactly."""
        if replace:
            self.nuke()
        restored: list[dict[str, Any]] = []
        for entry in inventory:
            public_name = str(entry.get("name") or "").strip()
            name = str(entry.get("storage_name") or self._storage_name(public_name)).strip()
            relative_file = str(entry.get("file") or "").strip()
            if not name or not public_name or not relative_file:
                raise ValueError("Backup collection entry is missing name/file.")
            file_path = (root / relative_file).resolve()
            if not file_path.is_relative_to(root.resolve()) or not file_path.exists():
                raise ValueError(f"Backup collection payload is missing or unsafe: {relative_file}")
            metadata = entry.get("metadata")
            if metadata is not None and not isinstance(metadata, dict):
                raise ValueError(f"Collection metadata for {name!r} is invalid.")
            create_kwargs: dict[str, Any] = {
                "name": name,
                "metadata": metadata or None,
            }
            configuration = entry.get("configuration")
            if isinstance(configuration, dict) and configuration:
                create_kwargs["configuration"] = configuration
            try:
                collection = self.client.create_collection(**create_kwargs)
            except TypeError:
                # Chroma versions within the supported 1.x range do not all
                # expose collection configuration through the same constructor.
                create_kwargs.pop("configuration", None)
                collection = self.client.create_collection(**create_kwargs)
            ids: list[str] = []
            docs: list[str | None] = []
            metas: list[dict[str, Any] | None] = []
            embeddings: list[list[float] | None] = []

            with file_path.open("r", encoding="utf-8") as handle:
                for line_number, line in enumerate(handle, start=1):
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError as exc:
                        raise ValueError(
                            f"Invalid JSON in {relative_file} line {line_number}."
                        ) from exc
                    chroma_id = str(row.get("id") or "").strip()
                    if not chroma_id:
                        raise ValueError(
                            f"Missing Chroma ID in {relative_file} line {line_number}."
                        )
                    embedding = row.get("embedding")
                    if embedding is not None:
                        embedding = [float(value) for value in embedding]
                    ids.append(chroma_id)
                    docs.append(row.get("document"))
                    metas.append(row.get("metadata"))
                    embeddings.append(embedding)
                    if len(ids) >= 500:
                        self._flush_logical_restore_batch(
                            collection, name, ids, docs, metas, embeddings
                        )
                self._flush_logical_restore_batch(collection, name, ids, docs, metas, embeddings)
            actual = collection.count()
            expected = int(entry.get("count") or 0)
            if expected != actual:
                raise ValueError(
                    f"Collection {name!r} restored {actual} records; expected {expected}."
                )
            restored.append(self._public_store(collection))
        return {"collections": restored, "count": len(restored)}

    @_notes_collection_change("response_library")
    def nuke(self) -> dict[str, Any]:
        names: list[str] = []
        mode = self.mode
        try:
            names = [
                collection.name if hasattr(collection, "name") else str(collection)
                for collection in self.client.list_collections()
            ]
            for name in names:
                self.client.delete_collection(name=name)
        except Exception as exc:
            # Embedded NUKE still has a filesystem wipe as the authority.
            # An HTTP server has no local catalog to delete; fail visibly.
            if mode != "embedded":
                raise RuntimeError(
                    f"Could not reset the Chroma server: {exc}"
                ) from exc
        # Release chromadb's process-wide, path-keyed System before wiping
        # files. chromadb keeps SQLite handles alive in a shared system cache
        # until the client is explicitly closed; garbage collection never
        # releases it. Reopening a wiped path under that stale System makes
        # every later write fail with "attempt to write a readonly database"
        # until the process restarts — NUKE and full-restore runs must not
        # leave a live embedded server that way. Clients without close()
        # (test doubles) are skipped; a failed close is logged and the wipe
        # still proceeds, since the filesystem wipe is authoritative.
        try:
            close = getattr(self._client, "close", None)
            if callable(close):
                close()
        except Exception:
            logger.warning(
                "Could not close the Chroma client before the NUKE wipe",
                exc_info=True,
            )
        self._client = None
        gc.collect()

        if mode != "embedded":
            return {
                "deleted_collections": len(names),
                "removed_paths": 0,
                "mode": mode,
                "path": None,
                "url": self._http_display(),
            }

        root = Path(self._path)
        removed_paths = 0
        for child in list(root.iterdir()) if root.exists() else []:
            if child.name == ".gitkeep":
                continue
            try:
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()
                removed_paths += 1
            except OSError:
                # Collection deletion is the authoritative reset; stale files are
                # non-fatal and can be removed after the API container stops.
                pass
        root.mkdir(parents=True, exist_ok=True)
        return {
            "deleted_collections": len(names),
            "removed_paths": removed_paths,
            "mode": "embedded",
            "path": self._path,
            "url": None,
        }

    def existing_ids(self, store: str, ids: list[str]) -> list[str]:
        col = self._collection(store)
        if not ids:
            return []
        found: list[str] = []
        for start in range(0, len(ids), 500):
            batch = ids[start:start + 500]
            payload = col.get(ids=batch, include=["metadatas"])
            found.extend(str(value) for value in (payload.get("ids") or []))
        return found

    def drift_report(
        self,
        store: str,
        items: list[dict[str, str]],
    ) -> dict[str, Any]:
        """Compare a compact source fingerprint set with the indexed collection.

        The browser sends only stable storage ids plus content fingerprints. The
        server owns the comparison, including rows that disappeared from the
        source. Rows without fingerprints are classified as modified and rebuilt.
        """
        col = self._collection(store)
        requested: dict[str, str] = {}
        for item in items:
            item_id = str(item.get("id") or "").strip()
            fingerprint = str(item.get("fingerprint") or "").strip()
            if item_id and fingerprint:
                requested[item_id] = fingerprint
        if not requested:
            raise ValueError("At least one source id and fingerprint is required.")

        indexed: dict[str, str | None] = {}
        ids = list(requested)
        for start in range(0, len(ids), 500):
            payload = col.get(ids=ids[start:start + 500], include=["metadatas"])
            for chroma_id, metadata in zip(
                payload.get("ids") or [],
                payload.get("metadatas") or [],
            ):
                raw = (metadata or {}).get(self._RECORD_FINGERPRINT_KEY) if isinstance(metadata, dict) else None
                indexed[str(chroma_id)] = str(raw).strip() if raw else None

        added = [item_id for item_id in ids if item_id not in indexed]
        modified = [
            item_id for item_id in ids
            if item_id in indexed and indexed[item_id] != requested[item_id]
        ]
        unchanged = len(ids) - len(added) - len(modified)

        source_ids = set(ids)
        removed: list[str] = []
        # Chroma's get API is paged here so drift checks remain bounded in memory
        # to identifiers rather than full records or embeddings.
        total = col.count()
        for offset in range(0, total, 5000):
            payload = col.get(limit=min(5000, total - offset), offset=offset, include=[])
            for chroma_id in payload.get("ids") or []:
                value = str(chroma_id)
                if value not in source_ids:
                    removed.append(value)

        source_hasher = hashlib.sha256()
        for item_id in sorted(requested):
            source_hasher.update(item_id.encode("utf-8", errors="replace"))
            source_hasher.update(b"\0")
            source_hasher.update(requested[item_id].encode("utf-8", errors="replace"))
            source_hasher.update(b"\n")
        source_snapshot_hash = source_hasher.hexdigest()
        manifest = self._manifest_spec(col)
        stale_count = len(added) + len(modified) + len(removed)
        return {
            "store_name": store,
            "source_count": len(requested),
            "indexed_count": total,
            "added": len(added),
            "modified": len(modified),
            "removed": len(removed),
            "unchanged": unchanged,
            "stale": bool(stale_count),
            "stale_count": stale_count,
            "source_snapshot_hash": source_snapshot_hash,
            "manifest_snapshot_hash": manifest.get("source_snapshot_hash"),
            "samples": {
                "added": added[:100],
                "modified": modified[:100],
                "removed": removed[:100],
            },
        }

    def get_record(
        self,
        store: str,
        chroma_id: str,
        *,
        include_updates: bool = False,
    ) -> dict[str, Any] | None:
        col = self._collection(store)
        payload = col.get(
            ids=[chroma_id],
            include=["documents", "metadatas"],
        )
        records = self._decode_result(payload, include_updates=include_updates)
        return records[0] if records else None

    @_notes_collection_change("corpus_records")
    def patch_existing(
        self,
        store: str,
        chroma_id: str,
        changes: dict[str, Any],
        *,
        audit_entries: list[dict[str, Any]] | None = None,
        document_field: str = "text",
        embedding_field: str = "embedding",
    ) -> dict[str, Any]:
        """Patch only changed record fields while preserving omitted data.

        The browser never needs to round-trip a complete record merely to edit
        one field. Audit history is appended server-side from small delta
        entries, avoiding the historical O(n) ``updates`` payload on every edit.
        """
        existing = self.get_record(store, chroma_id, include_updates=True)
        if existing is None:
            raise KeyError(f"Record {chroma_id!r} was not found.")
        merged = {
            key: value
            for key, value in existing.items()
            if key != "_chroma_id" and not key.startswith("_chroma_")
        }
        merged.update(changes or {})
        if audit_entries:
            history = list(merged.get("updates") or [])
            history.extend(audit_entries)
            merged["updates"] = history
        return self.update_existing(
            store,
            chroma_id,
            merged,
            document_field=document_field,
            embedding_field=embedding_field,
        )

    @_notes_collection_change("corpus_records")
    def delete_record(self, store: str, chroma_id: str) -> None:
        self._collection(store).delete(ids=[chroma_id])

    @_notes_collection_change("corpus_records")
    def delete_record_with_language_sync(self, store: str, chroma_id: str) -> dict[str, Any]:
        collection = self._collection(store)
        _, role, _ = self._language_spec(collection)
        self.delete_record(store, chroma_id)
        mirrored: list[str] = []
        if role == "primary":
            for child in self._language_children(store):
                self._collection(child["name"]).delete(ids=[chroma_id])
                mirrored.append(child["name"])
        return {"deleted": chroma_id, "mirrored_deletes": mirrored}

    UNTITLED_WORK = "(Untitled work)"

    @_notes_collection_change("corpus_records")
    def delete_work_with_language_sync(self, store: str, work: str) -> dict[str, Any]:
        """Delete every record whose decoded ``work`` metadata equals ``work``.

        Primary collections mirror the deletion into generated language children.
        Returning counts makes destructive UI feedback deterministic and allows the
        caller to distinguish an already-absent work from a successful removal.
        """
        collection = self._collection(store)
        _, role, _ = self._language_spec(collection)
        untitled = str(work) == self.UNTITLED_WORK

        def work_ids(target: Any) -> list[str]:
            if not untitled:
                payload = target.get(where={"work": str(work)}, include=["metadatas"])
                return [str(value) for value in (payload.get("ids") or [])]
            # The UI groups records that have no ``work`` under one placeholder name, and Chroma
            # cannot filter on an absent key, so scan for records whose work is missing or blank.
            payload = target.get(include=["metadatas"])
            found = []
            for chroma_id, meta in zip(payload.get("ids") or [], payload.get("metadatas") or []):
                decoded = decode_metadata(meta or {})
                if not str(decoded.get("work") or "").strip() or decoded.get("work") == self.UNTITLED_WORK:
                    found.append(str(chroma_id))
            return found

        ids = work_ids(collection)
        if ids:
            collection.delete(ids=ids)

        mirrored: dict[str, int] = {}
        if role == "primary":
            for child in self._language_children(store):
                child_collection = self._collection(child["name"])
                child_ids = work_ids(child_collection)
                if child_ids:
                    child_collection.delete(ids=child_ids)
                mirrored[child["name"]] = len(child_ids)
        return {
            "work": str(work),
            "deleted": len(ids),
            "mirrored_deletes": mirrored,
        }

    def record_size_stats(
        self,
        store: str,
        *,
        sample_size: int = 256,
    ) -> dict[str, int]:
        """Return a bounded robust Record-size sample for Research auto-sizing.

        This intentionally reads only document text, never embeddings or complete
        metadata. Results are cached until any vector-collection mutation.
        """

        col = self._collection(store)
        count = int(col.count())
        if count <= 0:
            return {"count": 0, "sample_count": 0, "median_record_chars": 0}

        bounded_sample = min(count, max(1, int(sample_size)))
        key = (str(store), count, bounded_sample)
        cached = self._record_size_cache.get(key)
        if cached is not None:
            return dict(cached)

        payload = col.get(limit=bounded_sample, include=["documents"])
        lengths = sorted(
            len(" ".join(str(document or "").split()))
            for document in (payload.get("documents") or [])
            if str(document or "").strip()
        )
        if not lengths:
            stats = {
                "count": count,
                "sample_count": 0,
                "median_record_chars": 0,
            }
        else:
            midpoint = len(lengths) // 2
            if len(lengths) % 2:
                median = lengths[midpoint]
            else:
                median = int(round((lengths[midpoint - 1] + lengths[midpoint]) / 2))
            stats = {
                "count": count,
                "sample_count": len(lengths),
                "median_record_chars": median,
            }
        self._record_size_cache[key] = stats
        return dict(stats)

    def document_records(
        self,
        store: str,
        source_document_id: str,
    ) -> list[dict[str, Any]]:
        """Load same-document Records with a bounded Chroma working page."""

        source_id = str(source_document_id or "").strip()
        if not source_id:
            return []
        col = self._collection(store)
        page_size = 512

        for field in ("source_document_id", "source_asset_id"):
            records: list[dict[str, Any]] = []
            offset = 0
            try:
                while True:
                    payload = col.get(
                        where={field: source_id},
                        include=["documents", "metadatas"],
                        limit=page_size,
                        offset=offset,
                    )
                    ids = list(payload.get("ids") or [])
                    if not ids:
                        break
                    records.extend(
                        self._decode_result(
                            payload,
                            include_updates=False,
                        )
                    )
                    offset += len(ids)
                    if len(ids) < page_size:
                        break
            except Exception as exc:
                if not self._is_query_capability_error(exc):
                    raise
                continue
            if records:
                return records
        return []

    def semantic_candidates(
        self,
        store: str,
        query: str,
        n_results: int,
        where: dict[str, Any] | None = None,
        where_document: dict[str, Any] | None = None,
        *,
        include_embeddings: bool = True,
    ) -> list[dict[str, Any]]:
        col = self._collection(store)
        count = col.count()
        if count == 0:
            return []
        provider, model = self._embedding_spec(col)
        distance_metric = self._distance_metric(col)
        vector = self.embeddings.embed_query(
            query,
            provider=provider,
            model=model,
        )
        include = ["documents", "metadatas", "distances"]
        if include_embeddings:
            include.append("embeddings")
        query_args: dict[str, Any] = {
            "query_embeddings": [vector],
            "n_results": min(max(1, n_results), count),
            "include": include,
        }
        if where:
            query_args["where"] = where
        if where_document:
            query_args["where_document"] = where_document
        payload = col.query(**query_args)
        ids = (payload.get("ids") or [[]])[0]
        documents = (payload.get("documents") or [[]])[0]
        metadatas = (payload.get("metadatas") or [[]])[0]
        distances = (payload.get("distances") or [[]])[0]
        embeddings = _first_embedding_batch(payload)
        output: list[dict[str, Any]] = []
        for index, chroma_id in enumerate(ids):
            meta = decode_metadata(
                metadatas[index] if index < len(metadatas) else {}
            )
            document_field = meta.pop("_document_field", "text")
            logical_id = meta.pop("_record_id", None)
            meta.pop(self._RECORD_FINGERPRINT_KEY, None)
            record = dict(meta)
            if logical_id is not None and "record_id" not in record:
                record["record_id"] = logical_id
            record[document_field] = (
                documents[index] if index < len(documents) else ""
            )
            record["_chroma_id"] = chroma_id
            record = compact_record_payload(record, include_updates=False)
            embedding = (
                embeddings[index]
                if index < len(embeddings)
                else None
            )
            output.append({
                "id": chroma_id,
                "record": record,
                "distance": (
                    float(distances[index])
                    if index < len(distances) and distances[index] is not None
                    else None
                ),
                "embedding": embedding if include_embeddings else None,
                "collection": store,
                "distance_metric": distance_metric,
                "relevance": distance_to_relevance(
                    distances[index] if index < len(distances) else None,
                    distance_metric,
                ),
            })
        return output

    def search(
        self,
        store: str,
        query: str,
        n_results: int,
        where: dict[str, Any] | None,
    ) -> list[dict[str, Any]]:
        col = self._collection(store)
        if col.count() == 0:
            return []
        provider, model = self._embedding_spec(col)
        vector = self.embeddings.embed_query(
            query,
            provider=provider,
            model=model,
        )
        payload = col.query(
            query_embeddings=[vector],
            n_results=min(n_results, col.count()),
            where=where,
            include=["documents", "metadatas", "distances"],
        )

        ids = (payload.get("ids") or [[]])[0]
        documents = (payload.get("documents") or [[]])[0]
        metadatas = (payload.get("metadatas") or [[]])[0]
        distances = (payload.get("distances") or [[]])[0]

        out = []
        for index, chroma_id in enumerate(ids):
            meta = decode_metadata(
                metadatas[index] if index < len(metadatas) else {}
            )
            document_field = meta.pop("_document_field", "text")
            logical_id = meta.pop("_record_id", None)
            record = dict(meta)
            if logical_id is not None and "record_id" not in record:
                record["record_id"] = logical_id
            record[document_field] = (
                documents[index] if index < len(documents) else ""
            )
            record["_chroma_id"] = chroma_id
            record = compact_record_payload(record, include_updates=False)
            out.append({
                "id": chroma_id,
                "distance": (
                    distances[index] if index < len(distances) else None
                ),
                "record": record,
            })
        return out

    @staticmethod
    def _cosine(a: list[float] | None, b: list[float] | None) -> float:
        """Compatibility wrapper around the shared cosine implementation."""

        return cosine_similarity(a, b)

    def mmr_candidates(
        self,
        store: str,
        query: str,
        fetch_k: int,
        where: dict[str, Any] | None = None,
        where_document: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Dense candidates with embeddings and metric-aware relevance, for MMR selection.

        Selection itself belongs to the store-search pipeline's ``select.mmr`` stage.
        """

        col = self._collection(store)
        count = col.count()
        if count == 0:
            return []

        provider, model = self._embedding_spec(col)
        distance_metric = self._distance_metric(col)
        query_vector = self.embeddings.embed_query(
            query,
            provider=provider,
            model=model,
        )
        query_args: dict[str, Any] = {
            "query_embeddings": [query_vector],
            "n_results": min(fetch_k, count),
            "include": ["documents", "metadatas", "distances", "embeddings"],
        }
        if where:
            query_args["where"] = where
        if where_document:
            query_args["where_document"] = where_document
        payload = col.query(**query_args)
        ids = (payload.get("ids") or [[]])[0]
        docs = (payload.get("documents") or [[]])[0]
        metas = (payload.get("metadatas") or [[]])[0]
        distances = (payload.get("distances") or [[]])[0]
        embeddings = _first_embedding_batch(payload)

        candidates: list[dict[str, Any]] = []
        for index, chroma_id in enumerate(ids):
            meta = decode_metadata(metas[index] if index < len(metas) else {})
            document_field = meta.pop("_document_field", "text")
            logical_id = meta.pop("_record_id", None)
            record = dict(meta)
            if logical_id is not None and "record_id" not in record:
                record["record_id"] = logical_id
            record[document_field] = docs[index] if index < len(docs) else ""
            record["_chroma_id"] = chroma_id
            record = compact_record_payload(record, include_updates=False)
            distance = distances[index] if index < len(distances) else None
            candidates.append(
                {
                    "id": chroma_id,
                    "distance": distance,
                    "distance_metric": distance_metric,
                    "relevance": distance_to_relevance(distance, distance_metric),
                    "record": record,
                    "embedding": embeddings[index] if index < len(embeddings) else None,
                }
            )

        return candidates

    def filter_search(
        self,
        store: str,
        n_results: int,
        where: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Return filter matches without decoding an unbounded native result set."""

        col = self._collection(store)
        where = where or {}
        contains_filters: dict[str, str] = {}
        native_where: dict[str, Any] = {}
        for field, value in where.items():
            if isinstance(value, dict) and "$contains" in value:
                contains_filters[field] = str(
                    value.get("$contains") or ""
                ).casefold()
            else:
                native_where[field] = value

        args: dict[str, Any] = {"include": ["documents", "metadatas"]}
        if native_where:
            args["where"] = native_where
        if not contains_filters:
            args["limit"] = n_results
            exact_rows = self._decode_result(col.get(**args))
            return [
                {
                    "id": row.get("_chroma_id") or row.get("record_id"),
                    "distance": None,
                    "record": row,
                }
                for row in exact_rows[:n_results]
            ]

        def matches(record: dict[str, Any]) -> bool:
            for field, needle in contains_filters.items():
                value = record.get(field)
                if isinstance(value, (list, tuple, set)):
                    values = [str(item).casefold() for item in value]
                    if needle not in values and not any(
                        needle in item for item in values
                    ):
                        return False
                elif isinstance(value, dict):
                    if needle not in " ".join(
                        f"{key} {item}"
                        for key, item in value.items()
                    ).casefold():
                        return False
                elif needle not in str(value or "").casefold():
                    return False
            return True

        # Contains filters target decoded metadata that Chroma may persist through
        # DerridAI's JSON metadata codec. Chroma cannot perform these comparisons
        # natively, but the API only needs the first n results in source order.
        # Scan bounded pages and stop as soon as that result window is full.
        rows: list[dict[str, Any]] = []
        scan_offset = 0
        page_size = 512
        while len(rows) < n_results:
            payload = col.get(
                **args,
                limit=page_size,
                offset=scan_offset,
            )
            ids = list(payload.get("ids") or [])
            if not ids:
                break
            for row in self._decode_result(payload):
                if matches(row):
                    rows.append(row)
                    if len(rows) >= n_results:
                        break
            scan_offset += len(ids)
            if len(ids) < page_size:
                break

        return [
            {
                "id": row.get("_chroma_id") or row.get("record_id"),
                "distance": None,
                "record": row,
            }
            for row in rows
        ]

    def keyword_search(
        self,
        store: str,
        query: str,
        n_results: int,
        where: dict[str, Any] | None = None,
        where_document: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Case-insensitive record-text search with metadata filtering.

        Chroma's ``$contains`` document filter is case-sensitive on some
        versions/backends. Researcher "Record search" is expected to behave
        like ordinary text search, so use the native filter as a fast path and
        transparently fall back to a bounded case-folded scan when necessary.
        """
        col = self._collection(store)
        needle = str(query or "").strip()
        args: dict[str, Any] = {"include": ["documents", "metadatas"], "limit": n_results}
        if where:
            args["where"] = where
        if where_document:
            args["where_document"] = where_document
        if not needle:
            rows = self._decode_result(col.get(**args))
            return [{"id": row.get("_chroma_id") or row.get("record_id"), "distance": None, "record": row} for row in rows]

        fast_args = dict(args)
        query_document_filter = {"$contains": needle}
        fast_args["where_document"] = (
            {"$and": [where_document, query_document_filter]}
            if where_document
            else query_document_filter
        )
        try:
            rows = self._decode_result(col.get(**fast_args))
        except Exception as exc:
            if not self._is_query_capability_error(exc):
                raise
            rows = []
        if rows:
            return [{"id": row.get("_chroma_id") or row.get("record_id"), "distance": None, "record": row} for row in rows[:n_results]]

        scan_args: dict[str, Any] = {"include": ["documents", "metadatas"]}
        if where:
            scan_args["where"] = where
        if where_document:
            scan_args["where_document"] = where_document
        # Preserve case-insensitive search semantics without ever materializing
        # the collection at once. Continue paging until enough matches are found
        # or the filtered collection is exhausted; the bound is peak page size,
        # not an arbitrary total-candidate cutoff that can hide valid matches.
        page_size = 512
        folded = needle.casefold()
        fallback_rows: list[dict[str, Any]] = []
        scan_offset = 0
        while len(fallback_rows) < n_results:
            try:
                payload = col.get(
                    **scan_args,
                    limit=page_size,
                    offset=scan_offset,
                )
            except Exception as exc:
                if self._is_query_capability_error(exc):
                    raise RuntimeError(
                        "The vector-store backend cannot perform the bounded "
                        "keyword-search fallback required for memory safety."
                    ) from exc
                raise
            ids = list(payload.get("ids") or [])
            if not ids:
                break
            documents = list(payload.get("documents") or [])
            for index, row in enumerate(self._decode_result(payload)):
                # Match the stored document text exactly like the native
                # $contains fast path. The document field name comes from each
                # record's collection contract, so never key on a fixed
                # "text" field: a custom document_field collection would
                # otherwise miss every fallback match.
                document_text = documents[index] if index < len(documents) else ""
                if folded in str(document_text or "").casefold():
                    fallback_rows.append(row)
                    if len(fallback_rows) >= n_results:
                        break
            scan_offset += len(ids)
            if len(ids) < page_size:
                break
        return [
            {
                "id": row.get("_chroma_id") or row.get("record_id"),
                "distance": None,
                "record": row,
            }
            for row in fallback_rows
        ]

    @staticmethod
    def _lexical_tokens(value: Any) -> list[str]:
        return [
            token
            for token in re.findall(r"[\w’'\-]+", str(value or "").casefold(), flags=re.UNICODE)
            if token
        ]

    def lexical_search(
        self,
        store: str,
        query: str,
        n_results: int,
        where: dict[str, Any] | None = None,
        where_document: dict[str, Any] | None = None,
        *,
        candidate_pool_size: int | None = None,
    ) -> list[dict[str, Any]]:
        """Bounded BM25-style lexical ranking without materializing the corpus.

        Chroma does not expose a sparse/BM25 index in the local collection API.
        The previous implementation fetched and decoded as many as 20,000 full
        Records at once, then retained every document string and token list until
        ranking completed. Repeated Research runs therefore drove the API process
        to a new allocator high-water mark even after Python released the objects.

        This implementation pages through document text only. Metadata filters
        are still applied by Chroma, but large cELF metadata payloads (especially
        FieldAssertions and audit/provenance JSON) are never transferred for the
        lexical candidate scan. Only compact term-frequency statistics plus
        Chroma ids are retained, and complete Records are fetched for final top-N
        results after ranking. candidate_pool_size preserves a deeper scoring
        window without forcing every candidate in that window to become a fully
        hydrated Record.
        """

        query = str(query or "").strip()
        if not query:
            return self.keyword_search(
                store,
                query,
                n_results,
                where,
                where_document,
            )

        query_tokens = self._lexical_tokens(query)
        if not query_tokens:
            return self.keyword_search(
                store,
                query,
                n_results,
                where,
                where_document,
            )

        col = self._collection(store)
        query_terms = list(dict.fromkeys(query_tokens))
        term_indexes = {term: index for index, term in enumerate(query_terms)}
        document_frequencies = [0] * len(query_terms)
        total_length = 0
        document_count = 0
        folded_phrase = query.casefold()

        candidate_depth = max(
            max(1, int(n_results)),
            max(1, int(candidate_pool_size or n_results)),
        )
        scan_limit = min(max(candidate_depth * 100, 2000), 20000)
        page_size = min(
            scan_limit,
            max(1, min(int(settings.api_batch_size), 512)),
        )
        scan_args: dict[str, Any] = {}
        if where:
            scan_args["where"] = where
        if where_document:
            scan_args["where_document"] = where_document

        # (chroma id, document length, per-query-term frequencies,
        #  exact-phrase match, original scan ordinal)
        compact_candidates: list[
            tuple[str, int, tuple[int, ...], bool, int]
        ] = []
        offset = 0
        ordinal = 0
        while offset < scan_limit:
            requested = min(page_size, scan_limit - offset)
            page = col.get(
                **scan_args,
                include=["documents"],
                limit=requested,
                offset=offset,
            )
            ids = list(page.get("ids") or [])
            if not ids:
                break
            documents = list(page.get("documents") or [])

            for index, chroma_id in enumerate(ids):
                searchable = (
                    documents[index]
                    if index < len(documents)
                    else ""
                )
                folded = searchable.casefold()
                tokens = self._lexical_tokens(searchable)
                frequencies = [0] * len(query_terms)
                for token in tokens:
                    term_index = term_indexes.get(token)
                    if term_index is not None:
                        frequencies[term_index] += 1

                length = len(tokens)
                if length:
                    for term_index, frequency in enumerate(frequencies):
                        if frequency:
                            document_frequencies[term_index] += 1
                    total_length += length
                    document_count += 1
                    compact_candidates.append(
                        (
                            str(chroma_id),
                            length,
                            tuple(frequencies),
                            bool(folded_phrase and folded_phrase in folded),
                            ordinal,
                        )
                    )
                ordinal += 1

            returned = len(ids)
            offset += returned
            if returned < requested:
                break

        if not compact_candidates:
            return []

        avg_length = max(1.0, total_length / max(1, document_count))
        k1 = 1.2
        b = 0.75
        top_limit = max(1, int(n_results))
        # Heap entries are ordered from worst to best. For equal scores, later
        # source order is worse so stable ranking matches the previous sort.
        heap: list[tuple[float, int, str]] = []
        for (
            chroma_id,
            length,
            frequencies,
            phrase_match,
            source_ordinal,
        ) in compact_candidates:
            if length <= 0:
                continue
            score = 0.0
            for term_index, tf in enumerate(frequencies):
                if not tf:
                    continue
                df = document_frequencies[term_index]
                idf = max(
                    0.0,
                    math.log(
                        1.0
                        + (document_count - df + 0.5)
                        / (df + 0.5)
                    ),
                )
                denominator = tf + k1 * (
                    1.0 - b + b * length / avg_length
                )
                score += idf * (tf * (k1 + 1.0)) / max(denominator, 1e-9)
            if phrase_match:
                score += 2.5
            if score <= 0:
                continue

            entry = (score, -source_ordinal, chroma_id)
            if len(heap) < top_limit:
                heapq.heappush(heap, entry)
            elif entry > heap[0]:
                heapq.heapreplace(heap, entry)

        if not heap:
            return []

        ranked = sorted(
            heap,
            key=lambda item: (-item[0], -item[1]),
        )
        top_ids = [item[2] for item in ranked]
        payload = col.get(
            ids=top_ids,
            include=["documents", "metadatas"],
        )
        records_by_id = {
            str(row.get("_chroma_id") or row.get("record_id")): row
            for row in self._decode_result(payload)
        }
        return [
            {
                "id": chroma_id,
                "distance": None,
                "lexical_score": score,
                "record": records_by_id[chroma_id],
            }
            for score, _negative_ordinal, chroma_id in ranked
            if chroma_id in records_by_id
        ]

    def _decode_result(
        self,
        payload: dict[str, Any],
        *,
        include_updates: bool = False,
    ) -> list[dict[str, Any]]:
        ids = payload.get("ids") or []
        docs = payload.get("documents") or []
        metas = payload.get("metadatas") or []
        out: list[dict[str, Any]] = []

        for index, chroma_id in enumerate(ids):
            meta = decode_metadata(
                metas[index] if index < len(metas) else {}
            )
            document_field = meta.pop("_document_field", "text")
            logical_id = meta.pop("_record_id", None)
            record = dict(meta)
            if logical_id is not None and "record_id" not in record:
                record["record_id"] = logical_id
            record[document_field] = (
                docs[index] if index < len(docs) else ""
            )
            record["_chroma_id"] = chroma_id
            out.append(compact_record_payload(record, include_updates=include_updates))
        return out
