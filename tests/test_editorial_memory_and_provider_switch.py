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

"""Apparatus constraints, editorial memory, and provider switching.

Why: three behaviors keep long builds correct: apparatus regions imply certain
metadata, only reviewer-confirmed values may teach the model, and switching LLM
provider mid-build must never persist secrets.
How: `make_build` creates a running build (optionally with records) on a
temporary repository.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

try:
    import chromadb  # type: ignore  # noqa: F401
except ModuleNotFoundError:
    sys.modules["chromadb"] = types.SimpleNamespace()

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'api'))
from app.config import APP_VERSION
from app.corpus import corpus_builder as cb


def make_build(tmp_path:Path, rows:list[dict]|None=None):
    """Create a temp repository and running "enriching" build, saving any given records.

    Missing record_id/text/metadata_field_status fields are filled with defaults.
    """
    repo=cb.PdfCorpusRepository(tmp_path/'repo')
    build=repo.create_build({
        'asset_id':'a','source_sha256':'x','source_filename':'x.pdf','source_page_count':1,
        'source_block_count':len(rows or []),'schema_version':cb.SCHEMA_VERSION,'profile_id':cb.PROFILE_VERSION,
        'profile_version':11,'app_version':APP_VERSION,'provider':'ollama','model':'old-model',
        'request':{'provider':'ollama','model':'old-model','provider_profile_id':'old','enrichment_mode':'fast'},
        'manifest':{'title':'Book','document_author':'Jacques Derrida'},
    })
    build['status']='running';build['stage']='enriching';repo.save_build(build)
    if rows is not None:
        for i,row in enumerate(rows,1):
            row.setdefault('record_id',f'r{i}')
            row.setdefault('text',f'record {i}')
            row.setdefault('metadata_field_status',{})
        repo.save_records(build['build_id'],rows)
    return repo,build






def test_deterministic_constraints_include_discourse_role_for_apparatus():
    """Bibliography and front matter force primary_text=False and a matching role.

    Bibliography -> discourse_role "bibliographic"; front_matter -> "paratext". Both
    changes are reported (primary_text and discourse_role) for the review trail.
    """
    bibliography={'region_type':'bibliography','primary_text':True,'discourse_role':'analysis','metadata_field_status':{}}
    changes=cb.apply_metadata_constraints(bibliography)
    assert bibliography['primary_text'] is False
    assert bibliography['discourse_role']=='bibliographic'
    assert {item['field'] for item in changes}=={'primary_text','discourse_role'}
    front={'region_type':'front_matter','metadata_field_status':{}}
    cb.apply_metadata_constraints(front)
    assert front['primary_text'] is False
    assert front['discourse_role']=='paratext'


def test_editorial_memory_retrieves_only_human_confirmed_examples(tmp_path:Path):
    """Few-shot memory uses only human-confirmed or human-overridden values.

    Setup: r1 confirmed and r2 overridden as "reported_position", r3 an unreviewed LLM
    guess ("analysis"), r4 the record being enriched.
    Expect: a convention for discourse_role = reported_position seen on 2 records, and
    examples drawn only from r1/r2.
    Why: LLM guesses must not train future LLM calls (no self-reinforcing errors).
    """
    rows=[
        {'record_id':'r1','text':'Derrida reports Heidegger argues that sovereignty precedes law.','discourse_role':'reported_position','metadata_field_status':{'discourse_role':{'status':'human_confirmed'}}},
        {'record_id':'r2','text':'Here Derrida reports another proposition held by Heidegger concerning sovereignty.','discourse_role':'reported_position','metadata_field_status':{'discourse_role':{'status':'human_override'}}},
        {'record_id':'r3','text':'The model guessed analysis here.','discourse_role':'analysis','metadata_field_status':{'discourse_role':{'status':'model_inferred'}}},
        {'record_id':'r4','text':'Heidegger is presented as holding a proposition concerning sovereignty and law.','metadata_field_status':{}},
    ]
    repo,build=make_build(tmp_path,rows)
    manager=cb.PdfCorpusBuildManager(repo,max_workers=1)
    memory=manager._editorial_memory(build['build_id'],rows[3],exclude_record_id='r4')
    assert memory['conventions']['discourse_role']['value']=='reported_position'
    assert memory['conventions']['discourse_role']['confirmed_records']==2
    examples=memory['examples']['discourse_role']
    assert {item['record_id'] for item in examples}<={'r1','r2'}
    assert examples and examples[0]['value']=='reported_position'
    assert 'discourse_role' not in (memory.get('pass_learning') or {}).get('prior_pass', {}).get('inferred_conventions', {})


def test_record_write_tokens_count_committed_payload_writes(tmp_path:Path):
    """Every committed record write raises its token; unchanged records keep theirs.

    Why: the pass-learning fingerprint memo needs a change signal cheaper than
    the fingerprint itself. The token rises on any committed payload write, so
    an equal token proves a Record was not written and its cached fingerprint
    may be reused; a changed one forces exactly that Record to recompute.
    """
    rows=[
        {'record_id':'r1','text':'One.'},
        {'record_id':'r2','text':'Two.'},
    ]
    repo,build=make_build(tmp_path,rows)
    build_id=build['build_id']
    assert repo.record_write_tokens(build_id)=={'r1':1,'r2':1}

    def touch_second(records):
        records[1]['text']='Two, revised.'

    repo.reconcile_records(build_id,touch_second,record_ids=['r1','r2'])
    assert repo.record_write_tokens(build_id)=={'r1':1,'r2':2}

    # A reconciliation that changes nothing commits nothing.
    repo.reconcile_records(build_id,lambda records:None,record_ids=['r1','r2'])
    assert repo.record_write_tokens(build_id)=={'r1':1,'r2':2}

    repo.save_records(build_id, rows)
    # Counters rise per committed write and never reset: r1 was written twice
    # (save, save), r2 three times (save, reconcile, save).
    assert repo.record_write_tokens(build_id)=={'r1':2,'r2':3}


def test_editorial_memory_reuses_fingerprints_across_tasks(tmp_path:Path,monkeypatch):
    """Unchanged Records are not re-fingerprinted for every enrichment task.

    Each task folds the whole build minus itself; before the memo every task
    re-serialized every Record for its fingerprint, quadratic across the build.
    """
    from app import enrichment_cycles as ec

    rows=[
        {
            'record_id':f'r{i}',
            'text':f'Passage {i} about presence.',
            'discourse_role':'analysis',
            'metadata_field_status':{
                'discourse_role':{'status':'model_inferred','method':'llm','confidence':0.8},
            },
        }
        for i in range(1,6)
    ]
    repo,build=make_build(tmp_path,rows)
    build_id=build['build_id']
    manager=cb.PdfCorpusBuildManager(repo,max_workers=1)

    computed:list[str]=[]
    original=ec.pass_learning_record_fingerprint

    def counting(record):
        computed.append(str(record.get('record_id')))
        return original(record)

    monkeypatch.setattr(ec,'pass_learning_record_fingerprint',counting)

    # Task 1 excludes r1: it fingerprints r2..r5 once.
    manager._editorial_memory(build_id,rows[0],exclude_record_id='r1')
    assert computed==['r2','r3','r4','r5']
    computed.clear()

    # Task 2 excludes r2: only r1, never fingerprinted before, recomputes.
    manager._editorial_memory(build_id,rows[1],exclude_record_id='r2')
    assert computed==['r1']
    computed.clear()

    # Task 3 excludes r3: every Record is memoized; nothing recomputes.
    manager._editorial_memory(build_id,rows[2],exclude_record_id='r3')
    assert computed==[]
    computed.clear()

    # A committed write recomputes exactly the written Record.
    def touch_third(records):
        records[0]['stance']='critical'  # record_ids=['r3'] loads only r3

    repo.reconcile_records(build_id,touch_third,record_ids=['r3'])
    manager._editorial_memory(build_id,rows[3],exclude_record_id='r4')
    assert computed==['r3']


def test_editorial_memory_recomputes_when_a_write_lands_between_token_snapshots(tmp_path:Path,monkeypatch):
    """A committed write during the Rows load voids that Record's memo reuse.

    The caller brackets the load with two snapshots of the write counters. A
    Record whose counter moved inside the window has ambiguous content, so its
    fingerprint is recomputed from the loaded row and nothing new is stored:
    the pre-write memo entry survives untouched and is never served for newer
    content. A single pre-load snapshot could not tell the difference — the
    stale entry would validate against the freshly loaded row.
    """
    from app import enrichment_cycles as ec

    rows=[
        {
            'record_id':f'r{i}',
            'text':f'Passage {i} about presence.',
            'discourse_role':'analysis',
            'metadata_field_status':{
                'discourse_role':{'status':'model_inferred','method':'llm','confidence':0.8},
            },
        }
        for i in range(1,4)
    ]
    repo,build=make_build(tmp_path,rows)
    build_id=build['build_id']
    manager=cb.PdfCorpusBuildManager(repo,max_workers=1)

    computed:list[str]=[]
    original=ec.pass_learning_record_fingerprint

    def counting(record):
        computed.append(str(record.get('record_id')))
        return original(record)

    monkeypatch.setattr(ec,'pass_learning_record_fingerprint',counting)

    # Task 1 excludes r1: it memoizes r2 and r3 at their first-write tokens.
    manager._editorial_memory(build_id,rows[0],exclude_record_id='r1')
    assert computed==['r2','r3']
    computed.clear()

    # Task 2's load is interrupted by a committed write to r3: the first
    # snapshot saw r3 at token 1, the second sees token 2.
    real_load=repo.load_records
    raced={'done':False}

    def load_with_race(build):
        if not raced['done']:
            raced['done']=True
            current=real_load(build)
            revised=[dict(row) for row in current if row.get('record_id')=='r3']
            revised[0]['discourse_role']='critical'
            repo.save_records(build_id,revised)
        return real_load(build)

    monkeypatch.setattr(repo,'load_records',load_with_race)
    manager._editorial_memory(build_id,rows[1],exclude_record_id='r2')
    # r1 is memo-hit; r3 moved inside the window, so it recomputes from the
    # loaded (revised) row instead of reusing the pre-write fingerprint.
    assert computed==['r3']
    computed.clear()

    # The stale pre-write entry was not overwritten and is not served again:
    # a stable follow-up task sees r3 at token 2 on both snapshots, misses
    # the token-1 entry, recomputes once, and stores the new fingerprint.
    monkeypatch.setattr(repo,'load_records',real_load)
    manager._editorial_memory(build_id,rows[0],exclude_record_id='r1')
    assert computed==['r3']


def test_editorial_memory_field_filter_limits_precedents_to_scheduled_fields(tmp_path:Path):
    rows=[
        {
            'record_id':'r1',
            'text':'Derrida reports Heidegger on sovereignty.',
            'discourse_role':'reported_position',
            'position_holder':'Heidegger',
            'metadata_field_status':{
                'discourse_role':{'status':'human_confirmed'},
                'position_holder':{'status':'human_confirmed'},
            },
        },
        {
            'record_id':'r2',
            'text':'Heidegger is presented as holding a proposition.',
            'metadata_field_status':{},
        },
    ]
    repo,build=make_build(tmp_path,rows)
    manager=cb.PdfCorpusBuildManager(repo,max_workers=1)
    memory=manager._editorial_memory(
        build['build_id'],
        rows[1],
        exclude_record_id='r2',
        field_filter={'discourse_role'},
    )
    assert set(memory['examples']) <= {'discourse_role'}
    assert set(memory['conventions']) <= {'discourse_role'}



def test_provider_profile_switch_is_secret_safe_and_audited(tmp_path:Path):
    """Changing provider mid-build updates the model, hides the key, and logs the change.

    Checks: the saved build request has the new profile and model but no api_key; the
    in-memory runtime request has the new key while keeping stage limits; and
    provider_profile_history records the switch.
    Why: build files are stored on disk and included in backups, so secrets stay in memory.
    """
    repo,build=make_build(tmp_path,[])
    manager=cb.PdfCorpusBuildManager(repo,max_workers=1)
    manager._runtime_requests[build['build_id']]={
        'provider':'ollama','model':'old-model','provider_profile_id':'old','api_key':'old-secret',
        'enrichment_mode':'fast','stage_limits':{'discourse_num_predict':1200},
    }
    updated=manager.switch_provider_profile(build['build_id'],{
        'provider':'openai','model':'new-model','provider_profile_id':'new','base_url':'http://provider','api_key':'new-secret',
        'generation':{'temperature':0.0},
    })
    assert updated['request']['provider_profile_id']=='new'
    assert updated['model']=='new-model'
    assert 'api_key' not in updated['request']
    runtime=manager._latest_runtime_request(build['build_id'],{})
    assert runtime['api_key']=='new-secret'
    assert runtime['stage_limits']['discourse_num_predict']==1200
    assert updated['provider_profile_history'][-1]['provider_profile_id']=='new'



