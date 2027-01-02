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

"""Built-in language dictionaries and their usage in the web app.

Why: English and French must stay complete and equivalent, every string the
frontend asks for must exist, and administrator edits to a dictionary must survive
restarts.
How: reads the locale modules with `ast` (no import) and scans web sources with
regular expressions; the last test uses a temporary SQLite system repository.
"""

from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _translation_dicts() -> dict[str, dict[str, str]]:
    """Load EN_US and FR_CA from the locale modules without importing them."""
    def load(path: Path, variable: str) -> dict[str, str]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                target = node.targets[0] if isinstance(node, ast.Assign) else node.target
                value = node.value
                if isinstance(target, ast.Name) and target.id == variable:
                    return ast.literal_eval(value)
        raise AssertionError(f"{variable} not found in {path}")
    return {
        "DEFAULT_EN_US": load(ROOT / "api/app/locales/en_us.py", "EN_US"),
        "DEFAULT_FR_CA": load(ROOT / "api/app/locales/fr_ca.py", "FR_CA"),
    }










def test_english_and_quebec_french_dictionaries_are_complete_and_placeholder_safe():
    """Same keys in both languages, correct French name, matching numbers and {placeholders}.

    Every English value's {placeholder} names must appear in the French value, and the
    numbers in vector.sync_behavior_help must agree.
    """
    dictionaries = _translation_dicts()
    english = dictionaries["DEFAULT_EN_US"]
    french = dictionaries["DEFAULT_FR_CA"]
    assert len(english) >= 1500
    assert set(english) == set(french)
    assert french["language.french_ca"] == "Français"
    assert "500" in french["vector.sync_behavior_help"]
    assert re.findall(r"\d+", english["vector.sync_behavior_help"]) == re.findall(r"\d+", french["vector.sync_behavior_help"])
    for key, source in english.items():
        source_slots = sorted(re.findall(r"\{[A-Za-z_][A-Za-z0-9_]*\}", source))
        target_slots = sorted(re.findall(r"\{[A-Za-z_][A-Za-z0-9_]*\}", french[key]))
        assert source_slots == target_slots, key


def test_french_dictionary_uses_typographic_apostrophes():
    """French elisions use the typographic apostrophe (U+2019), not the ASCII one.

    docs/LOCALIZATION_FR_CA.md requires French typography conventions, and the
    dictionary's house style is overwhelmingly U+2019 in elisions like
    l'annotation. An ASCII apostrophe between two letters is a stray slip;
    the assertion names every offending key so the fix stays mechanical.
    """
    french = _translation_dicts()["DEFAULT_FR_CA"]
    pattern = re.compile(r"[A-Za-zÀ-ÿ]'[A-Za-zÀ-ÿ]")
    offenders = sorted(key for key, value in french.items() if pattern.search(value))
    assert offenders == []


def test_all_literal_i18n_keys_used_by_web_code_exist_in_both_builtins():
    """Every literal key passed to i18n.t / tf / tr in web/src exists in both languages.

    Legacy context-free keys (e.g. ui.cancel) resolve through the alias table in
    web/src/stores/i18n.ts, so an alias satisfies a used key provided its shared target
    exists in both dictionaries. Limitation: keys built dynamically in code (template
    strings) cannot be found by this regex scan.
    """
    dictionaries = _translation_dicts()
    english = dictionaries["DEFAULT_EN_US"]
    french = dictionaries["DEFAULT_FR_CA"]
    used: set[str] = set()
    patterns = [
        re.compile(r"\bi18n\.(?:t|tf)\(\s*['\"]([^'\"]+)['\"]"),
        re.compile(r"\btrf?\(\s*['\"]([^'\"]+)['\"]"),
    ]
    for path in (ROOT / "web/src").rglob("*"):
        if path.suffix not in {".vue", ".ts", ".js"}:
            continue
        text = path.read_text(encoding="utf-8")
        for pattern in patterns:
            used.update(pattern.findall(text))
    # Context-free labels are aliased to shared `common.*` keys in the i18n store
    # (legacy keys resolve there first). A used key is satisfied by its alias
    # target, and every alias target must itself exist in both dictionaries.
    aliases = dict(re.findall(
        r'"([^"]+)":\s*"(common\.[^"]+)"',
        (ROOT / "web/src/i18n/englishDefault.ts").read_text(encoding="utf-8"),
    ))
    assert aliases, "COMMON_KEY_ALIASES not found in web/src/i18n/englishDefault.ts"
    assert set(aliases.values()) - set(english) == set()
    assert set(aliases.values()) - set(french) == set()
    used = {aliases.get(key, key) for key in used}
    assert used - set(english) == set()
    assert used - set(french) == set()


def test_frontend_english_defaults_match_builtin_en_us():
    """web/src/i18n/enUsDefaults.json is the exported EN_US dictionary."""
    import json

    english = _translation_dicts()["DEFAULT_EN_US"]
    exported = json.loads((ROOT / "web/src/i18n/enUsDefaults.json").read_text(encoding="utf-8"))
    assert exported == english


