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

"""Every corpus-build response hides a pending second opinion from the reviewer who owes it."""

from __future__ import annotations

import asyncio
import json
import sys
import types

try:
    import chromadb  # type: ignore  # noqa: F401
except ModuleNotFoundError:
    sys.modules["chromadb"] = types.SimpleNamespace()

from app import main
from app.auth import auth_store
from app.response_filters import hide_pending_second_opinions, scrub_second_opinions
from app.reviewer_context import current_reviewer
from app.routers import corpus as corpus_routes
from app.routers import corpus_review
from starlette.responses import JSONResponse


def record(**over):
    return {
        "record_id": "r1", "discourse_role": "assertion", "text": "t",
        "second_opinion": {"discourse_role": {"first_reviewer": "user-1"}},
        "metadata_field_status": {"discourse_role": {"status": "human_confirmed"}},
        "metadata_decisions": [{"field": "discourse_role", "value": "assertion"}], **over,
    }


def test_nested_records_are_scrubbed_for_the_second_reviewer_only():
    token = current_reviewer.set("user-2")
    try:
        payload = {"record": record(), "records": [record(record_id="r2")], "left_record": record(record_id="r3")}
        assert scrub_second_opinions(payload) is True
        assert "assertion" not in json.dumps(payload)
    finally:
        current_reviewer.reset(token)
    token = current_reviewer.set("user-1")
    try:
        payload = {"record": record()}
        assert scrub_second_opinions(payload) is False
        assert payload["record"]["discourse_role"] == "assertion"
    finally:
        current_reviewer.reset(token)


def test_a_response_from_any_route_is_rewritten_in_flight():
    token = current_reviewer.set("user-2")
    try:
        original = JSONResponse({"record": record(), "build": {"status": "awaiting_review"}})
        cleaned = asyncio.run(hide_pending_second_opinions(original))
        body = json.loads(cleaned.body)
        assert "assertion" not in json.dumps(body) and body["build"]["status"] == "awaiting_review"
        assert cleaned.headers["content-type"].startswith("application/json")
    finally:
        current_reviewer.reset(token)


def test_responses_that_never_mention_a_second_opinion_pass_through_untouched():
    token = current_reviewer.set("user-2")
    try:
        original = JSONResponse({"record": {"record_id": "r9", "discourse_role": "assertion"}})
        assert json.loads(asyncio.run(hide_pending_second_opinions(original)).body)["record"]["discourse_role"] == "assertion"
    finally:
        current_reviewer.reset(token)


def test_through_the_real_app_an_accept_response_hides_the_first_answer(monkeypatch):
    import httpx

    user = types.SimpleNamespace(id=2, role="admin", username="b")
    monkeypatch.setattr(auth_store, "user_for_session", lambda cookie: user)
    monkeypatch.setattr(corpus_review.pdf_corpus_builds, "accept_record", lambda *a, **k: record())

    async def call():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            return await client.post("/api/pdf/corpus-builds/b/records/r1/accept", json={"accepted": True})

    response = asyncio.run(call())
    assert response.status_code == 200
    assert "assertion" not in response.text and response.json()["record_id"] == "r1"


# ---- channels a walk over the response JSON cannot see -------------------------------------------------------------

from pathlib import Path  # noqa: E402

from app.config import APP_VERSION  # noqa: E402
from app.corpus import corpus_builder as cb  # noqa: E402


def _manager(tmp_path: Path):
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    # The unfinished-export path reads immutable extraction blocks. Install a
    # minimal real asset fixture instead of relying on a dangling build asset ID.
    repo.asset_meta_path("a").write_text(
        json.dumps({
            "asset_id": "a",
            "media_kind": "text",
            "filename": "x.txt",
            "block_count": 1,
        }),
        encoding="utf-8",
    )
    repo.asset_blocks_path("a").write_text(
        json.dumps({
            "block_id": "b1",
            "text": "t",
            "type": "paragraph",
            "page": 1,
        }) + "\n",
        encoding="utf-8",
    )
    build = repo.create_build({
        "asset_id": "a", "source_sha256": "x", "source_filename": "x.pdf", "source_page_count": 1, "source_block_count": 1,
        "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION, "profile_version": 11, "app_version": APP_VERSION,
        "provider": "ollama", "model": "m", "request": {},
    })
    return cb.PdfCorpusBuildManager(repo), repo, build["build_id"]


def test_the_rest_of_the_record_stops_repeating_the_first_answer(tmp_path):
    rec = record(
        llm_rejections=[{"field": "discourse_role", "rejected_value": "commentary", "chosen_value": "assertion"}, {"field": "speaker", "rejected_value": "x", "chosen_value": "y"}],
        recheck_results={"discourse_role": {"first": "assertion", "second": "assertion", "agreed": True}},
        blind_reveals={"discourse_role": "assertion"}, recheck_scheduled={"discourse_role": {"due": 3}},
    )
    token = current_reviewer.set("user-2")
    try:
        scrub_second_opinions({"record": rec})
    finally:
        current_reviewer.reset(token)
    assert "assertion" not in json.dumps(rec)
    assert rec["llm_rejections"] == [{"field": "speaker", "rejected_value": "x", "chosen_value": "y"}]  # other fields keep theirs


