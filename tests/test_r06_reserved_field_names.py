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

"""Reserved-name registry for Record keys a custom field may never shadow (remediation R06).

Why: audit finding R06 (probes P12-P15) showed a custom metadata schema field named
``source_document_id`` could carry a human assertion that projection materialized over
the Record's real provenance key — the Record claimed document X while its spans still
named document D. ``source_unit_ids`` and ``field_assertions`` were accepted as custom
names too; a field named ``field_assertions`` overwrote the assertion store itself.
``record_revision`` was already rejected, but only by an ad-hoc schema list.

How: one registry (``field_assertions.RESERVED_RECORD_KEYS``) names every Record key
DerridAI's machinery owns — identity, source binding, provenance, revision, audit
history and assertion state. It is applied at schema field creation, member creation,
rename (a rename revalidates the whole field), configuration import (a raw-payload
scan rejects collisions before validation can truncate or mask them) and projection
(assertions over reserved keys are never materialized; the collision stays visible in
``field_assertion_errors``). Creation seams reject loudly before any mutation; the
projection seam refuses to write and records the anomaly, because projection also runs
over pre-remediation records that must stay readable. Errors name the record and field
only — assertion values can carry source text and are never echoed.
"""

from __future__ import annotations

import copy
import json

import pytest
from app.field_assertions import (
    _NON_ASSERTION_FIELDS,
    RESERVED_RECORD_KEYS,
    confirm_absence,
    confirm_assertion,
    create_deterministic_assertion,
    create_human_assertion,
    create_inherited_assertion,
    create_memory_assertion,
    create_model_assertion,
    create_nlp_assertion,
    create_unresolved_assertion,
    current_assertion,
    field_identity,
    get_assertions,
    is_reserved_field_name,
    migrate_record_assertions,
    project_record_assertions,
    repeatable_member_target_id,
    reset_fields_for_evaluation,
    validate_projection,
)
from app.metadata.metadata_schema import (
    MetadataSchema,
    SchemaField,
    SchemaGroup,
    SchemaImportError,
    SchemaMember,
    default_schema,
    export_schema,
    find_reserved_name_collisions,
    import_schema,
)
from pydantic import ValidationError

pytestmark = pytest.mark.unit

# The four names the remediation plan (T06) calls out explicitly.
T06_NAMES = ("record_revision", "source_document_id", "source_unit_ids", "field_assertions")

BOOKKEEPING_KEYS = (
    "field_assertions",
    "current_field_assertions",
    "field_assertion_errors",
    "metadata_field_status",
    "metadata_evidence",
)


def _source_bound_record() -> dict:
    """A Record whose identity/source keys must survive any shadowing attempt."""
    return {
        "record_id": "doc-00001-00001",
        "record_revision": 7,
        "source_document_id": "D",
        "source_unit_ids": ["u1"],
        "source_spans": [
            {"source_document_id": "D", "source_unit_id": "u1", "block_id": "doc-00001-b0001"}
        ],
        "text": "Some source text.",
    }


def _schema(*fields: SchemaField, groups: tuple[str, ...] = ("discourse",)) -> MetadataSchema:
    keys = list(dict.fromkeys([*groups, *(field.group for field in fields)]))
    return MetadataSchema(
        name="R06 test schema",
        groups=[SchemaGroup(key=key, label=key.title(), intro="Classify.") for key in keys],
        fields=list(fields),
    )


def _crafted_assertion(field_name: str, value: object) -> dict:
    """A hand-written assertion bucket entry of the shape pre-remediation data could hold."""
    return {
        "assertion_id": "assertion-crafted",
        "record_id": "doc-00001-00001",
        "field_id": f"legacy.{field_name}",
        "field_name": field_name,
        "value": value,
        "derivation_method": "human",
        "evaluation_status": "value_supported",
        "authority_status": "human_override",
        "value_status": "present",
    }


def _select_crafted(record: dict, field_name: str, value: object) -> None:
    record["field_assertions"] = {f"legacy.{field_name}": [_crafted_assertion(field_name, value)]}
    record["current_field_assertions"] = {f"legacy.{field_name}": "assertion-crafted"}


