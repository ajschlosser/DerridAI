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

"""Embedding computation for Chroma collections: Chroma's default embedding
function, Ollama, and OpenAI-compatible provider profiles.

Why: provider HTTP details (batching, endpoint fallback, profile lookup) are a
concern of their own, separate from collection management, and ChromaStore only
needs a single embedding surface.

How: chroma_store instantiates one Embeddings per store. Provider profiles are
resolved lazily through system_store inside the embedding call, so importing
this module never opens a database.
"""

from __future__ import annotations

from typing import Any

import httpx

from .config import settings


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
