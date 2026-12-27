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

"""Regression coverage for the neutral reasoning-effort default on the
OpenAI-compatible generation path used by engines such as Basalt.

Basalt model packs may default to "high" thinking, which is slow and verbose for
DerridAI's structured scholarly output. Generation therefore sends
``reasoning_effort`` from the neutral ``LLM_REASONING_EFFORT`` setting (default
``none``), a profile's ``extra_options`` can still override it, an empty setting
omits the field, and the Ollama-native path must never receive it.
"""
from __future__ import annotations

import dataclasses
import json

from app import config, llm, llm_transport
from app.models import OllamaTouchupOptions


class _FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload)

    def json(self) -> dict:
        return self._payload

    def raise_for_status(self) -> None:
        return None


def _install_fake_client(monkeypatch, payload: dict) -> list[dict]:
    """Capture every POST body ``chat_complete`` sends, without a network."""
    captured: list[dict] = []

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *exc) -> bool:
            return False

        def post(self, url, headers=None, json=None):  # noqa: A002 - httpx shape
            captured.append(json if isinstance(json, dict) else {})
            return _FakeResponse(payload)

    monkeypatch.setattr(llm_transport.httpx, "Client", _FakeClient)
    return captured


def _openai_payload() -> dict:
    return {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}


def _settings_with_reasoning(monkeypatch, value: str):
    monkeypatch.setattr(
        llm_transport,
        "settings",
        dataclasses.replace(config.settings, llm_reasoning_effort=value),
    )


def test_openai_generation_sends_reasoning_effort_from_config(monkeypatch) -> None:
    _settings_with_reasoning(monkeypatch, "none")
    captured = _install_fake_client(monkeypatch, _openai_payload())

    result = llm_transport.chat_complete(
        provider="openai",
        model="Qwen4-35B-A3B",
        base_url="http://host.docker.internal:8080/v1",
        api_key=None,
        prompt="Reply with the JSON object.",
        json_mode=True,
        max_tokens=64,
    )

    assert result == "{}"
    assert len(captured) == 1
    assert captured[0]["reasoning_effort"] == "none"
    assert captured[0]["response_format"] == {"type": "json_object"}


def test_openai_generation_extra_options_override_reasoning_effort(monkeypatch) -> None:
    _settings_with_reasoning(monkeypatch, "none")
    captured = _install_fake_client(monkeypatch, _openai_payload())

    llm_transport.chat_complete(
        provider="openai",
        model="Qwen4-35B-A3B",
        base_url="http://host.docker.internal:8080/v1",
        api_key=None,
        prompt="Reply with the JSON object.",
        json_mode=True,
        max_tokens=64,
        options=OllamaTouchupOptions(extra_options={"reasoning_effort": "high"}),
    )

    assert captured[0]["reasoning_effort"] == "high"


def test_openai_generation_omits_reasoning_effort_when_disabled(monkeypatch) -> None:
    _settings_with_reasoning(monkeypatch, "")
    captured = _install_fake_client(monkeypatch, _openai_payload())

    llm_transport.chat_complete(
        provider="openai",
        model="Qwen4-35B-A3B",
        base_url="http://host.docker.internal:8080/v1",
        api_key=None,
        prompt="Reply with the JSON object.",
        json_mode=True,
        max_tokens=64,
    )

    assert "reasoning_effort" not in captured[0]


def test_ollama_generation_never_sends_reasoning_effort(monkeypatch) -> None:
    # The Ollama-native path uses its own `think` knob; the OpenAI-compatible
    # reasoning-effort default must not leak into it.
    captured = _install_fake_client(
        monkeypatch, {"message": {"content": "{}"}, "done_reason": "stop"}
    )

    llm_transport.chat_complete(
        provider="ollama",
        model="gemma4:e2b",
        base_url="http://host.docker.internal:11434",
        api_key=None,
        prompt="Reply with the JSON object.",
        json_mode=True,
        max_tokens=64,
    )

    assert "reasoning_effort" not in captured[0]
    assert captured[0].get("format") == "json"


def _openai_warmup_body(monkeypatch, reasoning: str) -> dict:
    monkeypatch.setattr(
        llm,
        "settings",
        dataclasses.replace(config.settings, llm_reasoning_effort=reasoning),
    )
    captured: list[dict] = []

    class _FakeWarmupResponse:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

    class _FakeWarmupClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self) -> _FakeWarmupClient:
            return self

        def __exit__(self, *exc) -> bool:
            return False

        def post(self, url, headers=None, json=None):  # noqa: A002 - httpx shape
            captured.append(json if isinstance(json, dict) else {})
            return _FakeWarmupResponse()

    monkeypatch.setattr(llm.httpx, "Client", _FakeWarmupClient)
    result = llm.warmup_model(
        provider="openai",
        model="Qwen4-35B-A3B",
        base_url="http://host.docker.internal:8080/v1",
        api_key=None,
    )
    assert result["ok"] is True
    assert captured, "warmup should have issued one chat-completions request"
    return captured[0]


def test_openai_warmup_sends_reasoning_effort(monkeypatch) -> None:
    body = _openai_warmup_body(monkeypatch, "none")
    assert body["reasoning_effort"] == "none"
    assert body["max_tokens"] == 1


def test_openai_warmup_omits_reasoning_effort_when_disabled(monkeypatch) -> None:
    body = _openai_warmup_body(monkeypatch, "")
    assert "reasoning_effort" not in body


def test_openai_touchup_sends_reasoning_effort(monkeypatch) -> None:
    # The record touch-up path (_propose_openai) builds its own request body and
    # must carry the same neutral reasoning-effort default.
    monkeypatch.setattr(
        llm,
        "settings",
        dataclasses.replace(config.settings, llm_reasoning_effort="none"),
    )
    captured: list[dict] = []
    payload = {
        "choices": [
            {
                "message": {"content": '{"changes":{},"rationale":{},"warnings":[]}'},
                "finish_reason": "stop",
            }
        ]
    }

    class _FakeTouchupResponse:
        status_code = 200
        text = "{}"

        def json(self) -> dict:
            return payload

        def raise_for_status(self) -> None:
            return None

    class _FakeTouchupClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self) -> _FakeTouchupClient:
            return self

        def __exit__(self, *exc) -> bool:
            return False

        def post(self, url, headers=None, json=None):  # noqa: A002 - httpx shape
            captured.append(json if isinstance(json, dict) else {})
            return _FakeTouchupResponse()

    monkeypatch.setattr(llm.httpx, "Client", _FakeTouchupClient)
    result = llm.propose_touchup(
        {"record_id": "r1", "work": "Old work"},
        ["work"],
        None,
        "Qwen4-35B-A3B",
        provider="openai",
        base_url="http://host.docker.internal:8080/v1",
        api_key=None,
    )

    assert captured and captured[0].get("reasoning_effort") == "none"
    assert result["provider"] == "openai"
