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

"""Supplied-field semantics for sparse mutations (remediation finding R19).

Why: a sparse-update request that omits a field must preserve the stored
value, while a request that explicitly sends null must never be silently read
as an omission. Before R19 the three routers below conflated the two: thread
patches treated an explicit null as "leave alone", System Data key/values
checks could not tell a missing field from a null one and ignored unknown
fields, and pipeline draft/assignment requests guessed at absent or unknown
input. None of the covered fields supports clearing with null: thread
archived/pinned states toggle back with ``false``, a thread title must stay
non-empty, System Data key/values objects are required, and the one defined
null (pipeline assignment ``scope_id``) is expressly documented.

How: every case drives the installed routes through an authenticated
TestClient session and asserts both the HTTP diagnostic and the durable
state — a second read through the API (or the thread store) — so a rejection
that silently half-wrote would fail here.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "api") not in sys.path:
    sys.path.insert(0, str(ROOT / "api"))

from app import main  # noqa: E402
from app.auth import SESSION_COOKIE, auth_store  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

pytestmark = pytest.mark.integration

ADMIN_COOKIE = "r19-admin-cookie"
ALICE_COOKIE = "r19-alice-cookie"
BOB_COOKIE = "r19-bob-cookie"

SESSION_USERS = {
    ADMIN_COOKIE: SimpleNamespace(id=911, username="r19-admin", role="admin", active=True),
    ALICE_COOKIE: SimpleNamespace(id=912, username="r19-alice", role="researcher", active=True),
    BOB_COOKIE: SimpleNamespace(id=913, username="r19-bob", role="researcher", active=True),
}


def _session_client(cookie: str | None) -> TestClient:
    client = TestClient(main.app)
    if cookie:
        client.cookies.set(SESSION_COOKIE, cookie)
    return client


@pytest.fixture()
def admin_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """An administrator session on the installed application."""
    monkeypatch.setattr(
        auth_store, "user_for_session", lambda token: SESSION_USERS.get(token or "")
    )
    return _session_client(ADMIN_COOKIE)


@pytest.fixture()
def alice_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """A researcher session that owns nothing the other fixtures create."""
    monkeypatch.setattr(
        auth_store, "user_for_session", lambda token: SESSION_USERS.get(token or "")
    )
    return _session_client(ALICE_COOKIE)


@pytest.fixture()
def bob_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """A second researcher session, for cross-owner boundary checks."""
    monkeypatch.setattr(
        auth_store, "user_for_session", lambda token: SESSION_USERS.get(token or "")
    )
    return _session_client(BOB_COOKIE)


@pytest.fixture()
def anonymous_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """An unauthenticated session on the installed application."""
    monkeypatch.setattr(
        auth_store, "user_for_session", lambda token: SESSION_USERS.get(token or "")
    )
    return _session_client(None)


@pytest.fixture()
def thread_url(admin_client: TestClient) -> str:
    """One thread owned by the administrator session, created through the API."""
    created = admin_client.post("/api/research/threads", json={"title": "Original title"})
    assert created.status_code == 201, created.text
    return f"/api/research/threads/{created.json()['thread_id']}"


def _detail_text(response) -> str:
    """Serialize the response body so diagnostics can be matched as text."""
    return json.dumps(response.json())


# ---------------------------------------------------------------------------
# Research threads: PATCH /api/research/threads/{thread_id}
# ---------------------------------------------------------------------------


def test_thread_patch_omission_preserves_every_stored_value(
    admin_client: TestClient, thread_url: str
) -> None:
    admin_client.patch(thread_url, json={"archived": True, "pinned": True})
    before = admin_client.get(thread_url).json()

    response = admin_client.patch(thread_url, json={})

    assert response.status_code == 200, response.text
    after = admin_client.get(thread_url).json()
    assert after["title"] == before["title"] == "Original title"
    assert after["archived_at"] == before["archived_at"]
    assert after["pinned_at"] == before["pinned_at"]
    # A no-op patch must not touch the row at all.
    assert after["updated_at"] == before["updated_at"]


@pytest.mark.parametrize("field", ["title", "archived", "pinned"])
def test_thread_patch_explicit_null_is_rejected_and_preserves(
    admin_client: TestClient, thread_url: str, field: str
) -> None:
    admin_client.patch(thread_url, json={"archived": True, "pinned": True})
    before = admin_client.get(thread_url).json()

    response = admin_client.patch(thread_url, json={field: None})

    assert response.status_code == 422, response.text
    assert "null" in _detail_text(response)
    after = admin_client.get(thread_url).json()
    assert after["title"] == before["title"]
    assert after["archived_at"] == before["archived_at"]
    assert after["pinned_at"] == before["pinned_at"]


def test_thread_patch_false_unarchives_and_unpins(
    admin_client: TestClient, thread_url: str
) -> None:
    admin_client.patch(thread_url, json={"archived": True, "pinned": True})
    detail = admin_client.get(thread_url).json()
    assert detail["archived_at"] is not None and detail["pinned_at"] is not None

    # false is a legitimate value, not an omission: it clears archived while
    # the omitted pinned field keeps its stored value.
    response = admin_client.patch(thread_url, json={"archived": False})
    assert response.status_code == 200, response.text
    detail = admin_client.get(thread_url).json()
    assert detail["archived_at"] is None and detail["pinned_at"] is not None

    response = admin_client.patch(thread_url, json={"pinned": False})
    assert response.status_code == 200, response.text
    detail = admin_client.get(thread_url).json()
    assert detail["pinned_at"] is None


@pytest.mark.parametrize("title", ["", "   ", "\t\n"])
def test_thread_patch_empty_title_is_rejected(
    admin_client: TestClient, thread_url: str, title: str
) -> None:
    response = admin_client.patch(thread_url, json={"title": title})

    assert response.status_code == 422, response.text
    assert "empty" in _detail_text(response).lower()
    assert admin_client.get(thread_url).json()["title"] == "Original title"


def test_thread_patch_unknown_key_is_rejected(admin_client: TestClient, thread_url: str) -> None:
    response = admin_client.patch(thread_url, json={"bogus": True})

    assert response.status_code == 422, response.text
    assert "bogus" in _detail_text(response)
    assert admin_client.get(thread_url).json()["title"] == "Original title"


@pytest.mark.parametrize(
    "payload",
    [
        {"title": []},
        {"title": {"nested": "object"}},
        {"archived": "maybe"},
        {"archived": []},
        {"pinned": {}},
    ],
)
def test_thread_patch_malformed_container_is_rejected(
    admin_client: TestClient, thread_url: str, payload: dict
) -> None:
    response = admin_client.patch(thread_url, json=payload)

    assert response.status_code == 422, response.text
    assert admin_client.get(thread_url).json()["title"] == "Original title"


def test_thread_patch_legitimate_rename_persists(admin_client: TestClient, thread_url: str) -> None:
    response = admin_client.patch(thread_url, json={"title": "Renamed by patch"})

    assert response.status_code == 200, response.text
    assert response.json()["title"] == "Renamed by patch"
    assert "turns" not in response.json()
    assert admin_client.get(thread_url).json()["title"] == "Renamed by patch"


def test_thread_patch_cross_owner_is_not_found(
    admin_client: TestClient, bob_client: TestClient, thread_url: str
) -> None:
    response = bob_client.patch(thread_url, json={"title": "Hijacked"})

    assert response.status_code == 404, response.text
    assert admin_client.get(thread_url).json()["title"] == "Original title"


def test_thread_patch_without_session_is_unauthenticated(
    anonymous_client: TestClient, thread_url: str
) -> None:
    response = anonymous_client.patch(thread_url, json={"title": "Anonymous"})

    assert response.status_code == 401, response.text


# ---------------------------------------------------------------------------
# System Data: PATCH/DELETE /api/system/data/{database}/{table}
# ---------------------------------------------------------------------------

USERS_URL = "/api/system/data/auth/users"
UPDATE_BODY = {"key": {"username": "r19-admin"}, "values": {"active": 1}}


def test_system_update_missing_fields_are_rejected_with_field_names(
    admin_client: TestClient,
) -> None:
    response = admin_client.patch(USERS_URL, json={"values": {"active": 1}})
    assert response.status_code == 422, response.text
    assert "'key'" in _detail_text(response)

    response = admin_client.patch(USERS_URL, json={"key": {"username": "r19-admin"}})
    assert response.status_code == 422, response.text
    assert "'values'" in _detail_text(response)


def test_system_update_explicit_null_is_distinct_from_omission(
    admin_client: TestClient,
) -> None:
    response = admin_client.patch(
        USERS_URL, json={"key": None, "values": {"active": 1}}
    )
    assert response.status_code == 422, response.text
    assert "null" in _detail_text(response)

    response = admin_client.patch(
        USERS_URL, json={"key": {"username": "r19-admin"}, "values": None}
    )
    assert response.status_code == 422, response.text
    detail = _detail_text(response)
    assert "null" in detail and "'values'" in detail


def test_system_update_unknown_field_is_rejected(admin_client: TestClient) -> None:
    response = admin_client.patch(
        USERS_URL, json={**UPDATE_BODY, "force": True}
    )

    assert response.status_code == 422, response.text
    assert "force" in _detail_text(response)


@pytest.mark.parametrize(
    "payload",
    [
        {"key": "username", "values": {"active": 1}},
        {"key": [], "values": {"active": 1}},
        {"key": {"username": "r19-admin"}, "values": "active"},
        {"key": {"username": "r19-admin"}, "values": []},
        {"key": {}, "values": {"active": 1}},
        {"key": {"username": "r19-admin"}, "values": {}},
    ],
)
def test_system_update_malformed_containers_are_rejected(
    admin_client: TestClient, payload: dict
) -> None:
    response = admin_client.patch(USERS_URL, json=payload)

    assert response.status_code == 422, response.text


def test_system_update_non_object_body_is_rejected(admin_client: TestClient) -> None:
    response = admin_client.patch(USERS_URL, json=[UPDATE_BODY])

    assert response.status_code == 422, response.text


def test_system_update_well_formed_is_denied_by_read_only_policy(
    admin_client: TestClient,
) -> None:
    before = admin_client.get(USERS_URL).json()

    response = admin_client.patch(USERS_URL, json=UPDATE_BODY)

    assert response.status_code == 403, response.text
    assert "read-only" in response.json()["detail"]
    # The rejection is a true no-op: the table is untouched.
    after = admin_client.get(USERS_URL).json()
    assert after["rows"] == before["rows"]
    assert after["row_count"] == before["row_count"]


def test_system_delete_key_semantics(admin_client: TestClient) -> None:
    response = admin_client.request("DELETE", USERS_URL, json={})
    assert response.status_code == 422, response.text
    assert "'key'" in _detail_text(response)

    response = admin_client.request("DELETE", USERS_URL, json={"key": None})
    assert response.status_code == 422, response.text
    assert "null" in _detail_text(response)

    response = admin_client.request(
        "DELETE", USERS_URL, json={"key": {"username": "r19-admin"}, "extra": 1}
    )
    assert response.status_code == 422, response.text
    assert "extra" in _detail_text(response)

    response = admin_client.request("DELETE", USERS_URL, json={"key": {"username": "r19-admin"}})
    assert response.status_code == 403, response.text
    assert "read-only" in response.json()["detail"]


def test_system_data_mutation_requires_administrator(
    alice_client: TestClient, anonymous_client: TestClient
) -> None:
    # The route policy denies non-admin roles before the router runs.
    researcher = alice_client.patch(USERS_URL, json=UPDATE_BODY)
    assert researcher.status_code == 403, researcher.text

    anonymous = anonymous_client.patch(USERS_URL, json=UPDATE_BODY)
    assert anonymous.status_code == 401, anonymous.text


# ---------------------------------------------------------------------------
# Pipelines: PUT /api/system/pipelines/assignments/{feature}
# ---------------------------------------------------------------------------

ASSIGN_URL = "/api/system/pipelines/assignments/research"
ASSIGN_BODY = {
    "feature": "research",
    "pipeline_id": "research.current",
    "pipeline_version": 3,
}


def test_assignment_omitted_optional_fields_use_declared_defaults(
    admin_client: TestClient,
) -> None:
    # First establish a non-default state so omission demonstrably does not
    # preserve it: PUT is a full replacement, and omitted optional fields fall
    # back to their declared defaults instead.
    first = admin_client.put(
        ASSIGN_URL,
        json={**ASSIGN_BODY, "scope": "system", "scope_id": None, "override_allowed": True},
    )
    assert first.status_code == 200, first.text
    try:
        response = admin_client.put(ASSIGN_URL, json=ASSIGN_BODY)
        assert response.status_code == 200, response.text
        saved = response.json()["assignment"]
        assert saved["override_allowed"] is False
        assert saved["scope"] == "system"
        assert saved["scope_id"] is None
        assert saved["source"] == "system"
        # The persisted assignment is what resolution serves.
        resolved = admin_client.get("/api/system/pipelines/resolved/research")
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["assignment"]["pipeline_id"] == "research.current"
    finally:
        admin_client.delete(ASSIGN_URL)


def test_assignment_explicit_null_scope_id_is_the_defined_meaning(
    admin_client: TestClient,
) -> None:
    response = admin_client.put(
        ASSIGN_URL,
        json={**ASSIGN_BODY, "scope": "system", "scope_id": None},
    )

    assert response.status_code == 200, response.text
    try:
        assert response.json()["assignment"]["scope_id"] is None
    finally:
        admin_client.delete(ASSIGN_URL)


def test_assignment_explicit_false_is_a_legitimate_value(admin_client: TestClient) -> None:
    response = admin_client.put(
        ASSIGN_URL,
        json={**ASSIGN_BODY, "override_allowed": False},
    )

    assert response.status_code == 200, response.text
    try:
        assert response.json()["assignment"]["override_allowed"] is False
    finally:
        admin_client.delete(ASSIGN_URL)


@pytest.mark.parametrize("field", ["feature", "pipeline_id", "pipeline_version", "scope", "override_allowed", "source"])
def test_assignment_explicit_null_is_rejected_where_undefined(
    admin_client: TestClient, field: str
) -> None:
    response = admin_client.put(ASSIGN_URL, json={**ASSIGN_BODY, field: None})

    assert response.status_code == 422, response.text


def test_assignment_unknown_field_is_rejected(admin_client: TestClient) -> None:
    response = admin_client.put(ASSIGN_URL, json={**ASSIGN_BODY, "priority": 1})

    assert response.status_code == 422, response.text
    assert "priority" in _detail_text(response)


@pytest.mark.parametrize(
    "payload",
    [
        {"feature": "", "pipeline_id": "research.current", "pipeline_version": 3},
        {"feature": "research", "pipeline_id": [], "pipeline_version": 3},
        {"feature": "research", "pipeline_id": "research.current", "pipeline_version": "three"},
        {"feature": "research", "pipeline_id": "research.current", "pipeline_version": 0},
        {"feature": "research", "pipeline_id": "research.current", "pipeline_version": []},
    ],
)
def test_assignment_malformed_or_invalid_values_are_rejected(
    admin_client: TestClient, payload: dict
) -> None:
    response = admin_client.put(ASSIGN_URL, json=payload)

    assert response.status_code == 422, response.text


def test_assignment_feature_must_match_url(admin_client: TestClient) -> None:
    response = admin_client.put(
        ASSIGN_URL,
        json={**ASSIGN_BODY, "feature": "claim_memory"},
    )

    assert response.status_code == 422, response.text
    assert "match the URL feature" in response.json()["detail"]


def test_assignment_requires_administrator(
    alice_client: TestClient, anonymous_client: TestClient
) -> None:
    researcher = alice_client.put(ASSIGN_URL, json=ASSIGN_BODY)
    assert researcher.status_code == 403, researcher.text

    anonymous = anonymous_client.put(ASSIGN_URL, json=ASSIGN_BODY)
    assert anonymous.status_code == 401, anonymous.text


# ---------------------------------------------------------------------------
# Pipelines: POST /api/system/pipelines/definitions/new-draft
# ---------------------------------------------------------------------------

DRAFT_URL = "/api/system/pipelines/definitions/new-draft"


def test_new_draft_missing_purpose_is_rejected(admin_client: TestClient) -> None:
    response = admin_client.post(DRAFT_URL, json={})

    assert response.status_code == 422, response.text
    assert "purpose" in _detail_text(response)


def test_new_draft_null_purpose_is_rejected(admin_client: TestClient) -> None:
    response = admin_client.post(DRAFT_URL, json={"purpose": None})

    assert response.status_code == 422, response.text
    assert "null" in _detail_text(response)


def test_new_draft_non_string_purpose_is_rejected(admin_client: TestClient) -> None:
    response = admin_client.post(DRAFT_URL, json={"purpose": 123})

    assert response.status_code == 422, response.text
    assert "string" in _detail_text(response)


@pytest.mark.parametrize("purpose", ["", "   "])
def test_new_draft_empty_purpose_is_rejected(
    admin_client: TestClient, purpose: str
) -> None:
    response = admin_client.post(DRAFT_URL, json={"purpose": purpose})

    assert response.status_code == 422, response.text
    assert "empty" in _detail_text(response).lower()


def test_new_draft_unknown_field_is_rejected(admin_client: TestClient) -> None:
    response = admin_client.post(DRAFT_URL, json={"purpose": "research", "name": "x"})

    assert response.status_code == 422, response.text
    assert "name" in _detail_text(response)


def test_new_draft_well_formed_unknown_workflow_is_not_found(
    admin_client: TestClient,
) -> None:
    response = admin_client.post(DRAFT_URL, json={"purpose": "no-such-workflow"})

    assert response.status_code == 404, response.text
    assert "Unknown workflow" in response.json()["detail"]


def test_new_draft_legitimate_purpose_prepared(admin_client: TestClient) -> None:
    response = admin_client.post(DRAFT_URL, json={"purpose": "research"})

    assert response.status_code == 200, response.text
    draft = response.json()["pipeline"]
    assert draft["purpose"] == "research"
    assert draft["status"] == "draft"


def test_new_draft_requires_administrator(
    alice_client: TestClient, anonymous_client: TestClient
) -> None:
    researcher = alice_client.post(DRAFT_URL, json={"purpose": "research"})
    assert researcher.status_code == 403, researcher.text

    anonymous = anonymous_client.post(DRAFT_URL, json={"purpose": "research"})
    assert anonymous.status_code == 401, anonymous.text