def test_the_record_preview_is_built_from_what_this_reviewer_may_see(tmp_path):
    m, repo, bid = _manager(tmp_path)
    repo.save_records(bid, [record(review_disposition="pending")])
    token = current_reviewer.set("user-2")
    try:
        out = m.preview_record(bid, "r1")
    finally:
        current_reviewer.reset(token)
    assert "assertion" not in out["jsonl"] and "assertion" not in json.dumps(out)


def test_editorial_examples_do_not_teach_a_second_reviewer_the_first_answer(tmp_path):
    m, repo, bid = _manager(tmp_path)
    rows = [record(record_id=f"rec-{i}") for i in range(3)]
    repo.save_records(bid, rows)
    token = current_reviewer.set("user-1")
    try:
        mine = json.dumps(m.editorial_memory(bid))
    finally:
        current_reviewer.reset(token)
    token = current_reviewer.set("user-2")
    try:
        theirs = json.dumps(m.editorial_memory(bid))
    finally:
        current_reviewer.reset(token)
    assert "assertion" in mine and "assertion" not in theirs


def test_precedents_do_not_show_a_second_reviewer_the_first_answer(tmp_path):
    m, repo, bid = _manager(tmp_path)
    rows = [record(record_id=f"rec-{i}") for i in range(3)] + [record(record_id="target", second_opinion={})]
    repo.save_records(bid, rows)
    m._progressive_metadata_index = None
    token = current_reviewer.set("user-1")
    try:
        mine = json.dumps(m.metadata_precedents(bid, "target", "discourse_role"))
    finally:
        current_reviewer.reset(token)
    token = current_reviewer.set("user-2")
    try:
        theirs = json.dumps(m.metadata_precedents(bid, "target", "discourse_role"))
    finally:
        current_reviewer.reset(token)
    assert "assertion" in mine and "assertion" not in theirs


def test_unfinished_export_hides_sealed_second_opinion_values(tmp_path):
    import zipfile

    m, repo, bid = _manager(tmp_path)
    repo.save_records(bid, [record(review_disposition="pending")])
    token = current_reviewer.set("user-2")
    try:
        artifact = m.create_unfinished_export(bid)
    finally:
        current_reviewer.reset(token)

    with zipfile.ZipFile(artifact["path"]) as archive:
        exported = archive.read("records.jsonl").decode("utf-8")
        manifest = json.loads(archive.read("export_manifest.json"))
    assert "assertion" not in exported
    assert manifest["reviewer_filter_applied"] is True


def test_the_ledger_export_does_not_carry_sealed_values(tmp_path):
    from app.enrichment_ledger import EnrichmentLedger

    ledger = EnrichmentLedger(tmp_path / "l.jsonl")
    ledger.append("proposed", model="m", field="f", value="the model said this", blind=True)
    ledger.append("proposed", model="m", field="f", value="shown value", blind=False)
    ledger.append("recheck_seal", model="", field="f", value="first answer")
    ledger.append("blind_label", model="m", field="f", value="the model said this", new_value="reviewer said this", agreed=False)
    text = ledger.to_csv()
    assert "the model said this" in text  # only the decision row, after the fact
    assert text.count("the model said this") == 1 and "first answer" not in text and "shown value" in text


# ---- a guard: a new corpus-build route has to be looked at ---------------------------------------------------------

