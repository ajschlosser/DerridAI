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

"""SSRF defenses for researcher-supplied source URL fetching.

Why: `fetch_source_url` followed redirects with no host or address validation
(scheme + byte cap only), so a researcher-supplied URL could reach internal
services — the cloud metadata address (169.254.169.254), the server's own
loopback API, or RFC1918 LAN targets. The provider paths (Gutenberg,
Wikisource) were always safe; this is the generic URL path.
How: the address policy is unit-tested directly, and `fetch_source_url` is
driven through a fake `httpx.stream` that never touches the network. IP-literal
URLs keep resolution off the wire; hostname tests stub `getaddrinfo`.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

try:
    import chromadb  # type: ignore  # noqa: F401
except ModuleNotFoundError:
    sys.modules["chromadb"] = types.SimpleNamespace()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

import httpx  # noqa: E402
from app import work_metadata_sources as wms  # noqa: E402
from app.source import source_gutenberg as sg  # noqa: E402
from app.source import source_safety as ss  # noqa: E402

PUBLIC_IP = "93.184.216.34"


# ---------------------------------------------------------------------------
# Address policy
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "127.8.8.8",
        "10.1.2.3",
        "172.16.5.5",
        "192.168.1.1",
        "169.254.169.254",
        "0.0.0.0",
        "224.0.0.1",
        "::1",
        "fc00::1",
        "fd12:3456::1",
        "fe80::1",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
    ],
)
def test_internal_addresses_are_blocked(address: str):
    assert ss.is_blocked_network_address(address) is True


@pytest.mark.unit
@pytest.mark.parametrize(
    "address",
    [
        "8.8.8.8",
        PUBLIC_IP,
        "172.32.0.1",  # outside the RFC1918 /12
        "2606:4700::1111",
    ],
)
def test_public_addresses_are_allowed(address: str):
    assert ss.is_blocked_network_address(address) is False


@pytest.mark.unit
@pytest.mark.parametrize(
    "url",
    ["ftp://example.com/x", "file:///etc/passwd", "http://", "gopher://127.0.0.1/x"],
)
def test_validate_rejects_non_http_schemes_or_missing_hosts(url: str):
    with pytest.raises(ValueError, match="http\\(s\\)"):
        ss.validate_source_url_target(url)


@pytest.mark.unit
def test_validate_checks_ip_literals_without_dns(monkeypatch):
    def explode(*args, **kwargs):
        raise AssertionError("DNS must not be consulted for IP literals")

    monkeypatch.setattr(ss.socket, "getaddrinfo", explode)
    with pytest.raises(ValueError, match="public addresses"):
        ss.validate_source_url_target("http://127.0.0.1:8080/admin")
    assert ss.validate_source_url_target(f"http://{PUBLIC_IP}/book.txt") == f"http://{PUBLIC_IP}/book.txt"


@pytest.mark.unit
def test_validate_blocks_every_private_dns_answer(monkeypatch):
    def resolver(host, *args, **kwargs):
        answers = {
            "internal.example.com": [("10.0.0.5",)],
            "mixed.example.com": [("93.184.216.34",), ("192.168.0.9",)],
        }
        return [
            (2, 1, 6, "", (answer[0], 0))
            for answer in answers.get(str(host), [])
        ]

    monkeypatch.setattr(ss.socket, "getaddrinfo", resolver)
    # Any single private answer blocks the host, even alongside a public one.
    with pytest.raises(ValueError, match="public addresses"):
        ss.validate_source_url_target("http://internal.example.com/x")
    with pytest.raises(ValueError, match="public addresses"):
        ss.validate_source_url_target("http://mixed.example.com/x")


@pytest.mark.unit
def test_validate_reports_unresolvable_hosts(monkeypatch):
    import socket

    def resolver(host, *args, **kwargs):
        raise socket.gaierror("nodata")

    monkeypatch.setattr(ss.socket, "getaddrinfo", resolver)
    with pytest.raises(ValueError, match="could not be resolved"):
        ss.validate_source_url_target("http://nx.example.invalid/x")


# ---------------------------------------------------------------------------
# fetch_source_url: redirects, byte cap, provider passthrough (no network)
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, *, status: int = 200, headers: dict | None = None, body: bytes = b"", url: str):
        self.status_code = status
        self.headers = headers or {}
        self._body = body
        self.url = httpx.URL(url)

    @property
    def is_redirect(self) -> bool:
        return self.status_code in {301, 302, 303, 307, 308}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("GET", str(self.url))
            raise httpx.HTTPStatusError("error", request=request, response=self)

    def iter_bytes(self):
        yield self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture()
def fake_stream(monkeypatch):
    """Queue-based fake for httpx.stream; records every requested URL."""
    queue: list[_FakeResponse] = []
    seen: list[str] = []

    def stream(method, url, **kwargs):
        seen.append(str(url))
        assert kwargs.get("follow_redirects") is False, "redirects must be validated per hop"
        return queue.pop(0) if queue else _FakeResponse(status=200, body=b"", url=str(url))

    monkeypatch.setattr(sg.httpx, "stream", stream)
    return queue, seen


def test_fetch_follows_public_redirects_and_returns_body(fake_stream):
    queue, seen = fake_stream
    queue.append(_FakeResponse(status=302, headers={"location": f"http://{PUBLIC_IP}/final.txt"}, url=f"http://{PUBLIC_IP}/start"))
    queue.append(_FakeResponse(status=200, headers={"content-type": "text/plain"}, body=b"body bytes", url=f"http://{PUBLIC_IP}/final.txt"))
    data, name, content_type = sg.fetch_source_url(f"http://{PUBLIC_IP}/start", max_bytes=1024)
    assert data == b"body bytes"
    assert content_type == "text/plain"
    assert seen == [f"http://{PUBLIC_IP}/start", f"http://{PUBLIC_IP}/final.txt"]


def test_fetch_blocks_redirect_to_metadata_address(fake_stream):
    queue, seen = fake_stream
    queue.append(_FakeResponse(status=302, headers={"location": "http://169.254.169.254/latest/meta-data/"}, url=f"http://{PUBLIC_IP}/start"))
    with pytest.raises(ValueError, match="public addresses"):
        sg.fetch_source_url(f"http://{PUBLIC_IP}/start", max_bytes=1024)
    assert len(seen) == 1  # the metadata hop was never requested


def test_fetch_blocks_redirect_to_loopback_and_scheme_downgrade(fake_stream):
    queue, _ = fake_stream
    queue.append(_FakeResponse(status=302, headers={"location": "http://127.0.0.1:8000/api/admin/nuke"}, url=f"http://{PUBLIC_IP}/start"))
    with pytest.raises(ValueError, match="public addresses"):
        sg.fetch_source_url(f"http://{PUBLIC_IP}/start", max_bytes=1024)

    queue.append(_FakeResponse(status=302, headers={"location": "ftp://example.com/x"}, url=f"http://{PUBLIC_IP}/start"))
    with pytest.raises(ValueError, match="http\\(s\\)"):
        sg.fetch_source_url(f"http://{PUBLIC_IP}/start", max_bytes=1024)


def test_fetch_bounds_redirect_chains(fake_stream):
    queue, seen = fake_stream
    looping = _FakeResponse(status=302, headers={"location": f"http://{PUBLIC_IP}/loop"}, url=f"http://{PUBLIC_IP}/loop")
    queue.extend(looping for _ in range(ss.SOURCE_URL_MAX_REDIRECTS + 1))
    with pytest.raises(ValueError, match="too many"):
        sg.fetch_source_url(f"http://{PUBLIC_IP}/loop", max_bytes=1024)
    assert len(seen) == ss.SOURCE_URL_MAX_REDIRECTS + 1


def test_fetch_enforces_the_byte_cap(fake_stream):
    queue, _ = fake_stream
    queue.append(_FakeResponse(status=200, headers={"content-type": "text/plain"}, body=b"x" * 64, url=f"http://{PUBLIC_IP}/big"))
    with pytest.raises(ValueError, match="exceeds the upload size limit"):
        sg.fetch_source_url(f"http://{PUBLIC_IP}/big", max_bytes=32)


def test_fetch_validates_the_original_hostname_before_connecting(fake_stream, monkeypatch):
    queue, seen = fake_stream
    monkeypatch.setattr(
        ss.socket,
        "getaddrinfo",
        lambda host, *args, **kwargs: [(2, 1, 6, "", ("10.0.0.7", 0))],
    )
    with pytest.raises(ValueError, match="public addresses"):
        sg.fetch_source_url("http://internal.example.com/book", max_bytes=1024)
    assert seen == []


def test_fetch_routes_wikisource_urls_to_the_provider_without_generic_io(fake_stream, monkeypatch):
    queue, seen = fake_stream
    calls: list[tuple] = []
    monkeypatch.setattr(
        sg, "fetch_wikisource_page",
        lambda parsed, title, *, max_bytes: calls.append((str(parsed), title, max_bytes)) or ("provider body", "page.txt", "text/html"),
    )
    result = sg.fetch_source_url(
        "https://en.wikisource.org/wiki/Le_Signe_des_Autres", max_bytes=2048
    )
    assert result == ("provider body", "page.txt", "text/html")
    assert seen == []
    assert calls[0][1] == "Le Signe des Autres"


# ---------------------------------------------------------------------------
# web_page_candidate: the jobs-API metadata lookup fetches a freely
# requester-chosen URL, so the same address policy must apply to it
# ---------------------------------------------------------------------------


class _FakePage:
    def __init__(self, *, status: int = 200, headers: dict | None = None, body: bytes = b"", url: str):
        self.status_code = status
        self.headers = headers or {}
        self._body = body
        self.url = httpx.URL(url)
        self.text = body.decode("utf-8", errors="replace")

    @property
    def is_redirect(self) -> bool:
        return self.status_code in {301, 302, 303, 307, 308}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("GET", str(self.url))
            raise httpx.HTTPStatusError("error", request=request, response=self)


@pytest.fixture()
def fake_get(monkeypatch):
    """Queue-based fake for httpx.get; records every requested URL."""
    queue: list[_FakePage] = []
    seen: list[str] = []

    def get(url, **kwargs):
        seen.append(str(url))
        assert kwargs.get("follow_redirects") is False, "redirects must be validated per hop"
        return queue.pop(0) if queue else _FakePage(status=200, body=b"<html></html>", url=str(url))

    monkeypatch.setattr(wms.httpx, "get", get)
    return queue, seen


def test_web_page_candidate_reads_public_page_metadata(fake_get):
    queue, seen = fake_get
    html = (
        b'<html><head><meta property="og:title" content="Le Signe">'
        b"<title>Fallback</title></head></html>"
    )
    queue.append(_FakePage(status=200, body=html, url=f"http://{PUBLIC_IP}/page"))
    candidate = wms.web_page_candidate({"url": f"http://{PUBLIC_IP}/page"})
    assert candidate is not None
    assert candidate["document_title"] == "Le Signe"
    assert candidate["url"] == f"http://{PUBLIC_IP}/page"
    assert seen == [f"http://{PUBLIC_IP}/page"]


def test_web_page_candidate_ignores_non_http_urls(fake_get):
    _, seen = fake_get
    assert wms.web_page_candidate({"url": "ftp://example.com/x"}) is None
    assert wms.web_page_candidate({"url": ""}) is None
    assert seen == []


def test_web_page_candidate_blocks_redirect_to_metadata_address(fake_get):
    queue, seen = fake_get
    queue.append(_FakePage(status=302, headers={"location": "http://169.254.169.254/latest/meta-data/"}, url=f"http://{PUBLIC_IP}/start"))
    with pytest.raises(ValueError, match="public addresses"):
        wms.web_page_candidate({"url": f"http://{PUBLIC_IP}/start"})
    assert len(seen) == 1  # the metadata hop was never requested


def test_web_page_candidate_bounds_redirect_chains(fake_get):
    queue, seen = fake_get
    looping = _FakePage(status=302, headers={"location": f"http://{PUBLIC_IP}/loop"}, url=f"http://{PUBLIC_IP}/loop")
    queue.extend(looping for _ in range(ss.SOURCE_URL_MAX_REDIRECTS + 1))
    with pytest.raises(ValueError, match="too many"):
        wms.web_page_candidate({"url": f"http://{PUBLIC_IP}/loop"})
    assert len(seen) == ss.SOURCE_URL_MAX_REDIRECTS + 1


def test_web_page_candidate_validates_dns_before_connecting(fake_get, monkeypatch):
    _, seen = fake_get
    monkeypatch.setattr(
        ss.socket,
        "getaddrinfo",
        lambda host, *args, **kwargs: [(2, 1, 6, "", ("10.0.0.7", 0))],
    )
    with pytest.raises(ValueError, match="public addresses"):
        wms.web_page_candidate({"url": "http://internal.example.com/page"})
    assert seen == []
