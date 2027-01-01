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

"""Build-continuation endpoints must not reset a build's concurrency when it is omitted.

Why: ``PdfCorpusRecordRerun`` carries a default concurrency of 1, and the
confirm-manifest, manifest-regenerate, and metadata-retry handlers serialize the
body with ``model_dump(exclude_none=True)``. The default survives that dump, so
an API-only caller that omits the field silently overwrites a stored build's
concurrency with 1 (or runs its worker at 1). Omission and an explicit 1 were
indistinguishable at the router.

How: route-level tests in the established harness style (temp repository, faked
stored profile, background executor stubbed). The three build-continuation
endpoints are asserted across the router-to-worker boundary — the persisted
build request plus the request the stubbed executor receives, not real worker
execution; the preserved endpoints (independent record rerun, enrichment
rerun, autonomous run, schema preview, text touch-up) are asserted at the
manager boundary to pin that their own conservative defaults did not change.
No network and no real model calls.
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

import pytest  # noqa: E402
from app.config import APP_VERSION  # noqa: E402
from app.corpus import corpus_builder as cb  # noqa: E402
from app.metadata.metadata_schema import default_schema  # noqa: E402
from app.models import (  # noqa: E402
    MetadataSchemaPreview,
    PdfCorpusRecordRerun,
    PdfCorpusTextTouchupRequest,
)
from app.routers.corpus_metadata import (  # noqa: E402
    preview_metadata_schema_group,
    rerun_pdf_corpus_metadata_enrichment,
    rerun_pdf_corpus_record_metadata,
    retry_pdf_corpus_metadata,
    run_pdf_corpus_autonomous,
)
from app.routers.corpus_review import touchup_pdf_corpus_record_text  # noqa: E402
from app.routers.corpus_segmentation import (  # noqa: E402
    confirm_pdf_corpus_manifest,
    regenerate_pdf_corpus_manifest,
)
from pydantic import ValidationError  # noqa: E402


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


def _build(
    repo: cb.PdfCorpusRepository,
    *,
    request: dict,
    status: str = "awaiting_review",
    manifest: dict | None = None,
) -> dict:
    """A saved build whose public request carries the given execution contract."""
    payload: dict = {
        "asset_id": "pdf-test", "source_sha256": "abc", "source_filename": "test.pdf",
        "source_page_count": 1, "source_block_count": 2, "schema_version": cb.SCHEMA_VERSION,
        "profile_id": cb.PROFILE_VERSION, "profile_version": 11, "app_version": APP_VERSION,
        "provider": "ollama", "model": "old-model", "request": request,
    }
    if manifest is not None:
        payload["manifest"] = manifest
    build = repo.create_build(payload)
    if status != "queued":
        build["status"] = status
        repo.save_build(build)
    return build


def _stored_request(concurrency: int | None = None, **extra) -> dict:
    """A build request as older builds persisted it; ``None`` omits the concurrency key."""
    request = {"provider": "openai", "model": "stored-model", "provider_profile_id": "openai-1"}
    if concurrency is not None:
        request["max_concurrent_requests"] = concurrency
    request.update(extra)
    return request


def _retryable_record(record_id: str = "rec-1", field: str = "author") -> dict:
    """One Record with a single automatically retryable metadata issue."""
    return {
        "record_id": record_id,
        "text": "A source passage with one incomplete field.",
        "metadata_incomplete_fields": [field],
        "metadata_field_status": {field: {"reason_code": "llm_failed"}},
    }


def _named_profile_body(**overrides) -> PdfCorpusRecordRerun:
    """A rerun body that names a server-resolved profile, concurrency omitted."""
    return PdfCorpusRecordRerun(provider_profile_id="openai-1", **overrides)


# --- Confirm manifest: the stored build concurrency survives an omitted value ----


def test_confirm_manifest_omitted_concurrency_keeps_the_stored_value(monkeypatch, tmp_path):
    """Omission must not overwrite the build's stored concurrency with the model default."""
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    repo = _repo(tmp_path)
    build = _build(
        repo, request=_stored_request(8), status="interrupted",
        manifest={"title": "Stored Manifest"},
    )
    manager, submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_segmentation.pdf_corpus_builds", manager)

    confirm_pdf_corpus_manifest(build["build_id"], _named_profile_body())

    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 8
    assert submissions[0][2]["max_concurrent_requests"] == 8  # the resumed worker sees the same value


def test_confirm_manifest_omitted_concurrency_is_recapped_against_the_current_profile_cap(monkeypatch, tmp_path):
    """A preserved stored value still respects the currently resolved profile cap."""
    _stored_profile(monkeypatch, max_concurrent_requests=4)
    repo = _repo(tmp_path)
    build = _build(
        repo, request=_stored_request(8), status="interrupted",
        manifest={"title": "Stored Manifest"},
    )
    manager, submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_segmentation.pdf_corpus_builds", manager)

    confirm_pdf_corpus_manifest(build["build_id"], _named_profile_body())

    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 4
    assert submissions[0][2]["max_concurrent_requests"] == 4


