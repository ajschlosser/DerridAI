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

"""The documentary translation disclosure survives the build and publication paths (Q27/D20).

Why: worker J's Q27 contract puts `translation_method` on the document manifest with a
closed vocabulary (original | human_translation | machine_translation) and a strict
null discipline: omitted means no state asserted, a translation flag alone never
identifies the method, and nothing is ever defaulted to "original". Two wiring
points live in files this suite's owner maintains: the manifest-generation prompt
must ask for the method under the same discipline as `document_is_translation`,
and the publication site projection must carry the declaration through so a
disclosed machine translation does not lose its label on the site.

How: the manifest prompt is captured from a scripted model call and checked for the
question and its discipline; the proposal's passage through validation is pinned,
including that an answer without the method stays None. The layer-contract constant
is pinned to carry a generation, so a pre-change cached proposal can never be
reused as if it had asked about the method. The site bundle is built through the
real packaging path for both record profiles and the published rows are decoded
from the bundle itself.
"""

from __future__ import annotations

import base64
import io
import json
import sys
import types
import zipfile
from pathlib import Path

sys.modules.setdefault("chromadb", types.SimpleNamespace())
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

import pytest
from app import site_publication
from app.corpus import corpus_build_manager as cbm
from app.corpus import corpus_builder as cb
from app.corpus.corpus_publication import (
    serialize_public_record,
    validate_publication_record,
)
from app.field_assertions import field_identity
from app.pipelines import store as store_module

REQUEST = {"provider": "ollama", "model": "primary-model"}
SOURCE = "Deconstruction begins where structure ends."
ASSET = {
    "asset_id": "a",
    "filename": "x.pdf",
    "metadata": {"title": "Embedded title"},
    "media_kind": "pdf",
}
_DISCIPLINE = "null unless the source itself supports that conclusion"
_VOCABULARY = '"original", "human_translation", "machine_translation"'


@pytest.fixture
def manager(tmp_path: Path):
    return cb.PdfCorpusBuildManager(cb.PdfCorpusRepository(tmp_path / "repo"), max_workers=1)


@pytest.fixture(autouse=True)
def _isolated_pipeline_store(monkeypatch: pytest.MonkeyPatch):
    # The manifest trace store is process-global; this suite asserts on prompts
    # and proposals, never on trace persistence, so keep writes out of it.
    monkeypatch.setattr(store_module.pipeline_store, "put_run", lambda trace: trace)


def _build(manager) -> str:
    return manager.repo.create_build({
        "asset_id": "a", "source_sha256": "x", "source_filename": "x.pdf", "source_page_count": 1,
        "source_block_count": 3, "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION,
        "profile_version": 7, "provider": "ollama", "model": "test", "request": {}, "warnings": [],
    })["build_id"]


def _provider(monkeypatch: pytest.MonkeyPatch, replies: dict[str, list[object]]) -> list[dict[str, object]]:
    """Script each model's replies in order and capture every prompt the build sends."""
    calls: list[dict[str, object]] = []

    def fake_chat_complete(**kwargs):
        calls.append({"model": kwargs["model"], "prompt": kwargs["prompt"], "max_tokens": kwargs["max_tokens"]})
        return replies[kwargs["model"]].pop(0)

    monkeypatch.setattr(cbm, "chat_complete", fake_chat_complete)
    return calls


def _analyse(manager, monkeypatch: pytest.MonkeyPatch, reply: str) -> tuple[dict, str]:
    calls = _provider(monkeypatch, {"primary-model": [reply]})
    build_id = _build(manager)
    blocks = [{"block_id": "b1", "page": 1, "type": "paragraph", "text": SOURCE}]
    result = manager._document_manifest(ASSET, blocks, REQUEST, build_id)
    return result, str(calls[0]["prompt"])


# --- The manifest prompt asks for the method under the null discipline ----------


def test_manifest_prompt_asks_for_the_translation_method_with_the_null_discipline(
    manager, monkeypatch: pytest.MonkeyPatch,
):
    """The prompt poses the method question and never offers a default."""
    result, prompt = _analyse(
        manager, monkeypatch, '{"title": "Manifest title", "translation_method": "machine_translation"}',
    )
    assert "translation_method" in prompt
    # The closed vocabulary is offered, so the model answers inside the contract.
    assert _VOCABULARY in prompt
    # The same null discipline governs the flag and the method: the question is
    # asked of both fields, identically.
    assert prompt.count(_DISCIPLINE) == 2
    assert "never default to" in prompt and "never invent a method" in prompt
    # The proposal passes validation and post-processing unchanged.
    assert result["translation_method"] == "machine_translation"


