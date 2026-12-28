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

"""Pinned browser-embedding artifact downloads are size-capped and exact."""
from __future__ import annotations

from pathlib import Path

import pytest
from app import site_embeddings as se


class _FakeStream:
    """Stands in for ``httpx.stream``: serves fixed chunks, records nothing."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    def raise_for_status(self) -> None:
        pass

    def iter_bytes(self):
        return iter(self._chunks)

    def __enter__(self) -> _FakeStream:
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False


def _install_stream(monkeypatch, chunks_by_suffix: dict[str, list[bytes]]) -> list[str]:
    """Patch ``httpx.stream``; returns the list of artifact paths that were fetched."""
    import httpx

    fetched: list[str] = []

    def fake_stream(method: str, url: str, **kwargs):
        rest = url.rsplit("/resolve/", 1)[-1]  # "<revision>/<artifact>"
        artifact = rest.split("/", 1)[1]
        fetched.append(artifact)
        for suffix, chunks in chunks_by_suffix.items():
            if artifact == suffix or artifact.endswith("/" + suffix):
                return _FakeStream(chunks)
        raise AssertionError(f"unexpected artifact {artifact}")

    monkeypatch.setattr(httpx, "stream", fake_stream)
    return fetched


def test_download_caps_stream_at_declared_size(monkeypatch, tmp_path: Path):
    _install_stream(monkeypatch, {"config.json": [b"a" * 400, b"b" * 400]})
    target = tmp_path / "config.json"
    with pytest.raises(se.BrowserEmbeddingUnavailableError, match="exceeded"):
        se._download_model_file("config.json", target, 658)
    assert not target.exists()
    assert list(tmp_path.glob("*.part")) == []


def test_download_requires_exact_delivered_size(monkeypatch, tmp_path: Path):
    _install_stream(monkeypatch, {"config.json": [b"a" * 100]})
    target = tmp_path / "config.json"
    with pytest.raises(se.BrowserEmbeddingUnavailableError, match="delivered"):
        se._download_model_file("config.json", target, 658)
    assert not target.exists()
    assert list(tmp_path.glob("*.part")) == []


def test_download_writes_exact_size_artifact(monkeypatch, tmp_path: Path):
    _install_stream(monkeypatch, {"config.json": [b"a" * 300, b"b" * 358]})
    target = tmp_path / "config.json"
    se._download_model_file("config.json", target, 658)
    assert target.read_bytes() == b"a" * 300 + b"b" * 358
    assert list(tmp_path.glob("*.part")) == []


def test_snapshot_redisizes_and_rehashes_stale_cache(monkeypatch, tmp_path: Path):
    import hashlib

    cache = tmp_path / "cache"
    cache.mkdir()
    content = b"abcd"
    digest = hashlib.sha256(content).hexdigest()
    monkeypatch.setattr(se, "_model_cache_dir", lambda: cache)
    monkeypatch.setattr(se, "_ALLOWED_FILES", (("config.json", 4),))
    monkeypatch.setattr(se, "_EXPECTED_SHA256", {"config.json": digest})
    fetched = _install_stream(monkeypatch, {"config.json": [content]})

    # Wrong size: re-downloaded even though no hash is checked against it first.
    (cache / "config.json").write_bytes(b"{}")
    se._prepare_model_snapshot()
    assert fetched == ["config.json"]
    assert (cache / "config.json").read_bytes() == content

    # Right size but wrong content: the SHA-256 pin forces a re-download.
    fetched.clear()
    (cache / "config.json").write_bytes(b"wxyz")
    se._prepare_model_snapshot()
    assert fetched == ["config.json"]

    # Right size and right pin: left alone.
    fetched.clear()
    se._prepare_model_snapshot()
    assert fetched == []


def test_declared_model_size_matches_enforcement_table():
    sizes = dict(se._ALLOWED_FILES)
    model_file = str(se.BROWSER_EMBEDDING_PROFILE["model_file"])
    assert se.BROWSER_EMBEDDING_PROFILE["model_bytes"] == sizes[model_file]
    assert se.browser_embedding_profile()["download_bytes"] == sizes[model_file]