# ---- the registry itself ------------------------------------------------------------------------------------------

def test_registry_covers_the_four_audit_names_and_the_machinery_inventory() -> None:
    for name in T06_NAMES:
        assert is_reserved_field_name(name)
    # The registry is derived from the codebase's own "not scholarly metadata"
    # classification plus the assertion bookkeeping keys; pin the derivation so a
    # future edit to either inventory cannot silently drop reserved coverage.
    assert _NON_ASSERTION_FIELDS <= set(RESERVED_RECORD_KEYS)
    assert set(BOOKKEEPING_KEYS) <= set(RESERVED_RECORD_KEYS)


# ---- creation: schema fields and members ---------------------------------------------------------------------------

@pytest.mark.parametrize("protected", T06_NAMES)
def test_t06_named_rejections_at_field_creation(protected: str) -> None:
    with pytest.raises(ValidationError, match="cannot be a field name"):
        SchemaField(name=protected, label="Shadow")


@pytest.mark.parametrize("protected", sorted(RESERVED_RECORD_KEYS))
def test_every_reserved_name_is_rejected_as_a_field_name(protected: str) -> None:
    with pytest.raises(ValidationError) as exc:
        SchemaField(name=protected, label="Shadow")
    # The rejection must name the offending field so a reviewer can act on it.
    assert protected in str(exc.value)


@pytest.mark.parametrize("protected", T06_NAMES)
def test_reserved_names_are_rejected_as_member_names(protected: str) -> None:
    with pytest.raises(ValidationError, match="cannot be a member name"):
        SchemaMember(name=protected, label="Shadow")


def test_rename_to_a_reserved_name_is_rejected() -> None:
    # A rename revalidates the whole field; sending the previous field_id keeps
    # identity but may not move a field onto a protected name.
    with pytest.raises(ValidationError) as exc:
        SchemaField(field_id="field-stable-1", name="source_document_id", label="Renamed")
    assert "source_document_id" in str(exc.value)


# ---- configuration import -------------------------------------------------------------------------------------------

def test_import_rejects_a_crafted_schema_using_a_protected_name() -> None:
    exported = export_schema(default_schema())
    crafted = json.loads(json.dumps(exported))
    crafted["schema"]["fields"].append(
        {
            "field_id": "field-crafted",
            "name": "source_document_id",
            "label": "Shadow",
            "type": "text",
            "group": "discourse",
        }
    )
    # The file's checksum is now stale on purpose: the collision must be caught at
    # import, before the hash check or validation could mask or reorder it.
    with pytest.raises(SchemaImportError, match="source_document_id"):
        import_schema(crafted)


def test_import_collision_reporting_survives_other_validation_errors() -> None:
    # Generic validation diagnostics are shown truncated; the raw scan must still
    # name the reserved collision when the body carries several other defects.
    payload = {
        "derridai_metadata_schema": 3,
        "schema": {
            "fields": [
                *(
                    {
                        "field_id": f"field-bad-{index}",
                        "name": f"bad{index}",
                        "label": "X",
                        "type": "choice",
                        "group": "discourse",
                    }
                    for index in range(6)
                ),
                {
                    "field_id": "field-crafted",
                    "name": "field_assertions",
                    "label": "Shadow",
                    "type": "text",
                    "group": "discourse",
                },
            ],
            "groups": [{"key": "discourse", "label": "D", "intro": "i"}],
        },
    }
    with pytest.raises(SchemaImportError, match="field_assertions"):
        import_schema(payload)