def test_manifest_prompt_discipline_leaves_an_unasked_answer_none(
    manager, monkeypatch: pytest.MonkeyPatch,
):
    """An answer without the method stays None: the question is never force-filled."""
    result, _ = _analyse(manager, monkeypatch, '{"title": "Manifest title"}')
    assert result["translation_method"] is None


def test_manifest_response_contract_declares_a_generation():
    """A contract change must miss cached proposals, so the layer contract carries a version.

    The reuse suite already proves the mechanism (a bumped contract is a guaranteed
    miss); this pin keeps the real constant from silently reverting to the bare,
    unversioned name, which would reuse pre-change proposals as if they had asked
    about the translation method.
    """
    assert cbm._DOCUMENT_MANIFEST_SCHEMA != "derridai_document_manifest"


# --- The publication path carries the disclosure --------------------------------


def _disclosed_record(**overrides: object) -> dict:
    record: dict = {
        "record_id": "r-mt",
        "record_revision": 1,
        "text": SOURCE,
        "source_document_id": "doc-a",
        "source_spans": [{"source_document_id": "doc-a", "block_id": "b1", "page": 1}],
        "work": "Glas",
        "document_is_translation": True,
        "translation_method": "machine_translation",
        "original_language": "fr",
    }
    record.update(overrides)
    return record


def test_publication_serializer_and_validator_keep_the_disclosure():
    """The deny-list path does not strip the declaration, and validation accepts it."""
    public = serialize_public_record(_disclosed_record())
    assert public["translation_method"] == "machine_translation"
    assert public["document_is_translation"] is True
    assert public["original_language"] == "fr"
    assert validate_publication_record(public) == []


def _site_bundle(monkeypatch: pytest.MonkeyPatch, record: dict, profile: str) -> dict:
    """Build a real site bundle around one record and decode its published rows."""
    monkeypatch.setattr(
        site_publication,
        "ensure_runtime",
        lambda: {
            "engine": b"export const engine = 1;",
            "license": b"Apache License fixture",
            "wasm_factory": b"export default function factory() {}",
            "wasm": b"\x00asm" + bytes(range(64)) * 4,
        },
    )
    monkeypatch.setattr(
        site_publication.store,
        "export_site_projection",
        lambda store_name, works: {
            "store": {"name": store_name, "filter_fields": ["work"]},
            "records": [{"record": record, "embedding": None}],
        },
    )
    bundle = site_publication.build_site_bundle(
        store_name="derrida", works=["Glas"], title="Site", record_profile=profile,
    )
    with zipfile.ZipFile(io.BytesIO(bundle.payload)) as archive:
        runtime = archive.read("derridai-site.js").decode("utf-8")
    payload = runtime[len(f"globalThis.{site_publication.PACKAGE_GLOBAL}="):].split(";\n", 1)[0]
    package = json.loads(payload)
    rows = json.loads(base64.b64decode(package["chunks"][0]["records_b64"]))
    assert len(rows) == 1
    return rows[0]


def test_site_complete_profile_carries_the_translation_disclosure(monkeypatch: pytest.MonkeyPatch):
    """A disclosed machine translation keeps its label through the site projection."""
    row = _site_bundle(monkeypatch, _disclosed_record(), "complete")
    assert row["translation_method"] == "machine_translation"
    assert row["document_is_translation"] is True
    assert row["original_language"] == "fr"


def test_site_reader_profile_keeps_the_value_and_omits_only_the_assertion_layer(
    monkeypatch: pytest.MonkeyPatch,
):
    """The reader profile drops the assertion layer as declared; the disclosure travels."""
    fid = field_identity("translation_method")
    record = _disclosed_record(
        field_assertions={fid: [{
            "assertion_id": "a-mt",
            "record_id": "r-mt",
            "field_id": fid,
            "field_name": "translation_method",
            "derivation_method": "human",
            "evaluation_status": "value_supported",
            "value": "machine_translation",
            "value_status": "present",
            "authority_status": "human_confirmed",
        }]},
        current_field_assertions={fid: "a-mt"},
    )
    row = _site_bundle(monkeypatch, record, "reader")
    # The declared redaction is exactly the assertion layer...
    assert "field_assertions" not in row
    assert "current_field_assertions" not in row
    # ...and the documentary disclosure is not part of it: the value and the
    # reference fields survive the projection unchanged.
    assert row["translation_method"] == "machine_translation"
    assert row["document_is_translation"] is True
    assert row["original_language"] == "fr"