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

"""R18 acceptance: contract decoding must not change a stored assertion (T18).

The plan's acceptance criteria, translated into DerridAI behavior:

- Unsupported contract versions are refused clearly and their bytes stay
  untouched: a run envelope declaring version 99, a legacy ``version: 1``
  document, or an unknown format marker is never silently relabeled as the
  current contract (owner rulings D19/D22).
- The identical supported payload, read cold (first decode, migration runs),
  warm (a later decode in the same reader) and in a separate process, agrees
  on the T18 comparison surface: the selection, the four status axes
  (derivation, evaluation, authority, value), evidence and repeated fields.
  Legacy materialization timestamps may legitimately differ between
  independent decodes; scholarly content may not.
- Unsupported legacy data (an assertion the current contract cannot decode)
  is refused visibly on every read — dropped entries are reported, never
  silently substituted — and every read leaves the stored bytes intact.

The ledger-format half of T18 (allowed JSONL formats, unknown-extension
behavior, plaintext refusal under the recorded D19 support decision) lives in
``test_publication_format_rejection.py``.
"""

from __future__ import annotations

import json
import subprocess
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

from app.corpus import corpus_builder as cb
from app.corpus.corpus_run_config import RUN_ENVELOPE_FORMAT, load_run_config
from app.field_assertions import create_model_assertion
from app.metadata.metadata_schema import (
    MetadataSchema,
    SchemaField,
    SchemaGroup,
    SchemaMember,
)
from pydantic import ValidationError

# --- run-envelope contract versions: refusal, never relabeling --------------


