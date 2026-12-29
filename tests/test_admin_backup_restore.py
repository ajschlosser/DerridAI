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
from app.corpus_builder import pdf_corpus_repository  # noqa: E402
from app.routers import admin as admin_router  # noqa: E402
from app.services import store  # noqa: E402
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
def test_restore_failure_rolls_back_every_domain(client, seeded_users, seeded_corpus):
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
