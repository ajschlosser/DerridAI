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

"""Record-direct evidence selection is the administrator workspace path only.

Why: a selection carrying a record is client-controlled "evidence" — it would
bypass server-side rehydration, researcher text limits and collection access.
The API contract (``RAGEvidenceSelection``) documents record-direct selection
as admin-only; everyone else selects stored evidence by collection + id so
the server rehydrates the authoritative record. The route previously
processed record-direct selections for every role.

How: compile only the route function (the established seam from
``test_researcher_rag_profile.py``) so no global database or job-worker
services start; the route maps the refusal to HTTP 422.
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from app.models import RAGEvidenceSelection, RAGRunRequest
from app.provider_profile_options import profile_generation_options
from fastapi import HTTPException

_APPROVED_PROFILE = {
    "id": "approved",
    "type": "ollama",
    "model": "approved-model",
    "base_url": "http://approved:11434",
    "temperature": 0.2,
}


def _compile_start(role: str):
    """Compile ``start_research_run`` in isolation; return (function, jobs mock)."""
    path = Path(__file__).resolve().parents[1] / "api/app/routers/jobs.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    route = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "start_research_run"
    )
    route.decorator_list = []

    jobs = SimpleNamespace(create=Mock(return_value={"id": "job"}))
    scope = {
        "request_user": lambda request: SimpleNamespace(role=role, username=f"{role}-user"),
        "enforce_researcher_text": lambda payload: None,
        "system_store": SimpleNamespace(
            researcher_profile=lambda profile_id: _APPROVED_PROFILE,
        ),
        "rag_jobs": jobs,
        "research_threads": SimpleNamespace(
            start_run=lambda manager, body, *, owner, **kwargs: manager.create(body, owner=owner)
        ),
        "ThreadNotFound": LookupError,
        "ThreadBusy": RuntimeError,
        "RAGRunRequest": RAGRunRequest,
        "HTTPException": HTTPException,
        "profile_generation_options": profile_generation_options,
        "resolve_research_pipeline": lambda **kwargs: SimpleNamespace(
            pipeline_id="research.current",
            version=1,
        ),
        "resolve_pipeline_config": lambda pipeline, **kwargs: SimpleNamespace(
            effective=pipeline,
        ),
    }
    exec(
        compile(
            ast.Module(body=[route], type_ignores=[]),
            str(path),
            "exec",
            flags=__import__("__future__").annotations.compiler_flag,
        ),
        scope,
    )
    return scope["start_research_run"], jobs


def test_researcher_record_direct_selection_is_refused() -> None:
    start, jobs = _compile_start("researcher")
    body = RAGRunRequest(
        prompt="What is a trace?",
        selected_evidence=[RAGEvidenceSelection(record={"record_id": "r1", "work": "X"})],
    )
    with pytest.raises(HTTPException) as excinfo:
        start(body, None)
    assert excinfo.value.status_code == 422
    assert "administrator-only" in str(excinfo.value.detail)
    jobs.create.assert_not_called()


def test_researcher_db_backed_selection_still_runs() -> None:
    start, jobs = _compile_start("researcher")
    body = RAGRunRequest(
        prompt="What is a trace?",
        provider_profile_id="approved",
        selected_evidence=[RAGEvidenceSelection(collection="corpus", chroma_id="c1")],
    )
    assert start(body, None) == {"id": "job"}
    jobs.create.assert_called_once()


def test_admin_record_direct_selection_still_runs_and_drops_updates() -> None:
    start, jobs = _compile_start("admin")
    record = {"record_id": "r1", "work": "Local workspace", "updates": [{"field": "x"}]}
    body = RAGRunRequest(
        prompt="What is a trace?",
        selected_evidence=[RAGEvidenceSelection(record=record)],
    )
    assert start(body, None) == {"id": "job"}
    submitted = jobs.create.call_args.args[0]
    assert submitted.selected_evidence[0].record.get("record_id") == "r1"
    assert "updates" not in submitted.selected_evidence[0].record
