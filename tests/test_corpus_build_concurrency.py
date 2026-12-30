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

"""Corpus Builder concurrency follows the provider profile instead of pinning to 1.

Why: a build created without an explicit concurrency used to persist
``max_concurrent_requests: 1`` even when the selected server profile allowed far
more, although the profile's cap is documented as the limit background jobs
respect. An explicit value above the profile's cap also went uncapped, and a
mid-build provider switch never adopted the new profile's concurrency at all.
How: call the resolver and the corpus-build endpoints/manager against temp
repositories with a faked stored profile. No network and no real model calls;
the background executor is stubbed so nothing actually runs.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

try:
    import chromadb  # type: ignore  # noqa: F401
except ModuleNotFoundError:
    sys.modules["chromadb"] = types.SimpleNamespace()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

from app.config import APP_VERSION  # noqa: E402
from app.corpus import corpus_builder as cb  # noqa: E402
from app.models import PdfCorpusBuildCreate, PdfCorpusProviderSwitch  # noqa: E402
from app.routers.corpus_build import (  # noqa: E402
    create_pdf_corpus_build,
    patch_pdf_corpus_provider_profile,
)
from app.routers.corpus_common import _resolve_pdf_corpus_provider  # noqa: E402


def _stored_profile(monkeypatch, *, profile_id: str = "openai-1", **profile) -> None:
    """Fake one server-resolved researcher profile for the router's store lookup."""
    stored = {
        "id": profile_id, "type": "openai", "model": "stored-model",
        "base_url": "https://stored.example/v1", "api_key": "sk-stored", **profile,
    }
    monkeypatch.setattr(
        "app.routers.corpus_common.system_store.researcher_profile", lambda _profile_id: dict(stored)
    )


def _missing_profile(monkeypatch) -> None:
    """The named profile is browser-stored (or removed): the server resolves nothing."""
    monkeypatch.setattr("app.routers.corpus_common.system_store.researcher_profile", lambda _profile_id: None)


def _repo(tmp_path: Path) -> cb.PdfCorpusRepository:
    """A temp repository holding one small source asset builds can be created from."""
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    blocks = [
        {
            "block_id": f"p001-b{i:03d}", "page": 1, "printed_page_label": "1",
            "type": "paragraph", "text": f"Source paragraph {i}.",
            "bbox": [10.0, 10.0 + i, 500.0, 20.0 + i],
            "extraction_method": "native", "confidence": 1.0,
        }
        for i in range(2)
    ]
    asset = {
        "asset_id": "pdf-test", "sha256": "abc", "filename": "test.pdf", "page_count": 1,
        "block_count": len(blocks), "ocr_pages": 0, "warnings": [], "metadata": {}, "pages": [],
    }
    cb._json_write(repo.asset_meta_path("pdf-test"), asset)
    with repo.asset_blocks_path("pdf-test").open("w", encoding="utf-8") as handle:
        for block in blocks:
            handle.write(json.dumps(block) + "\n")
    return repo


def _stubbed_manager(repo: cb.PdfCorpusRepository, monkeypatch) -> tuple[cb.PdfCorpusBuildManager, list]:
    """A build manager whose executor records submissions instead of running work."""
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    submissions: list[tuple] = []
    monkeypatch.setattr(manager._executor, "submit", lambda *args, **kwargs: submissions.append(args))
    return manager, submissions


def _running_build(repo: cb.PdfCorpusRepository, *, request: dict) -> dict:
    """A saved build in a running state, with the given public request."""
    build = repo.create_build({
        "asset_id": "pdf-test", "source_sha256": "abc", "source_filename": "test.pdf",
        "source_page_count": 1, "source_block_count": 2, "schema_version": cb.SCHEMA_VERSION,
        "profile_id": cb.PROFILE_VERSION, "profile_version": 11, "app_version": APP_VERSION,
        "provider": "ollama", "model": "old-model", "request": request,
    })
    build["status"] = "running"
    repo.save_build(build)
    return build


# --- Resolver: adoption, cap, and browser-inline passthrough ------------------


def test_resolver_adopts_the_stored_profiles_concurrency_when_the_request_omits_it(monkeypatch):
    """An omitted concurrency means "the profile's concurrency", not silently 1."""
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    resolved = _resolve_pdf_corpus_provider({"provider_profile_id": "openai-1"})
    assert resolved["max_concurrent_requests"] == 8


def test_resolver_keeps_an_explicit_concurrency_within_the_profile_cap(monkeypatch):
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    resolved = _resolve_pdf_corpus_provider(
        {"provider_profile_id": "openai-1", "max_concurrent_requests": 4}
    )
    assert resolved["max_concurrent_requests"] == 4


def test_resolver_clamps_an_explicit_concurrency_above_the_profile_cap(monkeypatch):
    """Background jobs respect the profile cap: an explicit higher value is lowered."""
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    resolved = _resolve_pdf_corpus_provider(
        {"provider_profile_id": "openai-1", "max_concurrent_requests": 16}
    )
    assert resolved["max_concurrent_requests"] == 8


