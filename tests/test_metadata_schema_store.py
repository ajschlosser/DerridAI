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

"""Saved-schema store failure contract: missing is not damaged.

A saved schema file that exists but cannot be read or validated is reported as
``SchemaInvalid`` with the reason — never as ``SchemaNotFound``. Reporting a
damaged scholarly artifact as "absent" hides the real state from the reviewer
who saved it (cELF remediation: failures stay visible and distinguishable).
The repair path (delete, then recreate) stays open for damaged files.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from app.metadata.metadata_schema import DEFAULT_SCHEMA_ID
from app.metadata.metadata_schema_store import (
    SchemaInvalid,
    SchemaNotFound,
    SchemaStore,
)
from app.metadata_schema_profiles import builtin_schema


@pytest.fixture()
def store(tmp_path: Path) -> SchemaStore:
    return SchemaStore(tmp_path)


def _copy_builtin(store: SchemaStore, name: str) -> str:
    """Save a duplicate of the built-in default as a new saved schema; return its id."""
    saved = store.save(builtin_schema(DEFAULT_SCHEMA_ID).model_copy(update={"id": "", "name": name}))
    return str(saved.id)


def _damage(store: SchemaStore, schema_id: str, content: str) -> None:
    (store.dir / f"{schema_id}.json").write_text(content, encoding="utf-8")


def test_missing_schema_is_not_found(store: SchemaStore) -> None:
    with pytest.raises(SchemaNotFound):
        store.get("no-such-schema")


def test_invalid_id_shape_is_not_found(store: SchemaStore) -> None:
    with pytest.raises(SchemaNotFound):
        store.get("BAD ID!")


def test_round_trip_of_a_saved_duplicate(store: SchemaStore) -> None:
    schema_id = _copy_builtin(store, "Round Trip")
    loaded = store.get(schema_id)
    assert loaded.id == schema_id
    assert loaded.name == "Round Trip"


def test_broken_json_file_is_invalid_not_missing(store: SchemaStore) -> None:
    schema_id = _copy_builtin(store, "Broken JSON")
    _damage(store, schema_id, "{ not json")
    with pytest.raises(SchemaInvalid) as excinfo:
        store.get(schema_id)
    assert schema_id in str(excinfo.value)


def test_non_object_json_is_invalid(store: SchemaStore) -> None:
    schema_id = _copy_builtin(store, "List File")
    _damage(store, schema_id, "[1, 2, 3]")
    with pytest.raises(SchemaInvalid):
        store.get(schema_id)


def test_valid_json_but_invalid_schema_is_invalid(store: SchemaStore) -> None:
    schema_id = _copy_builtin(store, "Bad Contract")
    # Well-formed JSON that does not meet the schema contract (empty name,
    # missing groups): the file exists, so this is "invalid", never "missing".
    _damage(store, schema_id, json.dumps({"name": ""}))
    with pytest.raises(SchemaInvalid):
        store.get(schema_id)


def test_list_skips_damaged_files_without_hiding_others(store: SchemaStore) -> None:
    good_id = _copy_builtin(store, "Good Schema")
    damaged_id = _copy_builtin(store, "Damaged Schema")
    _damage(store, damaged_id, "{ broken")
    listed = {item["id"] for item in store.list()}
    assert good_id in listed
    assert damaged_id not in listed


def test_replacing_a_damaged_schema_reports_invalid(store: SchemaStore) -> None:
    schema_id = _copy_builtin(store, "Replace Me")
    _damage(store, schema_id, "{ broken")
    with pytest.raises(SchemaInvalid):
        store.save(
            builtin_schema(DEFAULT_SCHEMA_ID).model_copy(update={"id": "", "name": "Fresh"}),
            schema_id,
        )


def test_damaged_schema_can_be_deleted_then_recreated(store: SchemaStore) -> None:
    schema_id = _copy_builtin(store, "Repair Me")
    _damage(store, schema_id, "{ broken")
    # Delete does not read the file, so the repair path stays open even for
    # damaged content; recreating under the same name reclaims the freed id.
    store.delete(schema_id)
    recreated = store.save(
        builtin_schema(DEFAULT_SCHEMA_ID).model_copy(update={"id": "", "name": "Repair Me"})
    )
    assert recreated.id == schema_id
    assert store.get(schema_id).name == "Repair Me"