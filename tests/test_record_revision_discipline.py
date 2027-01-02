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

"""Revision discipline for undo, voice projection and topology repair (cELF remediation R03).

Why: bulk undo restored whole checkpoint snapshots verbatim, so a Record could go
back to a revision number that already identified different content, and a later
edit could reuse that number. Voice projection mutated span dictionaries before
checking eligibility, so mixed-voice records gained resolved names without a
committed revision or a counted change. Topology repairs moved Record-to-SourceUnit
bindings without advancing the revision that evidence pins are bound to.
How: each path is exercised with a live build in a temporary repository, or with
the pure restructure helpers on synthetic units.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

try:
    import chromadb  # type: ignore  # noqa
except ModuleNotFoundError:
    sys.modules['chromadb'] = types.SimpleNamespace()
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'api'))
from app.config import APP_VERSION
from app.corpus import corpus_builder as cb
from app.corpus.corpus_record_restructure import (
    reconcile_recoverable_source_unit_references,
)


def _install(tmp_path: Path, *, media_kind: str = "pdf", speakers: dict[str, str] | None = None):
    """Create a two-record build in the state a live, editable build occupies."""
    repo = cb.PdfCorpusRepository(tmp_path / 'repo')
    asset = {
        'asset_id': 'a', 'sha256': 'x', 'filename': 'x.pdf', 'page_count': 1, 'block_count': 3,
        'ocr_pages': 0, 'warnings': [], 'metadata': {}, 'pages': [],
        **({'media_kind': media_kind} if media_kind else {}),
    }
    cb._json_write(repo.asset_meta_path('a'), asset)
    blocks = [
        {'block_id': 'b1', 'page': 1, 'bbox': [0, 0, 1, 1], 'type': 'paragraph', 'text': 'First sentence.',
         'extraction_method': 'native', 'confidence': 1.0},
        {'block_id': 'b2', 'page': 1, 'bbox': [0, 0, 1, 1], 'type': 'paragraph', 'text': 'Second sentence.',
         'extraction_method': 'native', 'confidence': 1.0},
        {'block_id': 'b3', 'page': 1, 'bbox': [0, 0, 1, 1], 'type': 'paragraph', 'text': 'Third sentence.',
         'extraction_method': 'native', 'confidence': 1.0},
    ]
    for block in blocks:
        if speakers:
            block['speaker'] = speakers.get(block['block_id'], '')
    with repo.asset_blocks_path('a').open('w', encoding='utf-8') as h:
        for block in blocks:
            h.write(json.dumps(block) + '\n')
    build = repo.create_build({
        'asset_id': 'a', 'source_sha256': 'x', 'source_filename': 'x.pdf', 'source_page_count': 1,
        'source_block_count': 3, 'schema_version': cb.SCHEMA_VERSION, 'profile_id': cb.PROFILE_VERSION,
        'profile_version': 1, 'app_version': APP_VERSION, 'provider': 'ollama', 'model': 'test',
        'request': {}, 'warnings': [],
    })
    build.update(status='running', stage='enriching', record_count=2)
    repo.save_build(build)
    rows = [
        {'record_id': 'r1', 'record_revision': 1, 'text': 'First sentence.', 'text_length': 16,
         'source_asset_id': 'a', 'source_block_ids': ['b1'],
         'source_spans': [{'block_id': 'b1', 'page': 1, **({'speaker': speakers['b1']} if speakers else {})}],
         'metadata_field_status': {}, 'metadata_stage_status': {}, 'review_disposition': 'pending',
         'accepted': False, 'rejected': False, 'needs_review': False},
        {'record_id': 'r2', 'record_revision': 1, 'text': 'Second sentence.', 'text_length': 17,
         'source_asset_id': 'a', 'source_block_ids': ['b2', 'b3'],
         'source_spans': [
             {'block_id': 'b2', 'page': 1, **({'speaker': speakers['b2']} if speakers else {})},
             {'block_id': 'b3', 'page': 1, **({'speaker': speakers['b3']} if speakers else {})},
         ],
         'metadata_field_status': {}, 'metadata_stage_status': {}, 'review_disposition': 'pending',
         'accepted': False, 'rejected': False, 'needs_review': False},
    ]
    repo.save_records(build['build_id'], rows)
    return repo, build


# --- Bulk undo must never hand back a revision number that already identified
# --- different content -------------------------------------------------------


def test_bulk_undo_allocates_a_fresh_revision_instead_of_reusing_one(tmp_path) -> None:
    """Undo after intervening edits keeps revision numbers strictly increasing.

    Baseline defect: the bulk undo restored the pre-action snapshot verbatim, so
    the record fell back to revision 1 and the next edit reused revision 2 — a
    number that had already identified the post-action state.
    """
    repo, build = _install(tmp_path)
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    build_id = build['build_id']

    manager.bulk_disposition(build_id, 'rejected')
    assert repo.get_record(build_id, 'r1')['record_revision'] == 2
    manager.patch_record_text(build_id, 'r1', 'First sentence, corrected.', expected_revision=2)
    assert repo.get_record(build_id, 'r1')['record_revision'] == 3

    # First undo reverses the text edit (single-record path).
    manager.undo_last_review_edit(build_id)
    assert repo.get_record(build_id, 'r1')['record_revision'] == 4

    # Second undo reverses the bulk action. Its snapshot carried revision 1, but
    # revisions 1-3 already identified other content. Undo is a new state.
    manager.undo_last_review_edit(build_id)
    restored = repo.get_record(build_id, 'r1')
    assert restored['review_disposition'] == 'pending'
    assert restored['record_revision'] == 5

    # A later edit therefore cannot reuse a number already assigned.
    manager.patch_record_text(build_id, 'r1', 'Another correction.', expected_revision=5)
    assert repo.get_record(build_id, 'r1')['record_revision'] == 6


def test_bulk_undo_of_identical_content_is_a_true_no_op(tmp_path) -> None:
    """Undoing a snapshot that matches the live rows creates no phantom revision."""
    repo, build = _install(tmp_path)
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    build_id = build['build_id']
    current = repo.load_records(build_id)
    # Craft a checkpoint whose snapshot equals the live state: the undo has
    # nothing to restore, so no revision may move.
    repo.save_checkpoint(build_id, 'review_history', {
        'undo': [{'action': 'bulk_pending', 'selected_record_id': '', 'created_at': '2027-01-01T00:00:00Z',
                  'records': json.loads(json.dumps(current)), 'source_units': []}],
        'redo': [],
    })
    manager.undo_last_review_edit(build_id)
    after = repo.load_records(build_id)
    assert [record['record_revision'] for record in after] == [record['record_revision'] for record in current]
    assert [record['text'] for record in after] == [record['text'] for record in current]


# --- Voice projection must not touch records it will not commit ---------------


def test_voice_projection_never_edits_ineligible_records(tmp_path) -> None:
    """A mixed-voice record keeps its spans, revision and count untouched.

    Baseline defect (probe P18): the projection wrote resolved speaker names onto
    every scanned span before deciding eligibility, so a mixed-voice record gained
    a name at an unchanged revision with a zero changed count.
    """
    repo, build = _install(
        tmp_path, media_kind='audio',
        speakers={'b1': 'v1', 'b2': 'v1', 'b3': 'v2'},
    )
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    build_id = build['build_id']

    result = manager.update_voice_assignments('a', {'v1': 'Alice', 'v2': 'Victor'})

    single = repo.get_record(build_id, 'r1')
    mixed = repo.get_record(build_id, 'r2')
    # The single-voice record commits a counted, versioned change.
    assert result['records_updated'] == 1
    assert single['record_revision'] == 2
    assert all(span.get('resolved_speaker') == 'Alice' for span in single['source_spans'])
    # The mixed-voice record is left entirely untouched.
    assert mixed['record_revision'] == 1
    assert all('resolved_speaker' not in span for span in mixed['source_spans'])


# --- Topology repair must advance the revision when membership moves ----------


def _unit(unit_id: str, text: str, *, active: bool, parents: list[str] | None = None) -> dict:
    return {
        'source_unit_id': unit_id, 'unit_id': unit_id, 'block_id': unit_id,
        'source_block_ids': [unit_id], 'source_document_id': 'a', 'text': text,
        'parent_unit_ids': list(parents or []), 'consumed_ranges': [], 'active': active,
    }


def test_topology_repair_advances_the_revision_when_bindings_move() -> None:
    """Moving a record onto proven equivalent units invalidates its old pins."""
    units = [
        _unit('u1', 'Original text.', active=False),
        _unit('u2', 'Original text.', active=True, parents=['u1']),
    ]
    records = [{
        'record_id': 'r1', 'record_revision': 3, 'text': 'Original text.',
        'source_extracted_text': 'Original text.', 'source_unit_ids': ['u1'],
    }]
    changed = reconcile_recoverable_source_unit_references(
        records, units, transaction_id='txn-1',
    )
    assert changed == 1
    assert records[0]['source_unit_ids'] == ['u2']
    # A binding that moves changes what the record's locators resolve to, even
    # when the text is preserved: the revision must advance.
    assert records[0]['record_revision'] == 4
    history = records[0]['source_topology_reconciliation_history']
    assert history and history[-1]['prior_source_unit_ids'] == ['u1']


def test_topology_repair_without_a_move_keeps_the_revision() -> None:
    """Positive control: an already-correct binding is not re-versioned."""
    units = [
        _unit('u1', 'Original text.', active=True),
    ]
    records = [{
        'record_id': 'r1', 'record_revision': 3, 'text': 'Original text.',
        'source_extracted_text': 'Original text.', 'source_unit_ids': ['u1'],
    }]
    changed = reconcile_recoverable_source_unit_references(
        records, units, transaction_id='txn-1',
    )
    assert changed == 0
    assert records[0]['source_unit_ids'] == ['u1']
    assert records[0]['record_revision'] == 3