def test_confirm_manifest_omitted_concurrency_without_a_server_profile_keeps_the_stored_value(monkeypatch, tmp_path):
    """Browser-inline providers carry no server cap; the stored value passes through unchanged."""
    _missing_profile(monkeypatch)
    repo = _repo(tmp_path)
    build = _build(
        repo, request=_stored_request(5), status="interrupted",
        manifest={"title": "Stored Manifest"},
    )
    manager, submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_segmentation.pdf_corpus_builds", manager)

    confirm_pdf_corpus_manifest(build["build_id"], PdfCorpusRecordRerun(
        provider_profile_id="browser-1", provider="openai", model="browser-model",
        base_url="https://api.openai.com/v1",
    ))

    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 5
    assert submissions[0][2]["max_concurrent_requests"] == 5


def test_confirm_manifest_with_no_stored_concurrency_adopts_the_profile_default(monkeypatch, tmp_path):
    """A legacy build without a stored value has nothing to preserve; the profile governs."""
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    repo = _repo(tmp_path)
    build = _build(
        repo, request=_stored_request(None), status="interrupted",
        manifest={"title": "Stored Manifest"},
    )
    manager, submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_segmentation.pdf_corpus_builds", manager)

    confirm_pdf_corpus_manifest(build["build_id"], _named_profile_body())

    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 8
    assert submissions[0][2]["max_concurrent_requests"] == 8


def test_confirm_manifest_explicit_single_slot_stays_single_slot(monkeypatch, tmp_path):
    """An explicit 1 remains a legitimate user choice and is never confused with omission."""
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    repo = _repo(tmp_path)
    build = _build(
        repo, request=_stored_request(8), status="interrupted",
        manifest={"title": "Stored Manifest"},
    )
    manager, submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_segmentation.pdf_corpus_builds", manager)

    confirm_pdf_corpus_manifest(build["build_id"], _named_profile_body(max_concurrent_requests=1))

    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 1
    assert submissions[0][2]["max_concurrent_requests"] == 1


def test_confirm_manifest_explicit_concurrency_within_the_cap_is_honored(monkeypatch, tmp_path):
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    repo = _repo(tmp_path)
    build = _build(
        repo, request=_stored_request(8), status="interrupted",
        manifest={"title": "Stored Manifest"},
    )
    manager, _submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_segmentation.pdf_corpus_builds", manager)

    confirm_pdf_corpus_manifest(build["build_id"], _named_profile_body(max_concurrent_requests=4))

    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 4


def test_confirm_manifest_explicit_concurrency_above_the_cap_is_clamped(monkeypatch, tmp_path):
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    repo = _repo(tmp_path)
    build = _build(
        repo, request=_stored_request(8), status="interrupted",
        manifest={"title": "Stored Manifest"},
    )
    manager, _submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_segmentation.pdf_corpus_builds", manager)

    confirm_pdf_corpus_manifest(build["build_id"], _named_profile_body(max_concurrent_requests=16))

    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 8


# --- Regenerate manifest: the document analysis runs at the preserved concurrency --


def test_regenerate_manifest_omitted_concurrency_keeps_the_stored_value(monkeypatch, tmp_path):
    """The analysis call sees the build's stored concurrency, not the model default."""
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    repo = _repo(tmp_path)
    build = _build(repo, request=_stored_request(8, auto_enrich_work_metadata=False))
    manager, _submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_segmentation.pdf_corpus_builds", manager)
    seen: list[dict] = []

    def fake_document_manifest(asset, blocks, request, build_id, *, allow_cache_read: bool = True):
        seen.append(request)
        return {}  # nothing new to fill: the run ends before any manifest patch

    monkeypatch.setattr(manager, "_document_manifest", fake_document_manifest)

    result = regenerate_pdf_corpus_manifest(build["build_id"], _named_profile_body())

    assert result["filled"] == []
    assert seen[0]["max_concurrent_requests"] == 8
    # Regeneration never rewrites the build's stored execution contract.
    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 8


def test_regenerate_manifest_explicit_single_slot_is_honored(monkeypatch, tmp_path):
    """An explicit 1 is a deliberate throttle for the analysis call."""
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    repo = _repo(tmp_path)
    build = _build(repo, request=_stored_request(8, auto_enrich_work_metadata=False))
    manager, _submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_segmentation.pdf_corpus_builds", manager)
    seen: list[dict] = []

    def fake_document_manifest(asset, blocks, request, build_id, *, allow_cache_read: bool = True):
        seen.append(request)
        return {}

    monkeypatch.setattr(manager, "_document_manifest", fake_document_manifest)

    regenerate_pdf_corpus_manifest(build["build_id"], _named_profile_body(max_concurrent_requests=1))

    assert seen[0]["max_concurrent_requests"] == 1


