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

"""NUKE returns DerridAI to the same empty first-run state as a fresh data directory.

Why: the previous reset only deleted Chroma collections and browser IndexedDB, leaving
users, provider profiles, PDF corpora, and job history in place. After NUKE the next
load must ask for a new administrator, with shipped locales and no corpus data.
How: drives AuthStore / SystemStore / ChromaStore.nuke against temporary paths, then
calls the admin nuke route with the live job managers stubbed idle.
"""

from __future__ import annotations

import sqlite3
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException
from starlette.responses import Response

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

from app import auth
from app import chroma_store as cs
from app import system_store as system_store_mod
from app.auth import DEFAULT_RESEARCHER_CAPABILITIES, AuthStore
from app.jobs import job_state
from app.persistence import SQLiteJobRepository, SQLiteSystemRepository
from app.system_store import SystemStore


def configure_auth(monkeypatch, tmp_path: Path) -> None:
    """Point AuthStore at a temp database with cheap password hashing."""
    monkeypatch.setattr(auth, "PBKDF2_ITERATIONS", 1_000)
    monkeypatch.setattr(
        auth,
        "settings",
        SimpleNamespace(
            auth_db_path=str(tmp_path / "auth.sqlite3"),
            auth_login_max_failures=5,
            auth_login_lockout_seconds=300,
        ),
    )


def test_auth_reset_returns_to_bootstrap_and_builtin_roles(monkeypatch, tmp_path: Path):
    """Users, sessions, lockouts, and custom roles disappear; bootstrap works again."""
    configure_auth(monkeypatch, tmp_path)
    store = AuthStore()
    admin = store.bootstrap_admin("owner", "secret-password")
    token = store.create_session(admin.id)
    store.create_user("reader", "secret-password", "researcher")
    store.create_role("Reviewer", "Custom review role")
    store.authenticate("reader", "wrong-password")
    store.set_role_permissions("researcher", [])

    result = store.reset_to_fresh_install()

    assert result["deleted_users"] == 2
    assert result["deleted_custom_roles"] == 1
    assert store.bootstrap_required() is True
    assert store.user_for_session(token) is None
    assert store.role_ids() == {"admin", "researcher"}
    assert set(store.capabilities_for_role("researcher")) == set(DEFAULT_RESEARCHER_CAPABILITIES)

    created = store.bootstrap_admin("fresh-admin", "new-secret")
    assert created.username == "fresh-admin"
    assert created.role == "admin"
    assert created.id == 1
    assert store.bootstrap_required() is False


def test_system_reset_reseeds_locales_and_clears_jobs(tmp_path: Path, monkeypatch):
    """Provider profiles, annotations, job rows, and derived state are dropped.

    A fresh data directory holds no derived state either, so the reset must
    also clear the adjudication cache, metadata memory bindings/outbox,
    generated claims, support bindings, durable Research responses, record
    build provenance, and semantic-map state; otherwise stale answers or
    provenance from the discarded corpus could resurface after a reset.
    """
    db_path = tmp_path / "system.sqlite3"
    repo = SQLiteSystemRepository(db_path)
    monkeypatch.setattr(system_store_mod, "system_repository", repo)
    store = SystemStore()
    store.set_researcher_profiles([
        {"id": "local", "name": "Local", "type": "ollama", "base_url": "http://ollama", "model": "x"},
    ])
    store.add_annotation({"note": "keep me", "user_id": 3})
    jobs = SQLiteJobRepository(db_path)
    jobs.upsert({
        "id": "job-1",
        "type": "llm",
        "status": "completed",
        "created_at": "2026-09-19T00:00:00+00:00",
        "owner": "owner",
    })
    # One row in every derived/operational table the reset must not keep.
    repo.put_adjudication_cache("cache-1", "r1", "speaker", "single", "hash-1", {"value": "x"})
    repo.put_memory_binding({"binding_id": "b1", "record_id": "r1", "field_id": "f1", "value": "x"})
    repo.mark_semantic_memory_dirty("metadata_exemplars", record_id="r1")
    repo.put_generated_claim({"claim_id": "c1", "claim_text": "t", "run_id": "run-1"})
    repo.put_claim_support_binding({
        "support_binding_id": "s1", "claim_id": "c1",
        "relation": "supports", "record_id": "r1",
    })
    repo.put_response_memory({"response_id": "resp-1", "owner": "owner", "question": "q", "answer": "a"})
    repo.set_record_build_provenance("r1", "build-1", work="W")
    repo.mark_semantic_map_dirty("build-1")
    repo.mark_semantic_map_dirty("build-1")  # generation 2
    repo.put_semantic_map_projection("work", "w1", "build-1", 2, {"nodes": []}, work="W")

    result = store.reset_to_fresh_install()

    assert result["languages"] == ["en-US", "fr-CA"]
    assert result["profiles"] == 0
    assert result["annotations"] == 0
    assert store.researcher_profiles() == []
    assert store.list_annotations() == []
    languages = store.repository.load()["languages"]
    assert set(languages) == {"en-US", "fr-CA"}
    assert languages["en-US"]["name"] == "English"
    assert languages["fr-CA"]["name"] == "Français"
    assert "content_policy" not in languages["en-US"]
    assert jobs.load("llm") == []
    with sqlite3.connect(db_path) as conn:
        assert int(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]) == 0
    # Derived/operational tables are empty, matching a fresh data directory.
    assert store.get_adjudication_cache("cache-1") is None
    assert store.list_memory_bindings(record_id="r1") == []
    assert store.list_semantic_memory_dirty("metadata_exemplars") == []
    assert store.list_generated_claims(run_id="run-1") == []
    assert store.list_claim_support_bindings("c1") == []
    assert store.get_response_memory("resp-1") is None
    assert store.list_response_memory() == []
    assert store.get_record_build_id("r1") is None
    # semantic_map_build_state is read-modify-write, so assert deletion
    # behaviorally: a fresh insert restarts at generation 1 (was 2).
    assert repo.mark_semantic_map_dirty("build-1") == 1
    assert store.get_semantic_map_projection("work", "w1", "build-1") is None