def test_import_rejects_a_member_and_a_repeatable_group_key_using_a_protected_name() -> None:
    member_payload = {
        "derridai_metadata_schema": 3,
        "schema": {
            "fields": [
                {
                    "field_id": "field-rel",
                    "name": "relations",
                    "label": "Relations",
                    "type": "repeatable",
                    "group": "discourse",
                    "max_items": 4,
                    "members": [{"name": "source_unit_ids", "label": "Shadow"}],
                }
            ],
            "groups": [{"key": "discourse", "label": "D", "intro": "i"}],
        },
    }
    with pytest.raises(SchemaImportError, match="source_unit_ids"):
        import_schema(member_payload)
    # A short-lived format-3 repeatable group migrates its key into a field name.
    group_payload = {
        "derridai_metadata_schema": 3,
        "schema": {
            "fields": [],
            "groups": [
                {"key": "source_units", "label": "U", "intro": "i", "repeatable": True, "max_items": 4}
            ],
        },
    }
    with pytest.raises(SchemaImportError, match="source_units"):
        import_schema(group_payload)


def test_find_reserved_name_collisions_is_clean_for_a_valid_schema() -> None:
    assert find_reserved_name_collisions(export_schema(default_schema())["schema"]) == []


# ---- assertion creation --------------------------------------------------------------------------------------------

_CREATORS = {
    "human": lambda record: create_human_assertion(record, "source_document_id", "X"),
    "model": lambda record: create_model_assertion(record, "source_document_id", "X"),
    "deterministic": lambda record: create_deterministic_assertion(
        record, "source_document_id", "X", method="test"
    ),
    "inherited": lambda record: create_inherited_assertion(record, "source_document_id", "X"),
    "nlp": lambda record: create_nlp_assertion(
        record, "source_document_id", "X", reason="test", evidence=[]
    ),
    "memory": lambda record: create_memory_assertion(
        record, "source_document_id", "X", confidence=0.5, reason="test", evidence=[]
    ),
    "unresolved": lambda record: create_unresolved_assertion(
        record, "source_document_id", method="test", reason="test"
    ),
    "confirm_absence": lambda record: confirm_absence(record, "source_document_id"),
}


@pytest.mark.parametrize("creator", sorted(_CREATORS))
def test_assertion_creation_rejects_reserved_field_names(creator: str) -> None:
    record = _source_bound_record()
    before = copy.deepcopy(record)
    with pytest.raises(ValueError, match="source_document_id"):
        _CREATORS[creator](record)
    # Rejected before mutation: no bucket, no selection, no touched keys.
    assert record == before


def test_reset_fields_rejects_reserved_names_before_mutating() -> None:
    record = _source_bound_record()
    before = copy.deepcopy(record)
    with pytest.raises(ValueError, match="source_unit_ids"):
        reset_fields_for_evaluation(record, ["speaker", "source_unit_ids"])
    assert record == before


# ---- projection ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("protected", T06_NAMES)
def test_projection_never_writes_a_reserved_key(protected: str) -> None:
    record = _source_bound_record()
    real = dict(record)
    _select_crafted(record, protected, "CLOBBER")
    project_record_assertions(record)
    # The real Record key keeps its value; the spans keep pointing at document D.
    for key in ("record_id", "record_revision", "source_document_id", "source_unit_ids"):
        assert record[key] == real[key]
    assert isinstance(record["field_assertions"], dict)
    assert record["source_spans"] == real["source_spans"]
    # The collision stays visible, naming record and field but never the value.
    errors = record.get("field_assertion_errors") or []
    assert any(protected in str(item) for item in errors)
    assert not any("CLOBBER" in str(item) for item in errors)
    assert any("reserved Record key" in item for item in validate_projection(record))
    assert protected not in (record.get("metadata_field_status") or {})


def test_no_parent_span_divergence_from_a_shadowing_field() -> None:
    # The full P13 attempt: a legitimate-looking creation first, then the
    # pre-remediation hand-crafted bucket. Neither may re-origin the Record.
    record = _source_bound_record()
    with pytest.raises(ValueError):
        create_human_assertion(record, "source_document_id", "X")
    _select_crafted(record, "source_document_id", "X")
    project_record_assertions(record)
    assert record["source_document_id"] == "D"
    assert all(span["source_document_id"] == "D" for span in record["source_spans"])
    assert record["source_unit_ids"] == ["u1"]
    assert record.get("field_assertion_errors")


