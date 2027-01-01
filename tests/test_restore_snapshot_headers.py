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

"""Regression coverage for the snapshot-header restore gate.

The gate runs after the full Vitest suite, whose snapshot rewrites strip the
project copyright header. It must restore byte-identical header-only drift,
report (never silently absorb) real snapshot changes, staged work, and new
untracked snapshots, and it must fail closed on Git problems without ever
turning an infrastructure failure into a content-drift verdict. Each test
builds a throwaway Git repository so real user data is never touched.
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "restore_snapshot_headers.py"
HOOK = ROOT / ".githooks" / "copyright_headers.py"
SNAP_DIR = Path("web/tests/frontend/__snapshots__")
SNAP_REL = SNAP_DIR / "example.test.ts.snap"

BODY = "exports['example 1'] = {\n  \"value\": 1,\n};\n"


def _load_hook() -> object:
    """Import the repository's copyright hook the same way the gate does."""
    spec = importlib.util.spec_from_file_location("copyright_headers_under_test", HOOK)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _headered(body: str = BODY) -> str:
    hook = _load_hook()
    return hook.render_header(hook.C_BLOCK, "\n") + body  # type: ignore[attr-defined]


@pytest.fixture
def repo(tmp_path):
    """A throwaway repository laid out like the real one the gate expects."""
    (tmp_path / "scripts").mkdir()
    shutil.copy(SCRIPT, tmp_path / "scripts" / "restore_snapshot_headers.py")
    (tmp_path / ".githooks").mkdir()
    shutil.copy(HOOK, tmp_path / ".githooks" / "copyright_headers.py")
    (tmp_path / SNAP_DIR).mkdir(parents=True)

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=True
        )

    git("init", "-q")
    git("config", "user.email", "gate-test@example.com")
    git("config", "user.name", "Gate Test")
    return tmp_path, git