def test_chroma_nuke_removes_catalog_files(tmp_path: Path):
    """Collection directories and chroma.sqlite3 are removed; .gitkeep is kept."""
    root = tmp_path / "chroma"
    (root / "uuid-collection").mkdir(parents=True)
    (root / "chroma.sqlite3").write_text("catalog", encoding="utf-8")
    (root / ".gitkeep").write_text("", encoding="utf-8")

    class FakeCollection:
        def __init__(self, name: str) -> None:
            self.name = name

    class FakeClient:
        def __init__(self) -> None:
            self.names = ["works", "derridai_response_cache"]
            self.deleted: list[str] = []

        def list_collections(self):
            return [FakeCollection(name) for name in list(self.names)]

        def delete_collection(self, name: str) -> None:
            self.deleted.append(name)
            self.names.remove(name)

    store = cs.ChromaStore.__new__(cs.ChromaStore)
    client = FakeClient()
    store._client = client
    store._path = str(root)
    store._data_root = tmp_path

    result = store.nuke()

    assert result["deleted_collections"] == 2
    assert client.deleted == ["works", "derridai_response_cache"]
    assert store._client is None
    assert (root / ".gitkeep").exists()
    assert not (root / "chroma.sqlite3").exists()
    assert not (root / "uuid-collection").exists()


def test_nuke_releases_the_shared_system_so_the_wiped_path_stays_writable(tmp_path: Path):
    """NUKE must close chromadb's per-path System before wiping its files.

    chromadb caches a process-wide System (with open SQLite handles) per
    path and releases it only on an explicit close(); garbage collection
    never does. Reopening a wiped path under that stale System made every
    later write fail with "attempt to write a readonly database" until the
    process restarted, which broke NUKE and full restore on a live embedded
    server. This test proves the same path is writable again in-process.
    """
    import chromadb

    root = tmp_path / "chroma-reuse"
    store = cs.ChromaStore.__new__(cs.ChromaStore)
    store._client = None
    store._mode = "embedded"
    store._path = str(root)
    store._data_root = tmp_path
    store._http = {}

    client = chromadb.PersistentClient(path=str(root))
    collection = client.get_or_create_collection(name="nuke-reuse-probe")
    collection.add(ids=["a"], documents=["doc"], embeddings=[[1.0, 0.0, 0.0]])
    store._client = client

    result = store.nuke()

    assert result["deleted_collections"] == 1
    assert not (root / "chroma.sqlite3").exists()
    reopened = store.client
    after = reopened.get_or_create_collection(name="after-nuke-probe")
    after.add(ids=["x"], documents=["x"], embeddings=[[0.5, 0.5, 0.5]])
    assert after.count() == 1
    reopened.close()


def test_nuke_route_blocked_when_jobs_are_active(monkeypatch):
    """Active background work still returns HTTP 409 and does not reset state."""
    from app.routers import admin as admin_routes

    monkeypatch.setattr(admin_routes.llm_jobs, "active_count", lambda: 1)
    try:
        admin_routes.nuke(Response())
        raise AssertionError("expected HTTP 409")
    except HTTPException as exc:
        assert exc.status_code == 409