def test_projection_skips_a_repeatable_container_named_with_a_reserved_key() -> None:
    record = _source_bound_record()
    record["source_units"] = ["real-unit"]
    record["field_assertions"] = {
        "repeatable:crafted": [
            {
                "assertion_id": "assertion-member",
                "record_id": "doc-00001-00001",
                "field_id": "repeatable:crafted",
                "field_name": "source_units",
                "container_field_id": "field-relations",
                "instance_id": "inst-1",
                "member_field_id": "member-speaker",
                "member_name": "speaker",
                "value": "Someone",
                "derivation_method": "model",
                "evaluation_status": "value_supported",
                "value_status": "present",
            }
        ]
    }
    record["current_field_assertions"] = {"repeatable:crafted": "assertion-member"}
    project_record_assertions(record)
    assert record["source_units"] == ["real-unit"]
    assert any("source_units" in str(item) for item in record.get("field_assertion_errors") or [])


# ---- stable identity through a legitimate rename -------------------------------------------------------------------

def test_legitimate_rename_preserves_field_identity_and_history() -> None:
    schema_v1 = _schema(
        SchemaField(field_id="field-stable-1", name="region_focus", label="Region focus", type="text")
    )
    record = _source_bound_record()
    first = create_model_assertion(record, "region_focus", "A", schema=schema_v1, model="m")
    second = create_model_assertion(record, "region_focus", "B", schema=schema_v1, model="m")
    assert [item.assertion_id for item in get_assertions(record, "field-stable-1")] == [
        first.assertion_id,
        second.assertion_id,
    ]

    # A deliberate rename retains identity by sending the previous field_id.
    schema_v2 = _schema(
        SchemaField(field_id="field-stable-1", name="region_focus_v2", label="Region focus v2", type="text")
    )
    assert schema_v2.field_id("region_focus_v2") == "field-stable-1"
    assert field_identity("region_focus_v2", schema_v2) == "field-stable-1"

    migrate_record_assertions(record, schema_v2)
    # The history and the selection survive under the stable identity, and the
    # rename mints no phantom assertion for the new label.
    assert [item.assertion_id for item in get_assertions(record, "field-stable-1")] == [
        first.assertion_id,
        second.assertion_id,
    ]
    current = current_assertion(record, "field-stable-1")
    assert current is not None and current.assertion_id == second.assertion_id
    assert "region_focus_v2" not in record
    project_record_assertions(record)
    # The Record still materializes under the assertion's own name; identity,
    # not the label, is what bridges the rename across builds.
    assert record["region_focus"] == "B"