def _write_run_config(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "corpus-run.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_run_envelope_version_99_is_refused_and_bytes_preserved(tmp_path):
    """A version marker this runtime does not support is never relabeled as current."""
    path = _write_run_config(tmp_path, "version: 99\n")

    with pytest.raises(ValidationError):
        load_run_config(path)

    assert path.read_text(encoding="utf-8") == "version: 99\n"


def test_run_envelope_v1_document_with_current_marker_is_refused(tmp_path):
    """Owner ruling D22: the v1 bridge is removed; a v1 document is refused clearly."""
    text = f"format: {RUN_ENVELOPE_FORMAT}\nversion: 1\n"
    path = _write_run_config(tmp_path, text)

    with pytest.raises(ValueError, match="unsupported run-contract version"):
        load_run_config(path)

    assert path.read_text(encoding="utf-8") == text


def test_run_envelope_unknown_format_marker_is_refused(tmp_path):
    """An unknown format marker fails validation instead of being coerced."""
    text = "format: derridai-corpus-run-999\nversion: 2\n"
    path = _write_run_config(tmp_path, text)

    with pytest.raises(ValidationError):
        load_run_config(path)

    assert path.read_text(encoding="utf-8") == text


# --- repository read fixtures ------------------------------------------------


def _repository_with_build(tmp_path: Path):
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    asset = {
        "asset_id": "asset-r18", "sha256": "sha", "filename": "book.pdf", "page_count": 20,
        "block_count": 12, "ocr_pages": 0, "warnings": [], "metadata": {}, "pages": [],
    }
    cb._json_write(repo.asset_meta_path(asset["asset_id"]), asset)
    built = repo.create_build({
        "asset_id": asset["asset_id"], "source_sha256": "sha", "source_filename": "book.pdf",
        "source_page_count": 20, "source_block_count": 12, "schema_version": cb.SCHEMA_VERSION,
        "profile_id": cb.PROFILE_VERSION, "profile_version": 8, "app_version": "0.60.0",
        "provider": "ollama", "model": "test-model", "request": {"provider_profile_id": "primary"},
        "manifest": {}, "validation": {"valid": True},
    })
    return repo, built["build_id"]


def _plant_payload(repo: cb.PdfCorpusRepository, build_id: str, payload: str) -> None:
    """Store a payload byte-exactly, bypassing the migrating write path.

    The normal write path always persists the migrated form, so an unmigrated
    stored payload can only arrive from restored or externally produced data.
    Planting one directly is the only way to exercise the read contract for
    such data (finding R18).
    """
    path = repo.build_records_path(build_id)
    path.write_text(payload + "\n", encoding="utf-8")
    with repo._records_db(build_id) as connection:
        connection.execute("DELETE FROM corpus_records")
        connection.execute(
            "INSERT INTO corpus_records(record_id, ordinal, payload) VALUES (?, ?, ?)",
            ("rec-r18", 0, payload),
        )


_LEGACY_PAYLOAD = {
    "record_id": "rec-r18",
    "record_revision": 1,
    "text": "A source-bound passage.",
    "speaker": "Derrida",
    "metadata_field_status": {"speaker": {"status": "model_inferred", "confidence": 0.9}},
    "metadata_evidence": {"speaker": [{"block_id": "b1", "text": "Derrida"}]},
}


def _asserted_view(record: dict) -> dict:
    """The T18 comparison surface: selection, four axes, evidence, repeated fields.

    Materialization timestamps are deliberately outside the comparison: an
    independent decode of legacy state legitimately stamps a fresh
    ``created_at``, while every scholarly dimension must be identical.
    """
    buckets = record.get("field_assertions") or {}
    return {
        "selection": record.get("current_field_assertions"),
        "field_ids": sorted(buckets),
        "axes": {
            field_id: [
                (
                    assertion["derivation_method"],
                    assertion["evaluation_status"],
                    assertion["authority_status"],
                    assertion["value_status"],
                )
                for assertion in bucket
            ]
            for field_id, bucket in buckets.items()
        },
        "evidence": {
            field_id: [assertion["evidence"] for assertion in bucket]
            for field_id, bucket in buckets.items()
        },
        "repeated": {
            field_id: [
                (
                    assertion.get("container_field_id"),
                    assertion.get("instance_id"),
                    assertion.get("member_field_id"),
                    assertion.get("member_name"),
                    assertion.get("value"),
                )
                for assertion in bucket
            ]
            for field_id, bucket in buckets.items()
        },
        "root_values": {
            key: record.get(key)
            for key in ("text", "speaker")
        },
    }


def _read_in_subprocess(repo_root: Path, build_id: str) -> list[dict]:
    """Read the build in a genuinely separate process (T18)."""
    script = (
        "import json, sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(ROOT / 'api')!r})\n"
        "from app.corpus import corpus_builder as cb\n"
        f"repo = cb.PdfCorpusRepository(Path({str(repo_root)!r}))\n"
        "# Third-party import warnings may precede the payload; the marker\n"
        "# keeps the JSON unambiguous.\n"
        "print('@@R18JSON@@', flush=True)\n"
        f"print(json.dumps(repo.load_records({build_id!r}), ensure_ascii=False))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=True,
    )
    _, _, payload = result.stdout.partition("@@R18JSON@@\n")
    return json.loads(payload)


# --- cold/warm parity for one supported payload ------------------------------


def test_identical_supported_payload_reads_identically_cold_warm_and_across_processes(
    tmp_path,
):
    """T18: cold, warm and separate-process reads of one payload agree.

    The warm read is the regression this suite pins: a stored payload that
    needed migration must never come back in its unmigrated form on a later
    read, because then the same Record carries assertions to one reader and
    raw legacy metadata to another.
    """
    repo, build_id = _repository_with_build(tmp_path)
    _plant_payload(repo, build_id, json.dumps(_LEGACY_PAYLOAD, ensure_ascii=False))
    stored_before = repo.build_records_path(build_id).read_bytes()

    cold = repo.load_records(build_id)[0]
    warm = repo.load_records(build_id)[0]
    fresh = cb.PdfCorpusRepository(repo.root).load_records(build_id)[0]
    separate = _read_in_subprocess(repo.root, build_id)[0]

    assert cold.get("field_assertions"), "the cold read must decode legacy state into assertions"
    assert warm.get("field_assertions"), "the warm read must not return the unmigrated stored form"
    expected = _asserted_view(cold)
    for reader in (warm, fresh, separate):
        assert _asserted_view(reader) == expected
    assert repo.build_records_path(build_id).read_bytes() == stored_before


def test_repeatable_member_assertions_are_stable_across_reads(tmp_path):
    """T18 'repeated fields': member identity and values survive every read unchanged."""
    schema = MetadataSchema(
        name="Relations",
        groups=[
            SchemaGroup(key="discourse", label="Discourse", intro="Classify."),
            SchemaGroup(key="quotation", label="Quotation", intro="Extract."),
        ],
        fields=[
            SchemaField(
                field_id="field-quotation-relations",
                name="quotation_relations",
                label="Quotation relations",
                type="repeatable",
                group="quotation",
                max_items=4,
                members=[
                    SchemaMember(
                        field_id="member-quoted-speaker",
                        name="quoted_speaker",
                        label="Quoted speaker",
                    ),
                    SchemaMember(
                        field_id="member-quoted-addressee",
                        name="quoted_addressee",
                        label="Quoted addressee",
                    ),
                ],
            )
        ],
    )
    repo, build_id = _repository_with_build(tmp_path)
    record = {
        "record_id": "rec-r18-repeatable",
        "record_revision": 1,
        "text": "A passage quoting Kant on hospitality.",
    }
    create_model_assertion(
        record,
        "quotation_relations",
        [{
            "instance_id": "relation:levinas",
            "quoted_speaker": "Levinas",
            "quoted_addressee": "Derrida",
        }],
        schema=schema,
        confidence=0.8,
        evidence=[{"block_id": "b1"}],
    )
    repo.save_records(build_id, [record])
    stored_before = repo.build_records_path(build_id).read_bytes()

    cold = repo.load_records(build_id)[0]
    warm = repo.load_records(build_id)[0]
    separate = _read_in_subprocess(repo.root, build_id)[0]

    members = [
        assertion
        for bucket in cold["field_assertions"].values()
        for assertion in bucket
        if assertion.get("container_field_id")
    ]
    assert {(item["instance_id"], item["member_name"]) for item in members} == {
        ("relation:levinas", "quoted_speaker"),
        ("relation:levinas", "quoted_addressee"),
    }
    expected = _asserted_view(cold)
    for reader in (warm, separate):
        assert _asserted_view(reader) == expected
    assert repo.build_records_path(build_id).read_bytes() == stored_before


# --- unsupported legacy data: visible refusal, bytes intact ------------------


def test_undecodable_assertion_is_refused_visibly_on_every_read(tmp_path):
    """An assertion outside the current contract is reported, never silently dropped.

    Both reads refuse the same way: the entry is absent from the decoded
    record and reported in ``field_assertion_errors``; the stored bytes stay
    untouched so the original data remains recoverable.
    """
    repo, build_id = _repository_with_build(tmp_path)
    unsupported = {
        "record_id": "rec-r18-unsupported",
        "record_revision": 1,
        "text": "A source-bound passage.",
        "field_assertions": {
            "field-some-field": [{
                "assertion_id": "assertion-unsupported",
                "record_id": "rec-r18-unsupported",
                "field_id": "field-some-field",
                "field_name": "some_field",
                "value": "A value",
                "derivation_method": "not_a_real_derivation_method",
                "evaluation_status": "value_supported",
            }]
        },
        "current_field_assertions": {"field-some-field": "assertion-unsupported"},
    }
    _plant_payload(repo, build_id, json.dumps(unsupported, ensure_ascii=False))
    stored_before = repo.build_records_path(build_id).read_bytes()

    first = repo.load_records(build_id)[0]
    second = repo.load_records(build_id)[0]

    for read in (first, second):
        buckets = read.get("field_assertions") or {}
        ids = {
            assertion.get("assertion_id")
            for bucket in buckets.values()
            for assertion in bucket
        }
        assert "assertion-unsupported" not in ids, (
            "an undecodable assertion must not be relabeled as a current one"
        )
        errors = read.get("field_assertion_errors") or []
        assert any("assertion-unsupported" in str(error) for error in errors), (
            "the dropped entry must stay visible to reviewers"
        )
    assert repo.build_records_path(build_id).read_bytes() == stored_before