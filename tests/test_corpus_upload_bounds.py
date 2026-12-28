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

"""Every source-ingestion upload route enforces the configured size ceiling.

Why: /api/pdf/extract buffered an unbounded upload into memory (the only
ingestion route without the settings.pdf_max_upload_mb ceiling), and the
413 that /api/pdf/assets raises over the ceiling was swallowed by its
broad ``except Exception`` handler and re-raised as a 500.
How: drives the real ASGI app with an oversized multipart upload and a
temporarily lowered ceiling; both routes must answer 413, never 400/500.
"""
from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.modules.setdefault("chromadb", types.SimpleNamespace())
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

import httpx  # noqa: E402
from app import main  # noqa: E402
from app.auth import auth_store  # noqa: E402
from app.routers import corpus as corpus_routes  # noqa: E402

ADMIN = SimpleNamespace(id=1, username="root", role="admin", active=True)


@pytest.fixture
def sessions(monkeypatch):
    monkeypatch.setattr(auth_store, "user_for_session", lambda cookie: ADMIN if cookie == "admin" else None)


@pytest.fixture
def one_mb_ceiling(monkeypatch):
    # Settings is a frozen dataclass; swap the router module's reference so the
    # handlers under test read a 1 MiB ceiling without touching global state.
    monkeypatch.setattr(corpus_routes, "settings", SimpleNamespace(pdf_max_upload_mb=1))


def _post(path: str, *, filename: str, payload: bytes, content_type: str):
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
            cookies={"derridai_session": "admin"},
        ) as client:
            return await client.post(
                path,
                files={"file": (filename, payload, content_type)},
            )

    return asyncio.run(run())


def test_pdf_extract_rejects_uploads_over_the_configured_ceiling(sessions, one_mb_ceiling):
    # A quick text extraction must not buffer an unbounded upload: the same
    # ceiling as every other source-ingestion route applies.
    payload = b"not a pdf" * (300 * 1024)  # ~2.7 MiB, over the 1 MiB ceiling
    response = _post("/api/pdf/extract", filename="big.bin", payload=payload, content_type="application/octet-stream")
    assert response.status_code == 413


def test_pdf_asset_upload_reports_413_instead_of_a_masked_500(sessions, one_mb_ceiling):
    payload = b"%PDF-1.4\n" + b"x" * (2 * 1024 * 1024)  # over the 1 MiB ceiling
    response = _post("/api/pdf/assets", filename="big.pdf", payload=payload, content_type="application/pdf")
    assert response.status_code == 413