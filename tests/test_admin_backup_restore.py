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

"""Behavioral coverage for the full backup/restore administration path.

Why: the backup ZIP is the crown-jewel data-protection artifact — it carries
password hashes and provider API keys, replaces the live Chroma database and
the canonical corpus tree, and a regression here is silent data loss or an
unsafe extraction surface. Previously this path had no behavioral tests.
How: drive the real ASGI endpoints against the isolated test storage, seed
real state (users, an embedded Chroma collection with explicit embeddings, a
corpus build directory), and pin: admin-only access, the consistency gate,
payload validation, zip-slip defenses, exact round-trip fidelity per domain,
mid-restore cross-domain rollback, and temp-directory hygiene (no lingering
credential-bearing snapshots).
"""

from __future__ import annotations

import io
import json
import shutil
import sys
import types
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

try:
    import chromadb  # type: ignore  # noqa: F401
except ModuleNotFoundError:
    sys.modules["chromadb"] = types.SimpleNamespace()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

from app import main  # noqa: E402
from app.auth import SESSION_COOKIE, auth_store  # noqa: E402
from app.config import settings  # noqa: E402
from app.corpus.corpus_builder import pdf_corpus_repository  # noqa: E402
from app.routers import admin as admin_router  # noqa: E402
from app.services import llm_jobs, rag_jobs, store  # noqa: E402
from app.system_store import system_store  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

ADMIN_COOKIE = "backup-test-admin-cookie"
RESEARCHER_COOKIE = "backup-test-researcher-cookie"

SESSION_USERS = {
    ADMIN_COOKIE: SimpleNamespace(id=1, username="root", role="admin", active=True),
    RESEARCHER_COOKIE: SimpleNamespace(id=2, username="researcher-one", role="researcher", active=True),
}

COLLECTION_NAME = "admin-backup-test-vectors"
POST_BACKUP_COLLECTION_NAME = "admin-backup-test-post-backup"
BUILD_ID = "build-backup-roundtrip"
ADMIN_USERNAME = "backup-admin-user"
RESEARCHER_USERNAME = "backup-researcher-user"
PDF_BYTES = b"%PDF-1.4 backup-test bytes that must survive the round trip"


@pytest.fixture()
def client(monkeypatch):
    """An admin-authenticated client with the consistency gate stubbed idle.

    The gate itself is pinned separately (409 test); stubbing it here keeps
    these tests hermetic against job state other tests may leave behind.
    """
    monkeypatch.setattr(
        auth_store, "user_for_session", lambda token: SESSION_USERS.get(token or "")
    )
    monkeypatch.setattr(admin_router, "_background_jobs_active", lambda: False)
    test_client = TestClient(main.app)
    test_client.cookies.set(SESSION_COOKIE, ADMIN_COOKIE)
    return test_client


@pytest.fixture()
def seeded_users():
    """Two real accounts. restore_users requires an active admin in the payload."""
    admin_user = auth_store.create_user(ADMIN_USERNAME, "admin-pass-1234", "admin")
    researcher_user = auth_store.create_user(RESEARCHER_USERNAME, "research-pass-1234", "researcher")
    yield admin_user, researcher_user
    with auth_store._lock, auth_store._connect() as conn:
        # Direct delete: the public delete_user/update_user guards refuse to
        # remove the last active admin, but teardown must always clean up.
        conn.execute(
            "DELETE FROM users WHERE username IN (?, ?)",
            (ADMIN_USERNAME, RESEARCHER_USERNAME),
        )