def _run_gate(repo) -> subprocess.CompletedProcess[str]:
    tmp_path, _ = repo
    return subprocess.run(
        [
            sys.executable,
            str(tmp_path / "scripts" / "restore_snapshot_headers.py"),
            SNAP_DIR.as_posix(),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )


def _commit_snapshot(repo, content: str) -> None:
    tmp_path, git = repo
    (tmp_path / SNAP_REL).write_text(content, encoding="utf-8")
    git("add", "--", SNAP_REL.as_posix())
    git("commit", "-qm", "snapshot baseline")


def test_header_only_drift_is_restored_byte_identically(repo):
    committed = _headered()
    _commit_snapshot(repo, committed)
    tmp_path, _ = repo
    # Simulate the Vitest rewrite: the header block is gone, the body is intact.
    (tmp_path / SNAP_REL).write_text(BODY, encoding="utf-8")

    result = _run_gate(repo)

    assert result.returncode == 0, result.stderr
    assert "restored 1 file(s)" in result.stdout
    assert (tmp_path / SNAP_REL).read_text(encoding="utf-8") == committed
    # A second pass finds nothing left to do.
    again = _run_gate(repo)
    assert again.returncode == 0
    assert "is clean" in again.stdout


def test_real_content_change_fails_and_leaves_the_file_alone(repo):
    _commit_snapshot(repo, _headered())
    tmp_path, _ = repo
    drifted = _headered(BODY.replace('"value": 1', '"value": 2'))
    (tmp_path / SNAP_REL).write_text(drifted, encoding="utf-8")

    result = _run_gate(repo)

    assert result.returncode == 1
    assert "content differs beyond the copyright header" in result.stderr
    assert SNAP_REL.as_posix() in result.stderr
    # The gate must not "fix" a real change; the file stays as the test wrote it.
    assert (tmp_path / SNAP_REL).read_text(encoding="utf-8") == drifted


def test_staged_snapshot_change_is_refused_and_index_untouched(repo):
    _commit_snapshot(repo, _headered())
    tmp_path, git = repo
    staged = _headered(BODY.replace('"value": 1', '"value": 3'))
    (tmp_path / SNAP_REL).write_text(staged, encoding="utf-8")
    git("add", "--", SNAP_REL.as_posix())

    result = _run_gate(repo)

    assert result.returncode == 1
    assert "staged changes" in result.stderr
    assert "Traceback" not in result.stderr
    # The index and the worktree are exactly as the user left them.
    assert git("diff", "--cached", "--name-only").stdout.strip() == SNAP_REL.as_posix()
    assert (tmp_path / SNAP_REL).read_text(encoding="utf-8") == staged


def test_staged_change_whose_worktree_was_reverted_is_reported(repo):
    committed = _headered()
    _commit_snapshot(repo, committed)
    tmp_path, git = repo
    staged = _headered(BODY.replace('"value": 1', '"value": 4'))
    (tmp_path / SNAP_REL).write_text(staged, encoding="utf-8")
    git("add", "--", SNAP_REL.as_posix())
    # The worktree returns to HEAD content while the index keeps the change;
    # `git diff HEAD` cannot see it, so the gate must consult the index too.
    (tmp_path / SNAP_REL).write_text(committed, encoding="utf-8")

    result = _run_gate(repo)

    assert result.returncode == 1
    assert "staged changes the worktree no longer" in result.stderr
    assert SNAP_REL.as_posix() in result.stderr


def test_untracked_snapshot_is_reported_and_never_touched(repo):
    tmp_path, git = repo
    (tmp_path / "README.md").write_text("# fixture\n", encoding="utf-8")
    git("add", "--", "README.md")
    git("commit", "-qm", "baseline")
    fresh = "exports['new test 1'] = {\n  \"value\": 9,\n};\n"
    (tmp_path / SNAP_REL).write_text(fresh, encoding="utf-8")

    result = _run_gate(repo)

    assert result.returncode == 1
    assert "not tracked by Git" in result.stderr
    assert SNAP_REL.as_posix() in result.stderr
    # The gate neither headers nor stages nor removes the new file.
    assert (tmp_path / SNAP_REL).read_text(encoding="utf-8") == fresh
    untracked = git("ls-files", "--others", "--exclude-standard").stdout.split()
    assert SNAP_REL.as_posix() in untracked


def test_deleted_snapshot_is_reported_deliberately(repo):
    _commit_snapshot(repo, _headered())
    tmp_path, _ = repo
    (tmp_path / SNAP_REL).unlink()

    result = _run_gate(repo)

    assert result.returncode == 1
    assert "deleted from the worktree" in result.stderr
    assert SNAP_REL.as_posix() in result.stderr


def test_third_party_notice_is_refused_cleanly_without_a_traceback(repo):
    _commit_snapshot(repo, _headered())
    tmp_path, _ = repo
    third_party = "/* Copyright (c) 2020 Some Other Author */\n" + BODY
    (tmp_path / SNAP_REL).write_text(third_party, encoding="utf-8")

    result = _run_gate(repo)

    assert result.returncode == 1
    assert "third-party" in result.stderr
    assert "Traceback" not in result.stderr
    assert (tmp_path / SNAP_REL).read_text(encoding="utf-8") == third_party


def test_repository_without_commits_reports_infrastructure_failure(repo):
    # The fixture repository has no commits yet, so comparing against HEAD is
    # impossible. That is an infrastructure failure, not content drift.
    tmp_path, _ = repo
    (tmp_path / SNAP_REL).write_text(BODY, encoding="utf-8")

    result = _run_gate(repo)

    assert result.returncode == 1
    assert "infrastructure failure" in result.stderr
    assert "Traceback" not in result.stderr


def test_missing_directory_fails_with_a_clear_message(repo):
    result = subprocess.run(
        [
            sys.executable,
            str(repo[0] / "scripts" / "restore_snapshot_headers.py"),
            "web/tests/frontend/__snapshots_does_not_exist__",
        ],
        cwd=repo[0],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    assert "does not exist" in result.stderr