# --- Metadata retry: the stored concurrency reaches the persisted build and the worker


def test_metadata_retry_omitted_concurrency_keeps_the_stored_value_end_to_end(monkeypatch, tmp_path):
    """Omission must not reset the persisted build request or run the worker at 1."""
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    repo = _repo(tmp_path)
    build = _build(repo, request=_stored_request(8))
    repo.save_records(build["build_id"], [_retryable_record()])
    manager, submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_metadata.pdf_corpus_builds", manager)

    retry_pdf_corpus_metadata(build["build_id"], _named_profile_body())

    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 8
    assert submissions[0][2]["max_concurrent_requests"] == 8  # the retry worker's executor width


def test_metadata_retry_omitted_concurrency_is_recapped_against_the_current_profile_cap(monkeypatch, tmp_path):
    _stored_profile(monkeypatch, max_concurrent_requests=4)
    repo = _repo(tmp_path)
    build = _build(repo, request=_stored_request(8))
    repo.save_records(build["build_id"], [_retryable_record()])
    manager, submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_metadata.pdf_corpus_builds", manager)

    retry_pdf_corpus_metadata(build["build_id"], _named_profile_body())

    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 4
    assert submissions[0][2]["max_concurrent_requests"] == 4


def test_metadata_retry_omitted_concurrency_without_a_server_profile_keeps_the_stored_value(monkeypatch, tmp_path):
    _missing_profile(monkeypatch)
    repo = _repo(tmp_path)
    build = _build(repo, request=_stored_request(5))
    repo.save_records(build["build_id"], [_retryable_record()])
    manager, submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_metadata.pdf_corpus_builds", manager)

    retry_pdf_corpus_metadata(build["build_id"], PdfCorpusRecordRerun(
        provider_profile_id="browser-1", provider="openai", model="browser-model",
        base_url="https://api.openai.com/v1",
    ))

    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 5
    assert submissions[0][2]["max_concurrent_requests"] == 5


def test_metadata_retry_explicit_single_slot_stays_single_slot(monkeypatch, tmp_path):
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    repo = _repo(tmp_path)
    build = _build(repo, request=_stored_request(8))
    repo.save_records(build["build_id"], [_retryable_record()])
    manager, submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_metadata.pdf_corpus_builds", manager)

    retry_pdf_corpus_metadata(build["build_id"], _named_profile_body(max_concurrent_requests=1))

    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 1
    assert submissions[0][2]["max_concurrent_requests"] == 1


def test_metadata_retry_explicit_concurrency_above_the_cap_is_clamped(monkeypatch, tmp_path):
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    repo = _repo(tmp_path)
    build = _build(repo, request=_stored_request(8))
    repo.save_records(build["build_id"], [_retryable_record()])
    manager, submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_metadata.pdf_corpus_builds", manager)

    retry_pdf_corpus_metadata(build["build_id"], _named_profile_body(max_concurrent_requests=16))

    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 8
    assert submissions[0][2]["max_concurrent_requests"] == 8


# --- Preserved endpoints: their own conservative defaults did not change ----------


def test_record_rerun_omitted_concurrency_keeps_its_own_single_slot_default(monkeypatch, tmp_path):
    """The independent single-record rerun keeps its own semantics; the build request is untouched."""
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    repo = _repo(tmp_path)
    build = _build(repo, request=_stored_request(8))
    manager, _submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_metadata.pdf_corpus_builds", manager)
    seen: list[dict] = []

    def fake_rerun(build_id, record_id, request):
        seen.append(request)
        return {"record_id": record_id}

    monkeypatch.setattr(manager, "rerun_metadata", fake_rerun)

    rerun_pdf_corpus_record_metadata(build["build_id"], "rec-1", _named_profile_body())

    assert seen[0]["max_concurrent_requests"] == 1
    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 8


def test_enrichment_rerun_omitted_concurrency_keeps_its_own_single_slot_default(monkeypatch, tmp_path):
    """Even with a server profile resolvable, the enrichment rerun keeps its own default."""
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    repo = _repo(tmp_path)
    build = _build(repo, request=_stored_request(8))
    manager, _submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_metadata.pdf_corpus_builds", manager)
    seen: list[dict] = []

    def fake_rerun(build_id, request):
        seen.append(request)
        return {"build_id": build_id}

    monkeypatch.setattr(manager, "rerun_metadata_enrichment", fake_rerun)

    rerun_pdf_corpus_metadata_enrichment(build["build_id"], _named_profile_body())

    assert seen[0]["max_concurrent_requests"] == 1
    # The enrichment rerun never rewrites the build's stored execution contract.
    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 8