def test_nuke_route_clears_session_and_reports_bootstrap(monkeypatch, tmp_path: Path):
    """The admin route wipes corpus trees, resets stores, invalidates corpus
    write state, and expires the session cookie."""
    from app.routers import admin as admin_routes

    data_root = tmp_path / "data"
    chroma_dir = data_root / "chroma"
    pdf_root = data_root / ".home" / "pdf-corpus"
    for part in ("assets", "builds", "publications"):
        (pdf_root / part).mkdir(parents=True, exist_ok=True)
    (pdf_root / "assets" / "keep.pdf").write_bytes(b"%PDF")
    (data_root / ".derridai_tmp" / "scratch").mkdir(parents=True)
    chroma_dir.mkdir(parents=True)

    class IdleJobs:
        def active_count(self) -> int:
            return 0

        def clear_all(self) -> int:
            return 2

    class FakeChroma:
        def nuke(self) -> dict[str, object]:
            return {"deleted_collections": 3, "removed_paths": 1, "path": str(chroma_dir)}

    class FakeCorpusRepo:
        root = pdf_root

    class FakeCorpusBuilds:
        def active_count(self) -> int:
            return 0

        def seal_corpus_write_state(self) -> None:
            self.sealed = True

        def reset_in_memory_state(self) -> None:
            self.reset = True

        def invalidate_corpus_write_state(self) -> None:
            self.invalidated = True

    monkeypatch.setattr(admin_routes, "llm_jobs", IdleJobs())
    monkeypatch.setattr(admin_routes, "llm_tool_jobs", IdleJobs())
    monkeypatch.setattr(admin_routes, "rag_jobs", IdleJobs())
    monkeypatch.setattr(admin_routes, "upsert_jobs", IdleJobs())
    # capture_jobs and document_nlp_pack_jobs stay real so their durable
    # clear_all() path still runs, but against an isolated empty ledger: rows
    # another suite persisted into the process-shared job repository must not
    # change the reported cleared_jobs count.
    monkeypatch.setattr(job_state, "job_repository", SQLiteJobRepository(tmp_path / "jobs-ledger.sqlite3"))
    monkeypatch.setattr(admin_routes, "store", FakeChroma())
    monkeypatch.setattr(admin_routes, "pdf_corpus_repository", FakeCorpusRepo())
    builds = FakeCorpusBuilds()
    monkeypatch.setattr(admin_routes, "pdf_corpus_builds", builds)
    monkeypatch.setattr(admin_routes, "settings", replace(admin_routes.settings, chroma_data_root=str(data_root)))

    configure_auth(monkeypatch, tmp_path)
    auth_store = AuthStore()
    auth_store.bootstrap_admin("owner", "secret-password")
    monkeypatch.setattr(admin_routes, "auth_store", auth_store)

    repo = SQLiteSystemRepository(tmp_path / "system.sqlite3")
    monkeypatch.setattr(system_store_mod, "system_repository", repo)
    system = SystemStore()
    system.set_researcher_profiles([
        {"id": "local", "name": "Local", "type": "ollama", "base_url": "http://ollama", "model": "x"},
    ])
    monkeypatch.setattr(admin_routes, "system_store", system)

    response = Response()
    payload = admin_routes.nuke(response)

    assert payload["ok"] is True
    assert payload["bootstrap_required"] is True
    assert payload["cleared_jobs"] == 8
    assert payload["auth"]["deleted_users"] == 1
    assert auth_store.bootstrap_required() is True
    assert system.researcher_profiles() == []
    assert not (pdf_root / "assets" / "keep.pdf").exists()
    assert (pdf_root / "assets").is_dir()
    assert not (data_root / ".derridai_tmp").exists()
    assert builds.reset is True
    # The corpus tree was deleted under the live repository, so the write
    # counters and fingerprint memos describing pre-NUKE content must be
    # dropped too (the same guard the restore path applies).
    assert builds.invalidated is True
    # The seal runs BEFORE the tree is replaced: the manager's daemon flush
    # timer is not covered by the 409 background-jobs guard, so anything
    # still buffered against the dying tree must be dropped, not flushed.
    assert builds.sealed is True
    cookie = response.headers.get("set-cookie", "")
    assert "derridai_session=" in cookie
    assert "Max-Age=0" in cookie or "max-age=0" in cookie.lower()