# Routes whose responses can carry a record or values derived from one. Each passes through the response filter, which
# hides a pending second opinion in any record it finds, and the channels tested above cover what it cannot see.
CARRIES_RECORDS = {
    ("GET", "/api/pdf/corpus-builds/{build_id}/records"),
    # Binary inspection export is scrubbed explicitly before the ZIP is written,
    # because FileResponse cannot be rewritten by the JSON response middleware.
    ("GET", "/api/pdf/corpus-builds/{build_id}/download-unfinished"),
    # Semantic graph nodes/edges may project reviewer-visible metadata values.
    ("GET", "/api/pdf/corpus-builds/{build_id}/semantic-content-graph"),
    ("GET", "/api/pdf/corpus-builds/{build_id}/semantic-content-graph/view"),
    # Record maps and node walks are projections of that same reviewer-presented graph.
    ("GET", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/semantic-map"),
    ("GET", "/api/pdf/corpus-builds/{build_id}/semantic-content-graph/nodes/{node_id}"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/document-intelligence/rerun"),
    ("PATCH", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/metadata"),
    ("PATCH", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/text"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/metadata-decision"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/metadata-decisions"),
    ("GET", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/metadata-cache"),
    ("DELETE", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/metadata-cache"),
    ("PATCH", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/evidence"),
    ("GET", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/evidence-suggestions"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/evidence-suggestions/llm"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/accept"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/disposition"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/review-decision"),
    # Minimal review-status is still derived from one authoritative Record.
    ("GET", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/review-status"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/records/disposition"),
    ("PATCH", "/api/pdf/corpus-builds/{build_id}/records/metadata"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/review/undo"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/review/redo"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/merge"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/from-selection"),
    ("GET", "/api/pdf/corpus-builds/{build_id}/retired-records"),
    ("GET", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/context"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/boundary-adjudication"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/split"),
    ("GET", "/api/pdf/corpus-builds/{build_id}/editorial-memory"),
    # Same per-reviewer exclusion as editorial memory (it is built by _editorial_memory).
    ("GET", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/precedents"),
    # Kept precedents are re-verified through _editorial_memory for the current reviewer.
    ("GET", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/field-precedents"),
    # Validated Research claims only; no field values of the record or its neighbours.
    # Administrator-only model diagnostics carry source/model text derived from Records.
    ("GET", "/api/pdf/corpus-builds/{build_id}/llm-live-output"),
    ("GET", "/api/pdf/corpus-builds/{build_id}/llm-trace"),
    ("GET", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/research-claims"),
    ("GET", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/preview"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/viewed"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/text-touchup"),
    ("PATCH", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/text-touchup-proposal"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/rerun-metadata"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/publish"),
    ("GET", "/api/pdf/corpus-builds/{build_id}/second-opinions"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/records/{record_id}/second-opinion"),
}
# Routes that return only build-level state (status, counters, manifest) or start work.
BUILD_LEVEL = {
    # Projection repair returns only unfiltered counts/generations, not values or records.
    ("POST", "/api/pdf/corpus-builds/{build_id}/review-queue/rebuild"),
    ("POST", "/api/pdf/corpus-builds"),
    # Returns only the build ID and its warning acknowledgements.
    ("POST", "/api/pdf/corpus-builds/{build_id}/warnings/acknowledge"),
    # Pause returns the build object like cancel does; delete returns only the deleted id.
    ("POST", "/api/pdf/corpus-builds/{build_id}/pause"),
    ("DELETE", "/api/pdf/corpus-builds/{build_id}"),
    ("GET", "/api/pdf/corpus-builds"),
    ("GET", "/api/pdf/corpus-builds/{build_id}"),
    # Reconciliation returns the same build-level readiness/validation shape after
    # recomputing it from persisted Records; it does not return Record field values.
    ("POST", "/api/pdf/corpus-builds/{build_id}/reconcile"),
    # Provider annotations derive only from source text; no reviewer decisions are embedded.
    ("GET", "/api/pdf/corpus-builds/{build_id}/document-intelligence"),
    ("PATCH", "/api/pdf/corpus-builds/{build_id}/provider-profile"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/manifest/regenerate"),
    ("PATCH", "/api/pdf/corpus-builds/{build_id}/manifest"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/confirm-manifest"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/cancel"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/settle-metadata"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/resume"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/metadata/retry"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/metadata/enrich"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/autonomous/run"),
    ("DELETE", "/api/pdf/corpus-builds/{build_id}/editorial-memory"),
    ("GET", "/api/pdf/corpus-builds/{build_id}/metadata-exemplars/diagnosis"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/metadata-exemplars/project"),
    # Reviewed alias sets hold surfaces a reviewer typed, never a record's (possibly sealed) value.
    ("GET", "/api/pdf/corpus-builds/{build_id}/semantic-aliases"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/semantic-aliases"),
    ("DELETE", "/api/pdf/corpus-builds/{build_id}/semantic-aliases/{alias_set_id}"),
    ("GET", "/api/pdf/corpus-builds/{build_id}/semantic-aliases/sources"),
    ("POST", "/api/pdf/corpus-builds/{build_id}/semantic-aliases/import"),
}


def _corpus_build_route_entries():
    """Yield (method, path) for every Corpus Builder endpoint the corpus router
    exposes.

    The decomposition moves handlers into per-workspace modules composed
    behind the corpus façade with ``include_router``, and current FastAPI
    keeps those as lazy wrappers rather than copying routes into the parent.
    Recursing through ``original_router`` reads the table the same way
    whether routes are defined directly on the router or composed into it.
    """

    def walk(routes):
        for route in routes:
            composed = getattr(route, "original_router", None)
            if composed is not None:
                yield from walk(composed.routes)
            elif getattr(route, "path", "").startswith("/api/pdf/corpus-builds"):
                for method in getattr(route, "methods", set()) - {"HEAD", "OPTIONS"}:
                    yield method, route.path

    yield from walk(corpus_routes.router.routes)


def test_every_corpus_build_route_has_been_considered_for_second_opinion_leaks():
    # Corpus Builder now owns these endpoints through its APIRouter. Inventory
    # that canonical route table directly; the earlier HTTP test verifies the
    # router is mounted into the assembled FastAPI application.
    seen = set(_corpus_build_route_entries())
    assert len(seen) > 25  # the Corpus Builder route table was actually read
    unreviewed = sorted(seen - CARRIES_RECORDS - BUILD_LEVEL)
    assert not unreviewed, (
        "New corpus-build route(s) not classified in tests/test_second_opinion_scrub.py: " + ", ".join(f"{m} {p}" for m, p in unreviewed)
        + ". Decide whether the response can carry a record or a value derived from one, and add it to CARRIES_RECORDS or BUILD_LEVEL."
    )