def test_repeatable_field_histories_are_stable_through_rename() -> None:
    members = [
        SchemaMember(field_id="member-speaker", name="quoted_speaker", label="Quoted speaker"),
        SchemaMember(field_id="member-addressee", name="quoted_addressee", label="Quoted addressee"),
    ]
    schema_v1 = _schema(
        SchemaField(
            field_id="field-relations",
            name="relations",
            label="Relations",
            type="repeatable",
            group="quotation",
            max_items=4,
            members=members,
        ),
        groups=("discourse", "quotation"),
    )

    def target(instance_id: str, member_field_id: str) -> str:
        return repeatable_member_target_id("field-relations", instance_id, member_field_id)

    record = _source_bound_record()
    create_model_assertion(
        record,
        "relations",
        [
            {"instance_id": "inst-1", "quoted_speaker": "A", "quoted_addressee": "B"},
            {"instance_id": "inst-2", "quoted_speaker": "C", "quoted_addressee": None},
        ],
        schema=schema_v1,
        model="m",
    )
    assert all(len(get_assertions(record, target(instance, member))) == 1
               for instance in ("inst-1", "inst-2")
               for member in ("member-speaker", "member-addressee"))

    # One edited instance: only its member target grows a superseding assertion.
    create_model_assertion(
        record,
        "relations",
        [
            {"instance_id": "inst-1", "quoted_speaker": "A2", "quoted_addressee": "B"},
            {"instance_id": "inst-2", "quoted_speaker": "C", "quoted_addressee": None},
        ],
        schema=schema_v1,
        model="m",
    )
    edited = get_assertions(record, target("inst-1", "member-speaker"))
    assert len(edited) == 2 and edited[-1].supersedes_assertion_id == edited[0].assertion_id
    assert edited[-1].value == "A2"
    assert len(get_assertions(record, target("inst-1", "member-addressee"))) == 1
    assert len(get_assertions(record, target("inst-2", "member-speaker"))) == 1

    # Rename the container (and only the container label): every member target
    # is a pure function of stable field ids, so identities do not move.
    schema_v2 = _schema(
        SchemaField(
            field_id="field-relations",
            name="relations_v2",
            label="Relations v2",
            type="repeatable",
            group="quotation",
            max_items=4,
            members=members,
        ),
        groups=("discourse", "quotation"),
    )
    assert field_identity("relations_v2", schema_v2) == "field-relations"
    assert repeatable_member_target_id("field-relations", "inst-1", "member-speaker") == target(
        "inst-1", "member-speaker"
    )
    migrate_record_assertions(record, schema_v2)
    assert len(get_assertions(record, target("inst-1", "member-speaker"))) == 2
    assert len(get_assertions(record, target("inst-2", "member-speaker"))) == 1

    # A human removal through the new name records confirmed absence on the
    # removed instances instead of renumbering rows silently.
    create_human_assertion(
        record,
        "relations_v2",
        [{"instance_id": "inst-1", "quoted_speaker": "A2", "quoted_addressee": "B"}],
        schema=schema_v2,
        actor="reviewer",
    )
    removed = get_assertions(record, target("inst-2", "member-speaker"))
    assert len(removed) == 2
    assert removed[-1].value_status == "confirmed_absent"
    assert removed[-1].derivation_method == "human"
    assert removed[-1].supersedes_assertion_id == removed[0].assertion_id
    # The retained instance's member value did not change, but its authority
    # did (model proposal -> human confirmation): that promotion is a new
    # superseding assertion, never a silent rewrite of the old one.
    retained = get_assertions(record, target("inst-1", "member-speaker"))
    assert len(retained) == 3
    assert retained[-1].value == "A2"
    assert retained[-1].derivation_method == "human"
    assert retained[-1].supersedes_assertion_id == retained[1].assertion_id


# ---- cross-module consistency and inventory -------------------------------------------------------------------------

def test_store_write_guards_are_within_the_registry() -> None:
    # The store write path (a separate remediation workstream) protects Record
    # keys with its own guard sets; they must name the same protected keys.
    from app.chroma_writes import STORE_PATCH_IMMUTABLE_KEYS, STORE_WRITE_MANAGED_KEYS

    assert STORE_PATCH_IMMUTABLE_KEYS <= set(RESERVED_RECORD_KEYS)
    assert STORE_WRITE_MANAGED_KEYS <= set(RESERVED_RECORD_KEYS)


def test_builtin_schemas_have_no_reserved_name_collisions() -> None:
    # Inventory: every built-in schema currently shipped must be free of reserved
    # names, so applying the registry cannot break a built-in profile.
    from app.metadata_schema_profiles import builtin_schemas

    schemas = [default_schema(), *builtin_schemas()]
    assert schemas
    for schema in schemas:
        assert find_reserved_name_collisions(export_schema(schema)["schema"]) == []


def test_confirm_assertion_keeps_working_for_legitimate_fields() -> None:
    # Positive control: the creation guards must not touch legitimate flow.
    schema = _schema(
        SchemaField(field_id="field-speaker", name="speaker", label="Speaker", type="text")
    )
    record = _source_bound_record()
    proposed = create_model_assertion(record, "speaker", "Derrida", schema=schema, model="m")
    confirmed = confirm_assertion(record, proposed, actor="reviewer")
    assert confirmed.authority_status == "human_confirmed"
    assert confirmed.supersedes_assertion_id == proposed.assertion_id
    project_record_assertions(record)
    assert record["speaker"] == "Derrida"