def test_resolver_leaves_browser_inline_provider_concurrency_untouched(monkeypatch):
    """With no server profile there is no authority to adopt from or cap against."""
    _missing_profile(monkeypatch)
    inline = {
        "provider_profile_id": "openai-1", "provider": "openai", "model": "browser-model",
        "base_url": "https://api.openai.com/v1", "api_key": "sk-browser",
    }
    supplied = _resolve_pdf_corpus_provider({**inline, "max_concurrent_requests": 16})
    assert supplied["max_concurrent_requests"] == 16
    omitted = _resolve_pdf_corpus_provider(inline)
    assert "max_concurrent_requests" not in omitted


def test_resolver_normalizes_a_profile_without_a_stored_cap(monkeypatch):
    """A profile row missing the field falls back to its engine family's default."""
    _stored_profile(monkeypatch, profile_id="ollama-1", type="ollama", base_url="http://localhost:11434")
    assert _resolve_pdf_corpus_provider({"provider_profile_id": "ollama-1"})["max_concurrent_requests"] == 1
    _stored_profile(monkeypatch, profile_id="openai-1")
    assert _resolve_pdf_corpus_provider({"provider_profile_id": "openai-1"})["max_concurrent_requests"] == 32


# --- Create: the effective value is persisted for every consumer and the UI ---


def test_create_persists_the_adopted_concurrency_in_the_public_request(monkeypatch, tmp_path):
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    repo = _repo(tmp_path)
    manager, submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_build.pdf_corpus_builds", manager)

    build = create_pdf_corpus_build(PdfCorpusBuildCreate(asset_id="pdf-test", provider_profile_id="openai-1"))

    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 8
    assert manager._runtime_requests[build["build_id"]]["max_concurrent_requests"] == 8
    assert submissions[0][2]["max_concurrent_requests"] == 8  # the worker sees the same contract


def test_create_keeps_an_explicit_concurrency_within_the_profile_cap(monkeypatch, tmp_path):
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    repo = _repo(tmp_path)
    manager, _submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_build.pdf_corpus_builds", manager)

    build = create_pdf_corpus_build(
        PdfCorpusBuildCreate(asset_id="pdf-test", provider_profile_id="openai-1", max_concurrent_requests=4)
    )

    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 4


def test_create_clamps_an_explicit_concurrency_to_the_profile_cap(monkeypatch, tmp_path):
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    repo = _repo(tmp_path)
    manager, _submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_build.pdf_corpus_builds", manager)

    build = create_pdf_corpus_build(
        PdfCorpusBuildCreate(asset_id="pdf-test", provider_profile_id="openai-1", max_concurrent_requests=16)
    )

    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 8


def test_create_without_a_server_profile_keeps_the_supplied_concurrency(monkeypatch, tmp_path):
    _missing_profile(monkeypatch)
    repo = _repo(tmp_path)
    manager, _submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_build.pdf_corpus_builds", manager)

    build = create_pdf_corpus_build(PdfCorpusBuildCreate(
        asset_id="pdf-test", provider_profile_id="openai-1", provider="openai",
        model="browser-model", base_url="https://api.openai.com/v1", api_key="sk-browser",
        max_concurrent_requests=16,
    ))

    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 16


def test_create_without_a_server_profile_or_value_persists_the_single_slot_default(monkeypatch, tmp_path):
    """The historical behavior is preserved when nothing supplies a concurrency."""
    _missing_profile(monkeypatch)
    repo = _repo(tmp_path)
    manager, _submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_build.pdf_corpus_builds", manager)

    build = create_pdf_corpus_build(
        PdfCorpusBuildCreate(asset_id="pdf-test", provider="ollama", model="llama3", base_url="http://localhost:11434")
    )

    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 1


def test_ollama_profile_default_concurrency_stays_single_slot(monkeypatch, tmp_path):
    """An Ollama profile without a stored cap still limits a build to one slot."""
    _stored_profile(monkeypatch, profile_id="ollama-1", type="ollama", base_url="http://localhost:11434")
    repo = _repo(tmp_path)
    manager, _submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_build.pdf_corpus_builds", manager)

    build = create_pdf_corpus_build(
        PdfCorpusBuildCreate(asset_id="pdf-test", provider_profile_id="ollama-1", max_concurrent_requests=8)
    )

    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 1


# --- Switch: concurrency travels with the provider change ---------------------


def test_switch_provider_profile_adopts_the_new_profiles_concurrency(monkeypatch, tmp_path):
    """An omitted value adopts the switched-to profile's cap and is recorded publicly."""
    repo = _repo(tmp_path)
    build = _running_build(repo, request={
        "provider": "ollama", "model": "old-model", "provider_profile_id": "old",
        "max_concurrent_requests": 1,
    })
    manager, _submissions = _stubbed_manager(repo, monkeypatch)
    manager._runtime_requests[build["build_id"]] = {
        "provider": "ollama", "model": "old-model", "provider_profile_id": "old",
        "max_concurrent_requests": 1,
    }
    _stored_profile(monkeypatch, profile_id="openai-1", max_concurrent_requests=8)
    monkeypatch.setattr("app.routers.corpus_build.pdf_corpus_builds", manager)

    updated = patch_pdf_corpus_provider_profile(
        build["build_id"], PdfCorpusProviderSwitch(provider_profile_id="openai-1")
    )

    assert updated["request"]["max_concurrent_requests"] == 8
    assert manager._runtime_requests[build["build_id"]]["max_concurrent_requests"] == 8
    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 8


