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

"""Central, hard metadata constraints.

Why: some field combinations are impossible (front matter cannot be primary text).
The rule lives in one function, apply_metadata_constraints, so single-record edits,
bulk edits, and automatic enrichment all enforce it identically.
How: passes minimal record dicts to the function and inspects the result.
"""

import sys
import types
from pathlib import Path

try:
    import chromadb  # type: ignore  # noqa: F401
except ModuleNotFoundError:
    sys.modules['chromadb']=types.SimpleNamespace()

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'api'))
from app.corpus import corpus_builder as cb
from app.field_assertions import (
    create_deterministic_assertion,
    current_assertion_by_name,
    reopen_assertion,
)


def test_metadata_constraints_are_central_and_hard():
    """Non-primary regions force primary_text=False; main_text defaults it to True.

    What: for front_matter, back_matter, bibliography, index and paratext, a record
    marked primary_text=True is corrected to False, the change is reported, and its
    status records method "region_type_consistency". A main_text record with
    primary_text=False is set to True.
    Why: this keeps apparatus (bibliography, index, paratext) out of the primary corpus.
    """
    for region in ['front_matter','back_matter','bibliography','index','paratext']:
        record={'region_type':region,'primary_text':True,'metadata_field_status':{}}
        changed=cb.apply_metadata_constraints(record)
        assert record['primary_text'] is False
        assert changed and changed[0]['field']=='primary_text'
        assert record['metadata_field_status']['primary_text']['method']=='region_type_consistency'
    record={'region_type':'main_text','primary_text':False,'metadata_field_status':{}}
    cb.apply_metadata_constraints(record)
    assert record['primary_text'] is True


def test_open_deterministic_llm_disagreement_is_not_silently_resolved():
    """A reopened primary_text disagreement survives constraint application.

    The enrichment pass reopens the assertion with reason_code
    "deterministic_llm_disagreement"; the weak-disagreement reason text does
    not contain the word "disagreement", so the canonical marker must drive
    the stand-down. The constraint reports no change (a record-level write
    would be reverted by the projection), keeps the disputed assertion, and
    leaves the disagreement open for review.
    """
    record={'record_id':'r-dispute','region_type':'front_matter','primary_text':True,'discourse_role':'paratext','metadata_field_status':{}}
    base=create_deterministic_assertion(record,'primary_text',True,method='region_type_consistency',reason='main_text is deterministically suggested as primary text unless a reviewer overrides it.')
    disputed=reopen_assertion(record,base,reason='Deterministic inference suggests True; semantic LLM check suggests False at 95% confidence. Review both candidates.',legacy_metadata={'reason_code':'deterministic_llm_disagreement'})
    changes=cb.apply_metadata_constraints(record)
    assert changes==[]
    assert record['primary_text'] is True
    survivor=current_assertion_by_name(record,'primary_text')
    assert survivor is not None
    assert survivor.assertion_id==disputed.assertion_id
    assert survivor.legacy_metadata.get('reason_code')=='deterministic_llm_disagreement'
    assert record['metadata_field_status']['primary_text']['reason_code']=='deterministic_llm_disagreement'


def test_strong_structural_primary_is_not_overwritten_by_region_constraint():
    """Reviewer-owned document structure outranks the region-based default.

    A layout-rule assertion selecting primary_text=True keeps its value even
    though the region says front_matter: no phantom change is reported (the
    projection would restore the structural value anyway) and the structural
    assertion is left untouched for the reviewer to reconcile.
    """
    record={'record_id':'r-structure','region_type':'front_matter','primary_text':True,'discourse_role':'paratext','metadata_field_status':{}}
    create_deterministic_assertion(record,'primary_text',True,method='document_layout_rule',reason='Reviewer-defined document structure requires True.')
    changes=cb.apply_metadata_constraints(record)
    assert changes==[]
    assert record['primary_text'] is True
    survivor=current_assertion_by_name(record,'primary_text')
    assert survivor is not None
    assert survivor.method=='document_layout_rule'