def test_enrichment_rerun_explicit_concurrency_within_the_cap_is_honored(monkeypatch, tmp_path):
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    repo = _repo(tmp_path)
    build = _build(repo, request=_stored_request(8))
    manager, _submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_metadata.pdf_corpus_builds", manager)
    seen: list[dict] = []

    def fake_rerun(build_id, request):
        seen.append(request)
        return {"build_id": build_id}

    monkeypatch.setattr(manager, "rerun_metadata_enrichment", fake_rerun)

    rerun_pdf_corpus_metadata_enrichment(build["build_id"], _named_profile_body(max_concurrent_requests=4))

    assert seen[0]["max_concurrent_requests"] == 4


def test_autonomous_run_omitted_concurrency_keeps_its_own_single_slot_default(monkeypatch, tmp_path):
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    repo = _repo(tmp_path)
    build = _build(repo, request=_stored_request(8))
    manager, _submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_metadata.pdf_corpus_builds", manager)
    seen: list[dict] = []

    def fake_start(build_id, request):
        seen.append(request)
        return {"build_id": build_id}

    monkeypatch.setattr(manager, "start_autonomous", fake_start)

    run_pdf_corpus_autonomous(build["build_id"], _named_profile_body())

    assert seen[0]["max_concurrent_requests"] == 1


def test_schema_preview_run_keeps_its_own_single_slot_default(monkeypatch, tmp_path):
    """The schema preview never touches a build; it keeps its own conservative default."""
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    monkeypatch.setattr("app.routers.corpus_metadata.require_admin", lambda _request: None)
    repo = _repo(tmp_path)
    manager, _submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_metadata.pdf_corpus_builds", manager)
    seen: list[dict] = []

    def fake_preview(schema, group, text, request, run):
        seen.append(request)
        return {"ran": run}

    monkeypatch.setattr(manager, "preview_schema_group", fake_preview)

    preview_metadata_schema_group(None, MetadataSchemaPreview(
        schema=default_schema(), group="discourse", text="A passage to try.",
        run=True, provider_profile_id="openai-1",
    ))

    assert seen[0]["max_concurrent_requests"] == 1


def test_schema_preview_without_run_skips_provider_resolution(monkeypatch, tmp_path):
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    monkeypatch.setattr("app.routers.corpus_metadata.require_admin", lambda _request: None)
    repo = _repo(tmp_path)
    manager, _submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_metadata.pdf_corpus_builds", manager)
    seen: list[dict] = []

    def fake_preview(schema, group, text, request, run):
        seen.append(request)
        return {"ran": run}

    monkeypatch.setattr(manager, "preview_schema_group", fake_preview)

    preview_metadata_schema_group(None, MetadataSchemaPreview(
        schema=default_schema(), group="discourse", text="A passage to try.",
        run=False, provider_profile_id="openai-1",
    ))

    assert "max_concurrent_requests" not in seen[0]


def test_text_touchup_omitted_concurrency_keeps_its_own_single_slot_default(monkeypatch, tmp_path):
    _stored_profile(monkeypatch, max_concurrent_requests=8)
    repo = _repo(tmp_path)
    build = _build(repo, request=_stored_request(8))
    manager, _submissions = _stubbed_manager(repo, monkeypatch)
    monkeypatch.setattr("app.routers.corpus_review.pdf_corpus_builds", manager)
    seen: list[dict] = []

    def fake_touchup(build_id, record_id, request, instructions="", text_override=None):
        seen.append(request)
        return {"record_id": record_id, "proposal_id": "touchup-1"}

    monkeypatch.setattr(manager, "touchup_record_text", fake_touchup)
    monkeypatch.setattr(manager, "save_text_touchup_proposal", lambda *args, **kwargs: None)

    touchup_pdf_corpus_record_text(build["build_id"], "rec-1", PdfCorpusTextTouchupRequest(
        provider_profile_id="openai-1", model="stored-model", instructions="Tighten this.",
    ))

    assert seen[0]["max_concurrent_requests"] == 1
    assert repo.get_build(build["build_id"])["request"]["max_concurrent_requests"] == 8


# --- The request model's deliberate treatment of each concurrency state ----------


def test_rerun_model_rejects_an_explicit_null_concurrency():
    """Omission is the only way to ask for "keep"; explicit null is not part of this contract."""
    with pytest.raises(ValidationError):
        PdfCorpusRecordRerun(max_concurrent_requests=None)