def test_locale_export_parser_preserves_both_key_quotes_and_adjacent_values():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required to exercise the locale exporter")
    source = r"""EN_US = {
        'single': 'one',
        "double": "two",
        "joined": ('three ' "four"),
        "escaped\"key": "escaped",
        'line': 'first\nsecond',
    }"""
    script = (
        "import { parseEnUsPy } from './scripts/parse-en-us-locale.mjs';"
        f"process.stdout.write(JSON.stringify(parseEnUsPy({json.dumps(source)})));"
    )
    result = subprocess.run(
        [node, "--input-type=module", "-e", script],
        cwd=ROOT, text=True, capture_output=True, check=True,
    )
    assert json.loads(result.stdout) == {
        "single": "one", "double": "two", "joined": "three four",
        'escaped"key': "escaped", "line": "first\nsecond",
    }




def test_builtin_dictionaries_bootstrap_current_values_and_preserve_admin_edits(tmp_path, monkeypatch):
    """A fresh database gets the built-in languages; an admin edit survives a new store.

    After editing fr-CA "app.subtitle" and creating a new SystemStore on the same
    database, the custom text is still there (built-ins do not overwrite admin edits).
    """
    import app.system_store as store_module
    from app.persistence import SQLiteSystemRepository

    repository = SQLiteSystemRepository(tmp_path / "derridai-system.sqlite3")
    monkeypatch.setattr(store_module, "system_repository", repository)

    store = store_module.SystemStore()
    fresh = store.snapshot()
    assert fresh["languages"]["fr-CA"]["name"] == "Français"
    assert fresh["languages"]["en-US"]["dictionary"]["app.name"] == "DerridAI"
    assert fresh["languages"]["fr-CA"]["dictionary"]["nav.rag"] == "Recherche"

    fr = store.get_language("fr-CA")
    dictionary = dict(fr["dictionary"])
    dictionary["app.subtitle"] = "Mon libellé personnalisé"
    store.put_language("fr-CA", name=fr["name"], flag=fr["flag"], dictionary=dictionary)

    preserved = store_module.SystemStore().snapshot()
    assert preserved["languages"]["fr-CA"]["dictionary"]["app.subtitle"] == "Mon libellé personnalisé"

def test_metadata_schema_copy_keys_exist_in_both_builtins():
    """Metadata-schema scoped copy, including generated key families, is complete.

    useSchemaCopy prefixes local t/tf calls with schemas. The general frontend
    key scanner cannot see that indirection or template-string key families,
    so this test owns the feature-specific contract.
    """
    dictionaries = _translation_dicts()
    english = dictionaries["DEFAULT_EN_US"]
    french = dictionaries["DEFAULT_FR_CA"]
    feature_root = ROOT / "web/src/components/metadata-schemas"
    sources = [
        ROOT / "web/src/components/MetadataSchemaEditor.vue",
        *sorted(feature_root.glob("*.vue")),
    ]

    required: set[str] = set()
    literal_pattern = re.compile(r"\b(?:t|tf)\(\s*['\"]([^'\"]+)['\"]")
    for path in sources:
        source = path.read_text(encoding="utf-8")
        required.update(f"schemas.{key}" for key in literal_pattern.findall(source))

    metadata_api = (ROOT / "web/src/api/metadataSchemas.ts").read_text(encoding="utf-8")
    document_block = re.search(
        r"export const DOCUMENT_FIELD_NAMES\s*=\s*\[(.*?)\]\s*as const",
        metadata_api,
        re.DOTALL,
    )
    assert document_block
    document_fields = re.findall(r'"([^"]+)"', document_block.group(1))
    required.update(f"schemas.document_field.{name}" for name in document_fields)
    required.update({"schemas.required_for_evidence", "schemas.required_for_publication"})

    nlp_source = (ROOT / "web/src/domain/nlpTags.ts").read_text(encoding="utf-8")
    for constant, prefix in (
        ("UNIVERSAL_POS_TAG_OPTIONS", "pos_tag"),
        ("NER_TAG_OPTIONS", "ner_tag"),
    ):
        block = re.search(
            rf"export const {constant}.*?=\s*\[(.*?)\];",
            nlp_source,
            re.DOTALL,
        )
        assert block
        values = re.findall(r'value:\s*"([^"]+)"', block.group(1))
        required.update(f"schemas.{prefix}.{value.lower()}" for value in values)

    field_form = (feature_root / "SchemaFieldForm.vue").read_text(encoding="utf-8")
    matching_block = re.search(
        r"const MATCHING_MODES.*?=\s*\[(.*?)\];",
        field_form,
        re.DOTALL,
    )
    assert matching_block
    matching_modes = re.findall(r'"([^"]+)"', matching_block.group(1))
    required.add("schemas.value_matching_default_note")
    for mode in matching_modes:
        required.add(f"schemas.value_matching_{mode}")
        required.add(f"schemas.value_matching_{mode}_note")

    assert required - set(english) == set()
    assert required - set(french) == set()
