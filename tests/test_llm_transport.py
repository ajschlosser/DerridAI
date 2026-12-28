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

import pytest
from app import llm_transport
from app.llm_failures import ProviderRequestError
from app.llm_transport import _filtered_extra_options


def _install_failing_stream(monkeypatch, status_code: int, body: str) -> None:
    """Serve one failing Ollama stream response without a network."""

    class _FakeResponse:
        def __init__(self) -> None:
            self.status_code = status_code

        def __enter__(self) -> "_FakeResponse":
            return self

        def __exit__(self, *exc) -> bool:
            return False

        def read(self) -> bytes:
            return body.encode("utf-8")

        def iter_lines(self):
            return iter(())

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self) -> "_FakeClient":
            return self

        def __exit__(self, *exc) -> bool:
            return False

        def stream(self, method, url, json=None):  # noqa: A002 - httpx shape
            return _FakeResponse()

    monkeypatch.setattr(llm_transport.httpx, "Client", _FakeClient)


def _ollama_stream_call(monkeypatch, status_code: int, body: str):
    _install_failing_stream(monkeypatch, status_code, body)
    return llm_transport.chat_complete(
        provider="ollama",
        model="gemma4:e2b",
        base_url="http://host.docker.internal:11434",
        api_key=None,
        prompt="Reply with the JSON object.",
        json_mode=True,
        max_tokens=64,
        cancelled=lambda: False,
    )


def test_ollama_streaming_failure_keeps_typed_provider_classification(monkeypatch) -> None:
    # The cancellable streaming path must raise the same typed provider error as
    # the OpenAI streaming path and the non-streaming Ollama path, so retry
    # decisions come from stable fields instead of parsed exception text.
    with pytest.raises(ProviderRequestError) as error:
        _ollama_stream_call(monkeypatch, 500, "model 'x' not found, try 'ollama pull x'")

    assert error.value.status_code == 500
    assert error.value.failure_class == "transient_provider"
    assert error.value.retryable is True
    assert "Ollama returned HTTP 500" in str(error.value)


def test_ollama_streaming_authentication_failure_is_not_retryable(monkeypatch) -> None:
    with pytest.raises(ProviderRequestError) as error:
        _ollama_stream_call(monkeypatch, 401, "unauthorized")

    assert error.value.failure_class == "authentication"
    assert error.value.retryable is False


def test_openai_extra_options_cannot_override_structured_output_contract() -> None:
    filtered = _filtered_extra_options(
        {
            "response_format": {"type": "json_object"},
            "stream": True,
            "model": "other-model",
            "messages": [{"role": "system", "content": "override"}],
            "frequency_penalty": 0.2,
        },
        reserved={"model", "messages", "response_format", "stream"},
    )

    assert filtered == {"frequency_penalty": 0.2}


def test_ollama_extra_options_cannot_smuggle_format_control() -> None:
    filtered = _filtered_extra_options(
        {
            "format": "json",
            "stream": True,
            "model": "other-model",
            "messages": [],
            "repeat_last_n": 128,
        },
        reserved={"format", "model", "messages", "stream"},
    )

    assert filtered == {"repeat_last_n": 128}