def test_switch_provider_profile_honours_an_explicit_concurrency_clamped_to_the_cap(monkeypatch, tmp_path):
    repo = _repo(tmp_path)
    build = _running_build(repo, request={
        "provider": "ollama", "model": "old-model", "provider_profile_id": "old",
        "max_concurrent_requests": 1,
    })
    manager, _submissions = _stubbed_manager(repo, monkeypatch)
    _stored_profile(monkeypatch, profile_id="openai-1", max_concurrent_requests=8)
    monkeypatch.setattr("app.routers.corpus_build.pdf_corpus_builds", manager)

    above = patch_pdf_corpus_provider_profile(build["build_id"], PdfCorpusProviderSwitch(
        provider_profile_id="openai-1", max_concurrent_requests=16,
    ))
    assert above["request"]["max_concurrent_requests"] == 8

    below = patch_pdf_corpus_provider_profile(build["build_id"], PdfCorpusProviderSwitch(
        provider_profile_id="openai-1", max_concurrent_requests=2,
    ))
    assert below["request"]["max_concurrent_requests"] == 2


def test_switch_without_a_server_profile_keeps_the_current_concurrency(monkeypatch, tmp_path):
    """Browser-inline profiles carry no server cap; the build keeps what it had."""
    repo = _repo(tmp_path)
    build = _running_build(repo, request={
        "provider": "ollama", "model": "old-model", "provider_profile_id": "old",
        "max_concurrent_requests": 5,
    })
    manager, _submissions = _stubbed_manager(repo, monkeypatch)
    manager._runtime_requests[build["build_id"]] = {
        "provider": "ollama", "model": "old-model", "max_concurrent_requests": 5,
    }
    _missing_profile(monkeypatch)
    monkeypatch.setattr("app.routers.corpus_build.pdf_corpus_builds", manager)

    kept = patch_pdf_corpus_provider_profile(build["build_id"], PdfCorpusProviderSwitch(
        provider_profile_id="browser-1", provider="openai", model="browser-model",
        base_url="https://api.openai.com/v1", api_key="sk-browser",
    ))
    assert kept["request"]["max_concurrent_requests"] == 5

    overridden = patch_pdf_corpus_provider_profile(build["build_id"], PdfCorpusProviderSwitch(
        provider_profile_id="browser-1", provider="openai", model="browser-model",
        base_url="https://api.openai.com/v1", api_key="sk-browser", max_concurrent_requests=3,
    ))
    assert overridden["request"]["max_concurrent_requests"] == 3


# --- Resume: omitted keeps the stored value; explicit is capped ---------------


def _interrupted_build(repo: cb.PdfCorpusRepository, *, concurrency: int) -> dict:
    build = repo.create_build({
        "asset_id": "pdf-test", "source_sha256": "abc", "source_filename": "test.pdf",
        "source_page_count": 1, "source_block_count": 2, "schema_version": cb.SCHEMA_VERSION,
        "profile_id": cb.PROFILE_VERSION, "profile_version": 11, "app_version": APP_VERSION,
        "provider": "openai", "model": "stored-model", "request": {
            "provider": "openai", "model": "stored-model", "provider_profile_id": "openai-1",
            "max_concurrent_requests": concurrency,
        },
    })
    build["status"] = "interrupted"
    build["resumable"] = True
    repo.save_build(build)
    return build


def test_resume_omitted_concurrency_keeps_the_stored_value(monkeypatch, tmp_path):
    """Adoption must not stomp an explicit stored value when a resume omits the key."""
    repo = _repo(tmp_path)
    build = _interrupted_build(repo, concurrency=3)
    manager, submissions = _stubbed_manager(repo, monkeypatch)
    _stored_profile(monkeypatch, max_concurrent_requests=8)

    resumed = manager.resume(build["build_id"], {}, resolve_provider=_resolve_pdf_corpus_provider)

    assert resumed["request"]["max_concurrent_requests"] == 3
    assert submissions[0][2]["max_concurrent_requests"] == 3


def test_resume_explicit_concurrency_is_clamped_to_the_profile_cap(monkeypatch, tmp_path):
    repo = _repo(tmp_path)
    build = _interrupted_build(repo, concurrency=3)
    manager, submissions = _stubbed_manager(repo, monkeypatch)
    _stored_profile(monkeypatch, max_concurrent_requests=8)

    resumed = manager.resume(
        build["build_id"], {"max_concurrent_requests": 16}, resolve_provider=_resolve_pdf_corpus_provider
    )

    assert resumed["request"]["max_concurrent_requests"] == 8
    assert submissions[0][2]["max_concurrent_requests"] == 8