@pytest.fixture()
def seeded_corpus():
    """An embedded Chroma collection whose exact vectors must survive."""
    try:
        store.client.delete_collection(name=COLLECTION_NAME)
    except Exception:
        pass
    collection = store.client.get_or_create_collection(
        name=COLLECTION_NAME, metadata={"purpose": "backup-test"}
    )
    collection.add(
        ids=["doc-1", "doc-2"],
        documents=["First passage.", "Second passage."],
        metadatas=[{"field": "a"}, {"field": "b"}],
        embeddings=[[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
    )
    yield COLLECTION_NAME
    try:
        store.client.delete_collection(name=COLLECTION_NAME)
    except Exception:
        pass


@pytest.fixture()
def seeded_build():
    """A corpus build directory for the pdf-corpus domain of the archive."""
    build_dir = pdf_corpus_repository.root / "builds" / BUILD_ID
    build_dir.mkdir(parents=True, exist_ok=True)
    (build_dir / "build.json").write_text(
        json.dumps(
            {
                "build_id": BUILD_ID,
                "asset_id": "asset-backup-roundtrip",
                "status": "complete",
                "created_at": "2026-01-01T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    yield BUILD_ID
    shutil.rmtree(build_dir, ignore_errors=True)


@pytest.fixture()
def clean_restore_assets():
    """Remove restored-PDF assets so a failing test cannot leak them into others."""
    pdf_path, meta_path = admin_router._restore_asset_paths()
    yield pdf_path, meta_path
    pdf_path.unlink(missing_ok=True)
    meta_path.unlink(missing_ok=True)


@pytest.fixture()
def seeded_finished_job():
    """A durable finished operation record a failed restore must not destroy.

    Planted through the manager's own snapshot primitive and removed through
    its public delete, so no other test's job state is touched.
    """
    job_id = "backup-restore-history-job"
    assert (
        llm_jobs.restore_snapshot(
            [
                {
                    "id": job_id,
                    "status": "succeeded",
                    "owner": "1",
                    "created_at": "2026-01-01T00:00:00+00:00",
                    "finished_at": "2026-01-01T00:00:01+00:00",
                }
            ]
        )
        == 1
    )
    yield job_id
    try:
        llm_jobs.delete(job_id)
    except Exception:
        pass


def _workspace_payload(*, api_key: str = "") -> dict:
    profiles = [{"id": "profile-1", "api_key": api_key}] if api_key else [{"id": "profile-1"}]
    return {
        "files": [
            {"id": "file-1", "name": "chapter.pdf", "records": [{"id": "r1"}, {"id": "r2"}]}
        ],
        "prefs": {"appConfig": {"provider_profiles": profiles, "ollama_rag_concurrency": 3}},
    }


def _post_backup(test_client, *, workspace: dict | None = None, pdf_bytes: bytes | None = None, pdf_metadata: str = "{}"):
    payload = workspace if workspace is not None else _workspace_payload()
    files = {
        "workspace": (
            "workspace.json",
            io.BytesIO(json.dumps(payload).encode("utf-8")),
            "application/json",
        )
    }
    if pdf_bytes is not None:
        files["current_pdf"] = ("current.pdf", io.BytesIO(pdf_bytes), "application/pdf")
    return test_client.post(
        "/api/admin/backup", files=files, data={"pdf_metadata": pdf_metadata}
    )


def _post_restore(test_client, archive: bytes):
    return test_client.post(
        "/api/admin/restore",
        files={"backup": ("backup.zip", io.BytesIO(archive), "application/zip")},
    )


def _zip_bytes(entries: dict[str, bytes | tuple[bytes, int]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in entries.items():
            if isinstance(content, tuple):
                info = zipfile.ZipInfo(name)
                info.external_attr = content[1] << 16
                archive.writestr(info, content[0])
            else:
                archive.writestr(name, content)
    return buffer.getvalue()


def _minimal_manifest(**overrides) -> dict:
    manifest = {
        "backup_type": "derridai-full-backup",
        "format_version": 1,
        "chroma": {"collections": []},
    }
    manifest.update(overrides)
    return manifest


def _tmp_roots() -> Path:
    return Path(settings.chroma_data_root).expanduser().resolve() / ".derridai_tmp"


def _collection_payload(name: str) -> dict:
    fetched = store.client.get_collection(name=name).get(
        ids=["doc-1", "doc-2"], include=["documents", "metadatas", "embeddings"]
    )
    by_id = {
        record_id: (document, metadata, embedding)
        for record_id, document, metadata, embedding in zip(
            fetched["ids"], fetched["documents"], fetched["metadatas"], fetched["embeddings"]
        )
    }
    assert set(by_id) == {"doc-1", "doc-2"}
    return by_id


# ---------------------------------------------------------------------------
# Access control and the consistency gate
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_backup_and_restore_require_an_admin_session(monkeypatch):
    monkeypatch.setattr(
        auth_store, "user_for_session", lambda token: SESSION_USERS.get(token or "")
    )
    monkeypatch.setattr(admin_router, "_background_jobs_active", lambda: False)

    anonymous = TestClient(main.app)
    assert anonymous.post("/api/admin/backup").status_code == 401
    assert anonymous.post("/api/admin/restore").status_code == 401

    researcher = TestClient(main.app)
    researcher.cookies.set(SESSION_COOKIE, RESEARCHER_COOKIE)
    assert researcher.post("/api/admin/backup").status_code == 403
    assert researcher.post("/api/admin/restore").status_code == 403

    admin = TestClient(main.app)
    admin.cookies.set(SESSION_COOKIE, ADMIN_COOKIE)
    assert _post_backup(admin).status_code == 200


@pytest.mark.integration
def test_backup_and_restore_are_blocked_while_jobs_are_active(client, monkeypatch):
    monkeypatch.setattr(admin_router, "_background_jobs_active", lambda: True)
    backup = _post_backup(client)
    assert backup.status_code == 409
    assert "Background operations" in backup.json()["detail"]
    restore = _post_restore(client, _zip_bytes({"manifest.json": b"{}", "workspace.json": b"{}"}))
    assert restore.status_code == 409
    assert "Background operations" in restore.json()["detail"]


# ---------------------------------------------------------------------------
# Zip-slip defenses (unit level, then through the endpoint)
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    "member_name",
    [
        "../escape.txt",
        "nested/../../escape.txt",
        "/absolute/escape.txt",
        "a\\..\\escape.txt",
    ],
)
def test_safe_extract_zip_rejects_path_escape(member_name: str, tmp_path: Path):
    archive = _zip_bytes({member_name: b"evil", "ok.txt": b"fine"})
    target = tmp_path / "extract"
    target.mkdir()
    with zipfile.ZipFile(io.BytesIO(archive)) as handle:
        with pytest.raises(ValueError, match="Unsafe backup member"):
            admin_router._safe_extract_zip(handle, target)
    # Validation precedes extraction: nothing lands on disk, not even siblings.
    assert list(target.iterdir()) == []
    assert not (tmp_path / "escape.txt").exists()


@pytest.mark.unit
def test_safe_extract_zip_rejects_symlink_members(tmp_path: Path):
    archive = _zip_bytes({"link.txt": (b"/etc/passwd", 0o120777)})
    target = tmp_path / "extract"
    target.mkdir()
    with zipfile.ZipFile(io.BytesIO(archive)) as handle:
        with pytest.raises(ValueError, match="Symbolic links"):
            admin_router._safe_extract_zip(handle, target)
    assert list(target.iterdir()) == []


@pytest.mark.unit
def test_safe_extract_zip_extracts_safe_members(tmp_path: Path):
    archive = _zip_bytes({"nested/ok.txt": b"fine", "top.json": b"{}"})
    target = tmp_path / "extract"
    target.mkdir()
    with zipfile.ZipFile(io.BytesIO(archive)) as handle:
        admin_router._safe_extract_zip(handle, target)
    assert (target / "nested" / "ok.txt").read_bytes() == b"fine"
    assert (target / "top.json").read_bytes() == b"{}"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("members", "expected_detail"),
    [
        ({"../escape.txt": b"evil"}, "Unsafe backup member"),
        ({"link.txt": (b"/etc/passwd", 0o120777)}, "Symbolic links"),
    ],
    ids=["traversal", "symlink"],
)
def test_restore_rejects_unsafe_archive_members(client, members: dict, expected_detail: str):
    archive = _zip_bytes(
        {
            "manifest.json": json.dumps(_minimal_manifest()).encode(),
            "workspace.json": json.dumps({"files": [], "prefs": {}}).encode(),
            **members,
        }
    )
    response = _post_restore(client, archive)
    assert response.status_code == 400
    assert expected_detail in response.json()["detail"]


# ---------------------------------------------------------------------------
# Payload validation (backup side and restore side)
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize(
    ("workspace_bytes", "pdf_metadata", "expected_detail"),
    [
        (b"", "{}", "Workspace payload is empty."),
        (b"not-json", "{}", None),
        (b"[]", "{}", "must be a JSON object"),
        (b'{"files": "x", "prefs": {}}', "{}", "files payload is invalid"),
        (b'{"files": [], "prefs": []}', "{}", "preferences payload is invalid"),
        (b'{"files": [], "prefs": {}}', "not-json", "PDF metadata is invalid JSON."),
    ],
    ids=["empty", "not-json", "not-object", "files-not-list", "prefs-not-dict", "bad-pdf-metadata"],
)
def test_backup_rejects_invalid_workspace_payloads(
    client, workspace_bytes: bytes, pdf_metadata: str, expected_detail: str | None
):
    response = client.post(
        "/api/admin/backup",
        files={"workspace": ("workspace.json", io.BytesIO(workspace_bytes), "application/json")},
        data={"pdf_metadata": pdf_metadata},
    )
    assert response.status_code == 400
    if expected_detail is not None:
        assert expected_detail in response.json()["detail"]
    # A failed backup must not leave a snapshot (credential-bearing) behind.
    assert not list(_tmp_roots().glob("backup-*"))


@pytest.mark.integration
@pytest.mark.parametrize(
    ("archive", "expected_detail"),
    [
        (b"not-a-zip", "not a valid DerridAI ZIP backup"),
        (_zip_bytes({}), "missing manifest.json or workspace.json"),
        (
            _zip_bytes({"manifest.json": json.dumps(_minimal_manifest()).encode()}),
            "missing manifest.json or workspace.json",
        ),
        (
            _zip_bytes(
                {
                    "manifest.json": json.dumps(_minimal_manifest(backup_type="other")).encode(),
                    "workspace.json": b'{"files": [], "prefs": {}}',
                }
            ),
            "not a DerridAI full backup",
        ),
        (
            _zip_bytes(
                {
                    "manifest.json": json.dumps(_minimal_manifest(format_version=2)).encode(),
                    "workspace.json": b'{"files": [], "prefs": {}}',
                }
            ),
            "Unsupported DerridAI backup format",
        ),
        (
            _zip_bytes(
                {
                    "manifest.json": json.dumps(_minimal_manifest()).encode(),
                    "workspace.json": b"[]",
                }
            ),
            "workspace is invalid",
        ),
        (
            _zip_bytes(
                {
                    "manifest.json": json.dumps(_minimal_manifest()).encode(),
                    "workspace.json": b'{"files": [], "prefs": {}}',
                    "users.json": b"[]",
                }
            ),
            "user-account payload is invalid",
        ),
    ],
    ids=[
        "not-a-zip",
        "empty-zip",
        "no-workspace",
        "wrong-backup-type",
        "unsupported-format",
        "workspace-not-dict",
        "empty-users",
    ],
)
def test_restore_rejects_invalid_archives(client, archive: bytes, expected_detail: str):
    response = _post_restore(client, archive)
    assert response.status_code == 400
    assert expected_detail in response.json()["detail"]
    # Failure cleanup: no credential-bearing temp snapshot may linger.
    assert not list(_tmp_roots().glob("restore-*"))
    assert not list(_tmp_roots().glob("rollback-*"))


@pytest.mark.integration
def test_restore_validates_collection_payloads_before_touching_the_live_store(
    client, seeded_corpus
):
    archive = _zip_bytes(
        {
            "manifest.json": json.dumps(
                _minimal_manifest(
                    chroma={
                        "collections": [
                            {"name": "ghost", "file": "chroma/collection-00001.jsonl"}
                        ]
                    }
                )
            ).encode(),
            "workspace.json": json.dumps({"files": [], "prefs": {}}).encode(),
        }
    )
    response = _post_restore(client, archive)
    assert response.status_code == 400
    assert "payload is missing or unsafe" in response.json()["detail"]
    # The live store was never opened for replacement.
    names = [item.name for item in store.client.list_collections()]
    assert seeded_corpus in names


# ---------------------------------------------------------------------------
# The crown jewel: exact round-trip fidelity across every domain
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_full_backup_round_trip_preserves_every_domain(
    client, seeded_users, seeded_corpus, seeded_build, clean_restore_assets
):
    admin_user, researcher_user = seeded_users
    original_system = system_store.snapshot()
    system_store.set_embedding_defaults("precomputed")
    before_users = {user["username"]: user for user in auth_store.snapshot_users()}
    assert ADMIN_USERNAME in before_users
    corpus_before = _collection_payload(seeded_corpus)

    try:
        response = _post_backup(
            client,
            workspace=_workspace_payload(api_key="sk-backup-test-secret"),
            pdf_bytes=PDF_BYTES,
            pdf_metadata='{"note": "chapter one"}',
        )
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/zip")
        archive_bytes = response.content
        # The response's background task must have removed the temp snapshot.
        assert not list(_tmp_roots().glob("backup-*"))

        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
            names = set(archive.namelist())
            assert {
                "manifest.json",
                "workspace.json",
                "roles.json",
                "users.json",
                "system.json",
                "operations.json",
                "assets/current.pdf",
            } <= names
            assert any(
                name.startswith(f"pdf-corpus/builds/{BUILD_ID}/") for name in names
            )
            manifest = json.loads(archive.read("manifest.json"))
            assert manifest["backup_type"] == "derridai-full-backup"
            assert manifest["format_version"] == 1
            assert manifest["contains_credentials"] is True
            assert manifest["contains_auth_credentials"] is True
            assert manifest["auth"]["sessions_included"] is False
            assert manifest["workspace"] == {"file_count": 1, "record_count": 2}
            assert manifest["current_pdf"] == {
                "file": "assets/current.pdf",
                "filename": "current.pdf",
                "content_type": "application/pdf",
                "metadata": {"note": "chapter one"},
                "size": len(PDF_BYTES),
            }
            assert manifest["pdf_corpus"]["included"] is True
            assert manifest["pdf_corpus"]["build_count"] >= 1
            assert any(
                entry["name"] == seeded_corpus and entry["count"] == 2
                for entry in manifest["chroma"]["collections"]
            )
            stored_users = json.loads(archive.read("users.json"))
            admin_entry = next(
                user for user in stored_users if user["username"] == ADMIN_USERNAME
            )
            assert admin_entry["password_hash"] == before_users[ADMIN_USERNAME]["password_hash"]
            assert archive.read("assets/current.pdf") == PDF_BYTES

        # Mutate every domain after the backup so a no-op restore is detectable.
        post_backup_collection = store.client.get_or_create_collection(
            name=POST_BACKUP_COLLECTION_NAME
        )
        post_backup_collection.add(
            ids=["x"], documents=["x"], embeddings=[[0.5, 0.5, 0.5]]
        )
        system_store.set_embedding_defaults("chroma")
        auth_store.delete_user(researcher_user.id)

        restore = _post_restore(client, archive_bytes)
        assert restore.status_code == 200
        body = restore.json()
        assert body["ok"] is True
        # The client-uploaded canonical workspace is echoed back verbatim.
        assert body["workspace"] == _workspace_payload(api_key="sk-backup-test-secret")
        assert body["pdf_available"] is True
        assert body["pdf"] == {
            "filename": "current.pdf",
            "content_type": "application/pdf",
            "metadata": {"note": "chapter one"},
        }
        assert body["pdf_corpus_restored"] is True
        assert body["users_restored"] >= 2
        assert body["roles_restored"] >= 1

        # Chroma: exact documents and embeddings, no re-embedding; the
        # post-backup collection is gone under replace semantics.
        names = [item.name for item in store.client.list_collections()]
        assert seeded_corpus in names
        assert POST_BACKUP_COLLECTION_NAME not in names
        corpus_after = _collection_payload(seeded_corpus)
        assert corpus_after.keys() == corpus_before.keys()
        for record_id in corpus_before:
            before_doc, before_meta, before_embedding = corpus_before[record_id]
            after_doc, after_meta, after_embedding = corpus_after[record_id]
            assert after_doc == before_doc
            assert after_meta == before_meta
            assert after_embedding == pytest.approx(before_embedding)

        # Auth: the deleted account is back with its original credential hash.
        restored_users = {user["username"]: user for user in auth_store.snapshot_users()}
        assert restored_users[RESEARCHER_USERNAME]["password_hash"] == (
            before_users[RESEARCHER_USERNAME]["password_hash"]
        )
        assert restored_users[ADMIN_USERNAME]["password_hash"] == (
            before_users[ADMIN_USERNAME]["password_hash"]
        )

        # System: the pre-backup embedding default is back.
        assert system_store.snapshot()["settings"]["embedding_defaults"][
            "embedding_provider"
        ] == "precomputed"

        # Corpus: the build directory is back on disk.
        build_json = pdf_corpus_repository.root / "builds" / BUILD_ID / "build.json"
        assert build_json.exists()
        assert json.loads(build_json.read_text(encoding="utf-8"))["build_id"] == BUILD_ID

        # Restored PDF: served with its recorded filename and metadata.
        pdf_response = client.get("/api/admin/restore/current-pdf")
        assert pdf_response.status_code == 200
        assert pdf_response.content == PDF_BYTES
        assert "current.pdf" in pdf_response.headers.get("content-disposition", "")
    finally:
        system_store.restore_snapshot(original_system)


@pytest.mark.integration
def test_restore_invalidates_corpus_write_tokens_and_fingerprint_memos(
    client, seeded_users, seeded_corpus, seeded_build, clean_restore_assets
):
    """A corpus-domain restore must not leave pre-restore change state behind.

    The restore replaces the corpus tree on disk under the long-lived
    repository and manager. The in-memory per-Record write tokens and the
    pass-learning fingerprint memos then describe content that no longer
    exists: kept alive, they would judge a restored Record unchanged and
    serve it pre-restore derivations. The restore must drop both.
    """
    from app.corpus.corpus_builder import pdf_corpus_builds

    record_id = "record-backup-roundtrip"
    # Simulate the state an enrichment task leaves behind on the pre-restore
    # tree: the Record sits at write token 1 with its fingerprint memoized
    # against that token.
    with pdf_corpus_repository._lock:
        pdf_corpus_repository._record_write_tokens.setdefault(BUILD_ID, {})[
            record_id
        ] = 1
    pdf_corpus_builds._pass_learning_fingerprint_memo(BUILD_ID).put(
        record_id, 1, "pre-restore-fingerprint"
    )
    try:
        archive_bytes = _post_backup(client).content
        restore = _post_restore(client, archive_bytes)
        assert restore.status_code == 200
        assert restore.json()["pdf_corpus_restored"] is True

        # Neither change state survives the tree replacement.
        assert pdf_corpus_repository.record_write_tokens(BUILD_ID) == {}
        assert (
            pdf_corpus_builds._pass_learning_fingerprint_memo(BUILD_ID).get(
                record_id, 1
            )
            is None
        )
    finally:
        with pdf_corpus_repository._lock:
            pdf_corpus_repository._record_write_tokens.pop(BUILD_ID, None)
        pdf_corpus_builds._pass_learning_fingerprint_memos.pop(BUILD_ID, None)


@pytest.mark.integration
def test_manifest_flags_provider_credentials_only_when_keys_are_present(client, monkeypatch):
    monkeypatch.setattr(
        admin_router,
        "system_store",
        SimpleNamespace(snapshot=lambda: {"researcher_provider_profiles": []}),
    )
    response = _post_backup(client, workspace=_workspace_payload())
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    assert manifest["contains_credentials"] is False
    assert manifest["auth"]["sessions_included"] is False


# ---------------------------------------------------------------------------
# Cross-domain rollback: a failed restore must leave the live store intact
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_restore_failure_during_auth_rolls_back_chroma_and_accounts(
    client, seeded_users, seeded_corpus
):
    """An invalid role payload fails inside the auth block.

    This test proves the early-failure path only: Chroma (replaced by nuke)
    is rolled back and the live accounts are re-asserted. The full
    every-domain guarantee — including the operation history, PDF asset, and
    corpus tree restored after the auth block — is pinned by
    test_restore_failure_midway_rolls_back_every_touched_domain below.
    """
    collection_before = _collection_payload(seeded_corpus)
    bad_roles = [{"id": "BAD ROLE ID", "name": "bad", "permissions": []}]
    archive = _zip_bytes(
        {
            "manifest.json": json.dumps(_minimal_manifest()).encode(),
            "workspace.json": json.dumps({"files": [], "prefs": {}}).encode(),
            "roles.json": json.dumps(bad_roles).encode(),
        }
    )
    response = _post_restore(client, archive)
    assert response.status_code == 400
    assert "Invalid role id" in response.json()["detail"]

    # Chroma was replaced (nuke) and then rolled back: exact contents return.
    names = [item.name for item in store.client.list_collections()]
    assert seeded_corpus in names
    corpus_after = _collection_payload(seeded_corpus)
    assert corpus_after.keys() == collection_before.keys()
    for record_id in collection_before:
        before_doc, before_meta, before_embedding = collection_before[record_id]
        after_doc, after_meta, after_embedding = corpus_after[record_id]
        assert after_doc == before_doc
        assert after_meta == before_meta
        assert after_embedding == pytest.approx(before_embedding)

    # Auth survived: the roles failure happened before any user mutation, and
    # the rollback path re-asserts the live accounts.
    usernames = {user["username"] for user in auth_store.snapshot_users()}
    assert {ADMIN_USERNAME, RESEARCHER_USERNAME} <= usernames

    # No credential-bearing temp snapshot may linger after the failure.
    assert not list(_tmp_roots().glob("restore-*"))
    assert not list(_tmp_roots().glob("rollback-*"))


@pytest.mark.integration
def test_restore_failure_midway_rolls_back_every_touched_domain(
    client,
    seeded_users,
    seeded_corpus,
    seeded_finished_job,
    clean_restore_assets,
    monkeypatch,
):
    """A failure after the auth block must undo every domain it touched.

    Pre-fix, the operation-history, current-PDF, and corpus restores ran
    after the rollback-protected block with no compensation: a manager
    failure there left the vector store replaced, the finished job history
    destroyed, and the previous PDF asset deleted, reported as a bare 400.
    """
    collection_before = _collection_payload(seeded_corpus)
    pdf_path, meta_path = admin_router._restore_asset_paths()
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    pdf_path.write_bytes(b"%PDF-1.4 pre-restore asset that must survive")
    meta_path.write_text(json.dumps({"filename": "before.pdf"}), encoding="utf-8")

    real_restore = rag_jobs.restore_snapshot
    calls = {"count": 0}

    def flaky_restore(jobs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("injected operations failure")
        return real_restore(jobs)

    monkeypatch.setattr(rag_jobs, "restore_snapshot", flaky_restore)

    archive = _zip_bytes(
        {
            "manifest.json": json.dumps(_minimal_manifest()).encode(),
            "workspace.json": json.dumps({"files": [], "prefs": {}}).encode(),
            "operations.json": json.dumps(
                {"llm": [], "llm_tool": [], "rag": [], "upsert": []}
            ).encode(),
        }
    )
    response = _post_restore(client, archive)
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "injected operations failure" in detail
    assert "rolled back" in detail

    # Chroma was replaced (nuke) and then rolled back: exact contents return.
    names = [item.name for item in store.client.list_collections()]
    assert seeded_corpus in names
    corpus_after = _collection_payload(seeded_corpus)
    assert corpus_after.keys() == collection_before.keys()
    for record_id in collection_before:
        before_doc, before_meta, before_embedding = collection_before[record_id]
        after_doc, after_meta, after_embedding = corpus_after[record_id]
        assert after_doc == before_doc
        assert after_meta == before_meta
        assert after_embedding == pytest.approx(before_embedding)

    # The finished operation record the restore destroyed is back.
    assert seeded_finished_job in [job.get("id") for job in llm_jobs.snapshot()]

    # The previous current-PDF asset is back, not the restore's (absent) one.
    assert pdf_path.read_bytes() == b"%PDF-1.4 pre-restore asset that must survive"
    assert json.loads(meta_path.read_text(encoding="utf-8"))["filename"] == "before.pdf"

    # Accounts survived, and no temp or rollback directory lingers.
    usernames = {user["username"] for user in auth_store.snapshot_users()}
    assert {ADMIN_USERNAME, RESEARCHER_USERNAME} <= usernames
    assert not list(_tmp_roots().glob("restore-*"))
    assert not list(_tmp_roots().glob("rollback-*"))


@pytest.mark.integration
def test_failed_restore_restores_the_previous_rag_concurrency_limit(
    client, seeded_corpus, clean_restore_assets, monkeypatch
):
    """A restore that fails while applying the concurrency limit must undo it.

    The backup's Ollama concurrency limit is applied to the live manager and
    the shared capacity coordinator as the restore's last mutation. Like
    every touched domain, a failure at that point must put the pre-restore
    limit back; before the fix the limit was never snapshotted, so a failed
    restore left the running limit silently changed.
    """
    original_limit = int(rag_jobs.concurrency_status()["ollama_max_concurrent"])
    changed_limit = 5 if original_limit != 5 else 6
    rag_jobs.set_ollama_limit(changed_limit)
    try:
        real_set = rag_jobs.set_ollama_limit

        def failing_set(limit):
            result = real_set(limit)
            if int(limit) != changed_limit:
                # The manager already holds the new value when the error
                # surfaces, exactly as a partial application would.
                raise RuntimeError("injected limit failure")
            return result

        monkeypatch.setattr(rag_jobs, "set_ollama_limit", failing_set)
        archive = _zip_bytes(
            {
                "manifest.json": json.dumps(_minimal_manifest()).encode(),
                "workspace.json": json.dumps(
                    {
                        "files": [],
                        "prefs": {"appConfig": {"ollama_rag_concurrency": 3}},
                    }
                ).encode(),
            }
        )
        response = _post_restore(client, archive)
        assert response.status_code == 400
        assert "injected limit failure" in response.json()["detail"]

        # The pre-restore limit is back, not the backup's.
        assert (
            int(rag_jobs.concurrency_status()["ollama_max_concurrent"])
            == changed_limit
        )
    finally:
        # real_set bypasses the patched attribute, which is still in place
        # until fixture teardown and would reject the restore value.
        real_set(original_limit)


@pytest.mark.integration
def test_failed_restore_removes_roles_the_failed_restore_created(
    client, seeded_users
):
    """A failed restore must not leave roles it created behind.

    The role compensation upserts the pre-restore snapshot back, which
    cannot remove a role the failed restore added. Roles absent from the
    snapshot were created during the restore window, so they go — together
    with their assignments and permissions.
    """
    assert "extra-role" not in auth_store.role_ids()
    existing_roles = auth_store.snapshot_roles()
    archive = _zip_bytes(
        {
            "manifest.json": json.dumps(_minimal_manifest()).encode(),
            "workspace.json": json.dumps({"files": [], "prefs": {}}).encode(),
            "roles.json": json.dumps(
                existing_roles
                + [{"id": "extra-role", "name": "Extra", "permissions": []}]
            ).encode(),
            # An invalid account: the users block fails after roles applied.
            "users.json": json.dumps([{"username": "x"}]).encode(),
        }
    )
    try:
        response = _post_restore(client, archive)
        assert response.status_code == 400
        # The role the failed restore created is gone; the pre-existing
        # roles are untouched.
        assert "extra-role" not in auth_store.role_ids()
        assert {role["id"] for role in existing_roles} <= auth_store.role_ids()
    finally:
        if "extra-role" in auth_store.role_ids():
            auth_store.delete_role("extra-role")


@pytest.mark.integration
def test_restore_rejects_invalid_operations_before_touching_any_domain(
    client, seeded_corpus, seeded_finished_job
):
    """An unparseable operations.json must be rejected before the first write.

    Pre-fix, the archive was extracted, Chroma was nuked and re-restored, and
    finished job history was destroyed BEFORE operations.json was even read —
    the parse failure then arrived as a 400 over an already-mutated store.
    """
    collection_before = _collection_payload(seeded_corpus)
    archive = _zip_bytes(
        {
            "manifest.json": json.dumps(_minimal_manifest()).encode(),
            "workspace.json": json.dumps({"files": [], "prefs": {}}).encode(),
            "operations.json": b"{ this is not valid json",
        }
    )
    response = _post_restore(client, archive)
    assert response.status_code == 400
    assert "operations" in response.json()["detail"].lower()

    # Nothing was mutated: the archive was rejected before any destructive step.
    names = [item.name for item in store.client.list_collections()]
    assert seeded_corpus in names
    corpus_after = _collection_payload(seeded_corpus)
    assert corpus_after.keys() == collection_before.keys()
    assert seeded_finished_job in [job.get("id") for job in llm_jobs.snapshot()]


@pytest.mark.integration
def test_restore_rejects_declared_pdf_missing_from_archive(
    client, clean_restore_assets
):
    """An archive that declares a current PDF it does not carry must be rejected.

    Pre-fix, the previous asset was deleted first and the missing file was
    then silently skipped, so a broken archive quietly destroyed the restored
    PDF instead of failing the restore.
    """
    pdf_path, meta_path = admin_router._restore_asset_paths()
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    pdf_path.write_bytes(PDF_BYTES)
    meta_path.write_text(json.dumps({"filename": "chapter.pdf"}), encoding="utf-8")

    archive = _zip_bytes(
        {
            "manifest.json": json.dumps(
                _minimal_manifest(
                    current_pdf={"file": "assets/current.pdf", "filename": "chapter.pdf"}
                )
            ).encode(),
            "workspace.json": json.dumps({"files": [], "prefs": {}}).encode(),
            # Deliberately no assets/current.pdf member.
        }
    )
    response = _post_restore(client, archive)
    assert response.status_code == 400
    assert "assets/current.pdf" in response.json()["detail"]

    # The previously restored asset is untouched by a rejected restore.
    assert pdf_path.read_bytes() == PDF_BYTES
    served = client.get("/api/admin/restore/current-pdf")
    assert served.status_code == 200
    assert served.content == PDF_BYTES


@pytest.mark.integration
def test_restore_preserves_recovery_artifacts_when_rollback_fails(
    client, seeded_corpus, monkeypatch
):
    """When compensation itself fails, artifacts must survive and be reported.

    Pre-fix, rollback failures were logged only and the finally block deleted
    the rollback directory unconditionally, destroying the only recovery
    artifacts while reporting nothing about the failure.
    """
    real_chroma_restore = store.restore_logical_backup
    chroma_calls = {"count": 0}

    def flaky_chroma_restore(*args, **kwargs):
        chroma_calls["count"] += 1
        if chroma_calls["count"] == 2:  # the compensation call
            raise RuntimeError("injected rollback failure")
        return real_chroma_restore(*args, **kwargs)

    monkeypatch.setattr(store, "restore_logical_backup", flaky_chroma_restore)

    real_rag_restore = rag_jobs.restore_snapshot
    rag_calls = {"count": 0}

    def flaky_rag_restore(jobs):
        rag_calls["count"] += 1
        if rag_calls["count"] == 1:
            raise RuntimeError("injected operations failure")
        return real_rag_restore(jobs)

    monkeypatch.setattr(rag_jobs, "restore_snapshot", flaky_rag_restore)

    preserved_dirs: list[Path] = []
    try:
        archive = _zip_bytes(
            {
                "manifest.json": json.dumps(_minimal_manifest()).encode(),
                "workspace.json": json.dumps({"files": [], "prefs": {}}).encode(),
                "operations.json": json.dumps(
                    {"llm": [], "llm_tool": [], "rag": [], "upsert": []}
                ).encode(),
            }
        )
        response = _post_restore(client, archive)
        assert response.status_code == 400
        detail = response.json()["detail"]
        assert "injected operations failure" in detail
        assert "rollback" in detail.lower()

        # The recovery artifacts survive for manual recovery...
        preserved_dirs = list(_tmp_roots().glob("rollback-*"))
        assert len(preserved_dirs) == 1
        assert str(preserved_dirs[0]) in detail

        # ...but the credential-bearing extraction temp must not.
        assert not list(_tmp_roots().glob("restore-*"))
    finally:
        for directory in preserved_dirs:
            shutil.rmtree(directory, ignore_errors=True)


@pytest.mark.integration
def test_backup_and_restore_reject_concurrent_admission(client):
    """Backup and restore must serialize: one at a time, conflict otherwise.

    Pre-fix there was no admission lock at all: a second backup/restore could
    interleave with the first, and a backup could read state mid-restore.
    """
    assert not admin_router._ADMISSION_LOCK.locked()
    admin_router._ADMISSION_LOCK.acquire()
    try:
        backup = _post_backup(client)
        assert backup.status_code == 409
        assert "already in progress" in backup.json()["detail"]

        archive = _zip_bytes(
            {
                "manifest.json": json.dumps(_minimal_manifest()).encode(),
                "workspace.json": json.dumps({"files": [], "prefs": {}}).encode(),
            }
        )
        restore = _post_restore(client, archive)
        assert restore.status_code == 409
        assert "already in progress" in restore.json()["detail"]
    finally:
        admin_router._ADMISSION_LOCK.release()

    # After release, admission works again (the lock is not left broken).
    assert _post_backup(client).status_code == 200


# ---------------------------------------------------------------------------
# Restored current-PDF asset lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_restored_current_pdf_is_served_then_cleared(
    client, seeded_users, clean_restore_assets
):
    # Restore requires a non-empty account payload (an empty-users backup
    # could lock every operator out), so the archive must carry real users.
    backup = _post_backup(client, pdf_bytes=PDF_BYTES)
    assert backup.status_code == 200
    restore = _post_restore(client, backup.content)
    assert restore.status_code == 200
    assert restore.json()["pdf_available"] is True

    served = client.get("/api/admin/restore/current-pdf")
    assert served.status_code == 200
    assert served.content == PDF_BYTES
    assert served.headers["content-type"] == "application/pdf"

    # An archive without a current PDF clears the previously restored asset.
    archive_without_pdf = _zip_bytes(
        {
            "manifest.json": json.dumps(_minimal_manifest()).encode(),
            "workspace.json": json.dumps({"files": [], "prefs": {}}).encode(),
        }
    )
    restore_again = _post_restore(client, archive_without_pdf)
    assert restore_again.status_code == 200
    body = restore_again.json()
    assert body["pdf_available"] is False
    assert body["pdf"] == {}
    assert client.get("/api/admin/restore/current-pdf").status_code == 404


@pytest.fixture()
def seeded_stage_cache():
    """The Corpus Builder stage-cache directory of the pdf-corpus domain."""
    cache_dir = pdf_corpus_repository.root / "stage_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "layers-v1.sqlite3").write_bytes(b"disposable-layer-bytes")
    yield cache_dir
    shutil.rmtree(cache_dir, ignore_errors=True)


@pytest.mark.integration
def test_backup_excludes_the_stage_cache_and_declares_it(client, seeded_build, seeded_stage_cache):
    """The archive still carries the corpus domain while omitting the disposable cache, and the manifest says so (§4.10)."""
    response = _post_backup(client)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/zip")
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = archive.namelist()
        # The corpus domain is still backed up...
        assert any(name.startswith(f"pdf-corpus/builds/{BUILD_ID}/") for name in names)
        # ...but the rebuildable cache is not, at any depth.
        assert not any("stage_cache" in name for name in names)
        manifest = json.loads(archive.read("manifest.json"))
        notes = " ".join(manifest.get("notes") or [])
        assert "stage cache" in notes.lower()


@pytest.mark.integration
def test_clearing_the_stage_cache_reports_the_count_and_keeps_builds(client, seeded_build):
    """The manual clear (§6) deletes the disposable layer store in batches, reports the count, and never touches build state."""
    from app.corpus import stage_cache as sc

    cache_dir = pdf_corpus_repository.root / "stage_cache"
    store = sc.get_stage_store(pdf_corpus_repository.root)
    try:
        store.publish_batch(
            [
                sc.PublishEntry(
                    layer_key=f"layer-{i}",
                    stage="boundary",
                    model_identity=sc.ModelIdentity(strength=sc.IDENTITY_TAG, value="model-x"),
                    meta={},
                    payload=b"disposable",
                )
                for i in range(3)
            ]
        )
        response = client.delete("/api/admin/corpus-stage-cache")
        assert response.status_code == 200
        assert response.json() == {"ok": True, "deleted": 3}
        assert store.stats() == {"count": 0, "bytes": 0}
        # The build workspace is untouched: the cache is disposable, the build is not.
        assert (pdf_corpus_repository.root / "builds" / BUILD_ID).exists()
    finally:
        shutil.rmtree(cache_dir, ignore_errors=True)


@pytest.mark.integration
def test_clearing_the_stage_cache_rejects_unauthorized_callers_without_mutating_it(monkeypatch):
    """The manual clear is admin-only, and rejected callers cannot touch the store.

    The endpoint relies on the authentication middleware plus the route
    policy's default-deny for non-admin surfaces; this pins that contract for
    the stage-cache clear itself and proves rejected requests leave the
    disposable layer store exactly as they found it.
    """
    from app.corpus import stage_cache as sc

    monkeypatch.setattr(
        auth_store, "user_for_session", lambda token: SESSION_USERS.get(token or "")
    )
    monkeypatch.setattr(admin_router, "_background_jobs_active", lambda: False)

    cache_dir = pdf_corpus_repository.root / "stage_cache"
    store = sc.get_stage_store(pdf_corpus_repository.root)
    try:
        store.publish_batch(
            [
                sc.PublishEntry(
                    layer_key="layer-authz",
                    stage="boundary",
                    model_identity=sc.ModelIdentity(strength=sc.IDENTITY_TAG, value="model-x"),
                    meta={},
                    payload=b"disposable",
                )
            ]
        )

        anonymous = TestClient(main.app)
        assert anonymous.delete("/api/admin/corpus-stage-cache").status_code == 401

        researcher = TestClient(main.app)
        researcher.cookies.set(SESSION_COOKIE, RESEARCHER_COOKIE)
        assert researcher.delete("/api/admin/corpus-stage-cache").status_code == 403

        # Neither rejected caller deleted anything.
        assert store.stats() == {"count": 1, "bytes": len(b"disposable")}

        admin = TestClient(main.app)
        admin.cookies.set(SESSION_COOKIE, ADMIN_COOKIE)
        response = admin.delete("/api/admin/corpus-stage-cache")
        assert response.status_code == 200
        assert response.json() == {"ok": True, "deleted": 1}
        assert store.stats() == {"count": 0, "bytes": 0}
    finally:
        shutil.rmtree(cache_dir, ignore_errors=True)
