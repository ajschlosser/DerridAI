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

"""When native binaries may be compiled, and who may publish them.

These tests parse the workflow YAML semantically instead of matching
formatting: the guarantee under test is that routine development never
compiles native binaries, that releases compile exactly the supported
targets after source-level checks, and that write access is confined to
the release publication job.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import get_args

import yaml
from app.corpus_binary_manifest import BinaryTarget

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
BUILD_SCRIPT = "scripts/build_cli_binary.py"
SUPPORTED_TARGETS = set(get_args(BinaryTarget))
CLI_SUITES = (
    "tests/test_corpus_cli.py",
    "tests/test_corpus_capabilities.py",
    "tests/test_pipeline_portable.py",
    "tests/test_corpus_binary_manifest.py",
    "tests/test_headless_corpus_runner.py",
    "tests/test_corpus_output_profiles.py",
)


def _load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def _triggers(workflow: dict) -> dict:
    # PyYAML parses the bare YAML key `on:` as the boolean True.
    return workflow.get(True) or workflow.get("on") or {}


def test_retired_pr_compilation_workflow_is_gone():
    assert not (WORKFLOWS / "binary-cli.yml").exists()


def test_only_release_and_manual_workflows_compile_binaries():
    compilers = sorted(
        path.name
        for path in WORKFLOWS.glob("*.yml")
        if BUILD_SCRIPT in path.read_text(encoding="utf-8")
    )
    assert compilers == ["native-cli-builds.yml", "release-binaries.yml"]


def test_release_workflow_fires_only_for_version_tags():
    triggers = _triggers(_load("release-binaries.yml"))
    # Exactly one trigger family: no schedule, dispatch, pull request, or
    # branch push may start a release compilation.
    assert set(triggers) == {"push"}
    push = triggers["push"]
    assert set(push) == {"tags"}
    assert push["tags"] == ["v*"]


def test_manual_target_selection_guards_steps_not_the_job():
    # GitHub evaluates a job-level `if` before the matrix exists, so the
    # `matrix` context is unavailable there: comparing against matrix.target
    # in a job-level condition either fails the run or silently skips every
    # leg (a green run that compiles nothing). The selection guard must live
    # on the steps, where the matrix context is available.
    job = _load("native-cli-builds.yml")["jobs"]["build"]
    assert "matrix" not in str(job.get("if", ""))
    for step in job["steps"]:
        condition = str(step.get("if", ""))
        assert "github.event.inputs.targets" in condition
        assert "matrix.target" in condition


def test_manual_workflow_is_dispatch_only_with_target_selection():
    triggers = _triggers(_load("native-cli-builds.yml"))
    assert set(triggers) == {"workflow_dispatch"}
    inputs = triggers["workflow_dispatch"]["inputs"]
    choice = inputs["targets"]
    assert choice["type"] == "choice"
    assert choice["default"] == "all"
    assert set(choice["options"]) == {"all", *SUPPORTED_TARGETS}


def test_build_matrices_cover_exactly_the_supported_targets():
    for name in ("native-cli-builds.yml", "release-binaries.yml"):
        job = _load(name)["jobs"]["build"]
        targets = {entry["target"] for entry in job["strategy"]["matrix"]["include"]}
        assert targets == SUPPORTED_TARGETS


def test_release_publish_waits_for_every_check_and_holds_write_access_alone():
    workflow = _load("release-binaries.yml")
    jobs = workflow["jobs"]
    publish = jobs["publish"]
    needs = publish["needs"]
    assert set(needs if isinstance(needs, list) else [needs]) >= {"build", "source-checks"}
    assert publish["permissions"]["contents"] == "write"
    assert workflow.get("permissions", {}).get("contents") == "read"
    for job_name, job in jobs.items():
        if job_name != "publish":
            permissions = job.get("permissions") or {}
            assert permissions.get("contents", "read") == "read"


def test_manual_workflow_grants_no_write_access():
    workflow = _load("native-cli-builds.yml")
    assert workflow.get("permissions", {}).get("contents") == "read"
    for job in workflow["jobs"].values():
        permissions = job.get("permissions") or {}
        assert permissions.get("contents", "read") == "read"


def test_release_builds_are_never_cancelled_by_new_activity():
    concurrency = _load("release-binaries.yml")["concurrency"]
    assert "github.ref" in concurrency["group"]
    assert concurrency["cancel-in-progress"] is False


def test_release_source_checks_run_the_cli_regression_suites():
    steps = _load("release-binaries.yml")["jobs"]["source-checks"]["steps"]
    text = "\n".join(str(step.get("run", "")) for step in steps)
    for suite in CLI_SUITES:
        assert suite in text


def test_routine_ci_still_runs_the_backend_regression_suite():
    workflow = _load("frontend.yml")
    triggers = _triggers(workflow)
    assert "pull_request" in triggers
    assert "master" in triggers["push"]["branches"]
    steps = workflow["jobs"]["backend"]["steps"]
    text = "\n".join(str(step.get("run", "")) for step in steps)
    assert "pytest" in text


def test_both_build_paths_gate_artifacts_behind_checksum_verification():
    # One shared script verifies artifacts in both workflows, and it must run
    # before anything is uploaded, so a failing checksum can never ship.
    for name in ("native-cli-builds.yml", "release-binaries.yml"):
        steps = _load(name)["jobs"]["build"]["steps"]
        text = "\n".join(str(step.get("run", "")) for step in steps)
        assert "scripts/verify_cli_artifact.py" in text
        verify_at = next(
            index
            for index, step in enumerate(steps)
            if "scripts/verify_cli_artifact.py" in str(step.get("run", ""))
        )
        upload_at = next(
            index
            for index, step in enumerate(steps)
            if str(step.get("uses", "")).startswith("actions/upload-artifact")
        )
        assert verify_at < upload_at


def test_installer_offers_only_supported_targets():
    text = (REPO_ROOT / "scripts" / "install-derridai.sh").read_text(encoding="utf-8")
    offered = set(re.findall(r'target="([a-z0-9-]+)"', text))
    assert offered <= SUPPORTED_TARGETS
    assert "macos-x86_64" not in offered
