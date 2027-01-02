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

"""An unreadable enrichment ledger is a coded 503 on both diagnostic routes.

Why (adversarial review finding F-04): LedgerReadError had zero catch sites,
so an unreadable ledger surfaced as an unstructured FastAPI 500 on the two
administrator diagnostic routes. The failure stayed visible — R31's
"never looks routine" property held — but it sat outside the project's coded
error vocabulary, and the operator got no actionable answer. Both routes now
translate a LedgerReadError into a stable, client-safe 503 detail while the
ledger path and OS error stay in the server log.

How: the installed routes are driven through an authenticated TestClient
session (the same harness as test_r19_supplied_field_semantics). The failure
is triggered by pointing the live ledger at a directory — a read_text that
fails with an OSError is exactly what raises LedgerReadError — so no mocking
of ledger logic is needed. A readable-but-empty file pins the other half of
the contract: failure and emptiness remain different outcomes at the HTTP
layer.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from app import main  # noqa: E402
from app.auth import SESSION_COOKIE, auth_store  # noqa: E402
from app.corpus.corpus_builder import pdf_corpus_builds  # noqa: E402
from app.routers.corpus_diagnostics import _LEDGER_UNREADABLE_DETAIL  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

pytestmark = pytest.mark.integration

ADMIN_COOKIE = "f04-ledger-admin-cookie"

SESSION_USERS = {
    ADMIN_COOKIE: SimpleNamespace(id=931, username="f04-ledger-admin", role="admin", active=True),
}

METRICS_URL = "/api/pdf/corpus-enrichment-metrics"
LEDGER_CSV_URL = "/api/pdf/corpus-enrichment-ledger.csv"


@pytest.fixture()
def admin_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """An administrator session on the installed application."""
    monkeypatch.setattr(
        auth_store, "user_for_session", lambda token: SESSION_USERS.get(token or "")
    )
    client = TestClient(main.app)
    client.cookies.set(SESSION_COOKIE, ADMIN_COOKIE)
    return client


def _unreadable_ledger(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Point the live ledger at a directory, so its read fails with an OSError.

    EnrichmentLedger.events() raises LedgerReadError for exactly this class
    of read failure; the ledger logic itself is not mocked.
    """
    broken = tmp_path / "ledger-is-a-directory"
    broken.mkdir()
    monkeypatch.setattr(pdf_corpus_builds._ledger, "path", broken)


def test_metrics_route_reports_an_unreadable_ledger_as_a_coded_503(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _unreadable_ledger(monkeypatch, tmp_path)

    response = admin_client.get(METRICS_URL)

    assert response.status_code == 503
    assert response.json()["detail"] == _LEDGER_UNREADABLE_DETAIL


def test_ledger_csv_route_reports_an_unreadable_ledger_as_a_coded_503(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _unreadable_ledger(monkeypatch, tmp_path)

    response = admin_client.get(LEDGER_CSV_URL)

    assert response.status_code == 503
    assert response.json()["detail"] == _LEDGER_UNREADABLE_DETAIL


def test_a_readable_but_empty_ledger_still_answers_both_routes(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Failure and emptiness stay different outcomes at the HTTP layer.

    A readable empty ledger is not a failure: both routes answer 200. This
    keeps the 503 translation from swallowing the ordinary path.
    """
    empty = tmp_path / "enrichment_ledger.jsonl"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setattr(pdf_corpus_builds._ledger, "path", empty)

    metrics = admin_client.get(METRICS_URL)
    assert metrics.status_code == 200
    csv_export = admin_client.get(LEDGER_CSV_URL)
    assert csv_export.status_code == 200