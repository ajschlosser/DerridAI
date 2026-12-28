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

"""Robust LLM translation of interface dictionaries.

Why: administrators can machine-translate the UI into new languages. Local models
often return broken JSON or wrap it in an extra key, so the pipeline must repair,
split (bisect) and finally fall back to plain text rather than fail the language.
How: stubs the app.rag module (avoids real LLM/Chroma dependencies), re-imports
app.i18n_translation, and replaces chat_complete with fake providers.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_translation_pipeline_has_json_repair_bisection_and_plain_text_last_resort(monkeypatch):
    """Invalid JSON for large batches is recovered by splitting and, if needed, plain text.

    A fake provider returns "not json" for batches larger than 3 items and
    valid JSON otherwise, so 12 strings must be bisected. Expected: all 12 translated,
    zero failures, and more than one structured call.
    """
    rag_stub = ModuleType("app.rag")
    rag_stub._extract_json = lambda raw: json.loads(raw)
    rag_stub.chat_complete = lambda **kwargs: "{}"
    monkeypatch.setitem(sys.modules, "app.rag", rag_stub)
    sys.modules.pop("app.i18n_translation", None)
    module = importlib.import_module("app.i18n_translation")

    source = {f"ui.item_{i}": f"Save interface setting number {i}" for i in range(12)}
    calls = {"structured": 0, "plain": 0}

    def brittle_chat(**kwargs):
        if kwargs.get("json_mode") is False:
            calls["plain"] += 1
            original = kwargs["prompt"].rsplit("\n\n", 1)[-1]
            return "ES " + original
        calls["structured"] += 1
        # Simulate a provider that emits invalid structured output for larger
        # requests but succeeds after the pipeline splits them.
        batch = json.loads(kwargs["prompt"].split("SOURCE (en-US):\n", 1)[1])
        if len(batch) > 3:
            return "not json"
        return json.dumps({key: f"ES {value}" for key, value in batch.items()})

    monkeypatch.setattr(module, "chat_complete", brittle_chat)
    translated, stats = module.translate_english_dictionary(
        code="es-MX", dictionary=source, provider="ollama", model="translator", base_url=None, api_key=None
    )
    assert len(translated) == len(source)
    assert stats["failed_count"] == 0
    assert calls["structured"] > 1


def test_translation_pipeline_accepts_common_nested_translation_wrapper(monkeypatch):
    """Accept {"translations": {...}} as well as a flat mapping.

    Why: models commonly wrap the answer in a "translations" object; rejecting it would
    discard a correct translation. Expect both strings translated with no failures.
    """
    rag_stub = ModuleType("app.rag")
    rag_stub._extract_json = lambda raw: json.loads(raw)
    rag_stub.chat_complete = lambda **kwargs: "{}"
    monkeypatch.setitem(sys.modules, "app.rag", rag_stub)
    sys.modules.pop("app.i18n_translation", None)
    module = importlib.import_module("app.i18n_translation")

    source = {"action.save": "Save changes", "action.cancel": "Cancel changes"}

    def wrapped_chat(**kwargs):
        batch = json.loads(kwargs["prompt"].split("SOURCE (en-US):\n", 1)[1])
        return json.dumps({"translations": {key: f"FR {value}" for key, value in batch.items()}})

    monkeypatch.setattr(module, "chat_complete", wrapped_chat)
    translated, stats = module.translate_english_dictionary(
        code="fr-FR", dictionary=source, provider="ollama", model="translator", base_url=None, api_key=None
    )
    assert translated == {key: f"FR {value}" for key, value in source.items()}
    assert stats["failed_count"] == 0


def test_translation_signal_excludes_keys_the_model_never_delivered(monkeypatch):
    """Undelivered keys are failure bookkeeping, not translation signal.

    Why: the changed/candidate ratio drives the copy-repair pass and the
    "effectively untranslated" guard. Counting keys the provider never
    returned as changed inflates the ratio and can mask both guards exactly
    when structural failures co-occur with copied English.
    How: ui.c was never delivered and ui.b came back as a verbatim copy; only
    delivered keys count toward the signal.
    """
    rag_stub = ModuleType("app.rag")
    rag_stub._extract_json = lambda raw: json.loads(raw)
    rag_stub.chat_complete = lambda **kwargs: "{}"
    monkeypatch.setitem(sys.modules, "app.rag", rag_stub)
    sys.modules.pop("app.i18n_translation", None)
    module = importlib.import_module("app.i18n_translation")

    source = {
        "ui.a": "Save the current interface setting",
        "ui.b": "Cancel the current operation",
        "ui.c": "Delete the current selection",
    }
    translated = {
        "ui.a": "Guardar la configuración actual de la interfaz",
        "ui.b": "Cancel the current operation",
    }
    changed, candidates, unchanged_keys = module._translation_signal(source, translated)
    assert changed == 1
    assert candidates == 2
    assert unchanged_keys == ["ui.b"]


def test_structural_failures_do_not_mask_the_unchanged_english_guards(monkeypatch):
    """Copied English plus a few structural failures must still trip both guards.

    Why: undelivered keys counted as "changed" signal pushed changed/candidate
    above the repair threshold and unchanged_ratio below the untranslated
    threshold, so a model that copied English while failing 3 of 40 keys
    installed a dictionary that was mostly English copies with only a fallback
    warning.
    How: 40 strings; 6 come back translated, 3 are omitted from every JSON
    response (the plain-text fallback returns empty text for them), and the
    remaining 31 are copied verbatim. Expect LanguageTranslationError with the
    unchanged-English message and honest delivered-only signal counts.
    """
    rag_stub = ModuleType("app.rag")
    rag_stub._extract_json = lambda raw: json.loads(raw)
    rag_stub.chat_complete = lambda **kwargs: "{}"
    monkeypatch.setitem(sys.modules, "app.rag", rag_stub)
    sys.modules.pop("app.i18n_translation", None)
    module = importlib.import_module("app.i18n_translation")

    translated_indices = {3, 10, 17, 24, 31, 38}
    omitted_indices = {5, 19, 33}
    source = {f"ui.phrase_{i}": f"Interface phrase number {i} that stays in English" for i in range(40)}
    omitted_texts = {source[f"ui.phrase_{i}"] for i in omitted_indices}

    def copyish_chat(**kwargs):
        if kwargs.get("json_mode") is False:
            text = kwargs["prompt"].rsplit("\n\n", 1)[-1]
            return "" if text in omitted_texts else text
        batch = json.loads(kwargs["prompt"].split("SOURCE (en-US):\n", 1)[1])
        response = {}
        for key, value in batch.items():
            index = int(key.rsplit("_", 1)[1])
            if index in omitted_indices:
                continue
            response[key] = f"ES {value}" if index in translated_indices else value
        return json.dumps(response)

    monkeypatch.setattr(module, "chat_complete", copyish_chat)
    with pytest.raises(module.LanguageTranslationError, match="mostly unchanged English") as excinfo:
        module.translate_english_dictionary(
            code="es-MX", dictionary=source, provider="ollama", model="translator", base_url=None, api_key=None
        )
    assert excinfo.value.stats["changed_count"] == 6
    assert excinfo.value.stats["candidate_count"] == 37


