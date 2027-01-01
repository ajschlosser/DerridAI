#!/usr/bin/env python3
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

"""Restore the copyright header that Vitest snapshot rewrites strip.

Why: Vitest rewrites every snapshot file a test run touches and knows nothing
about this repository's copyright header, so a green unit run leaves each
touched snapshot file one header block shorter. A push gate that runs the
full suite must not leave the working tree dirty over a formatting artifact —
and must not silently accept a real snapshot change either.

How: for every file under the given snapshot directory that differs from HEAD,
re-insert the project header using the same transformation the commit hook
enforces (imported from .githooks/copyright_headers.py, so the two can never
drift apart). If the result matches HEAD byte for byte, the drift was
header-only and the file is restored to HEAD; no content can be lost. Any
other difference — including a file with staged changes, which this script
will not touch — is reported and the script exits non-zero, so the gate fails
loudly instead of hiding it.

Usage: python scripts/restore_snapshot_headers.py [snapshot-directory]
The default directory is web/tests/frontend/__snapshots__.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
HOOK_PATH = ROOT / ".githooks" / "copyright_headers.py"
DEFAULT_DIRECTORY = Path("web/tests/frontend/__snapshots__")


def load_header_tool() -> ModuleType:
    """Import the commit hook's header transformation without running its main()."""
    spec = importlib.util.spec_from_file_location("copyright_headers", HOOK_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load the copyright hook from {HOOK_PATH}")
    module = importlib.util.module_from_spec(spec)
    # Register before executing: the hook's @dataclass introspection resolves
    # its own module through sys.modules, which must already contain it.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    # Arguments are fixed git subcommands plus paths this script derived from
    # git's own output; no shell is involved.
    return subprocess.run(  # noqa: S603
        ["git", *args], cwd=ROOT, capture_output=True, check=check
    )


def dirty_files(directory: Path) -> list[str]:
    relative = directory.relative_to(ROOT).as_posix()
    output = git("diff", "--name-only", "-z", "HEAD", "--", relative).stdout
    return [item.decode("utf-8", "surrogateescape") for item in output.split(b"\0") if item]


def has_staged_changes(relative: str) -> bool:
    """True when the index for this path differs from HEAD; staged work is never touched."""
    return (
        git("diff", "--cached", "--quiet", "HEAD", "--", relative, check=False).returncode != 0
    )


def head_text(relative: str) -> str:
    return git("show", f"HEAD:{relative}").stdout.decode("utf-8")


def main(argv: list[str]) -> int:
    directory = Path(argv[1]) if len(argv) > 1 else DEFAULT_DIRECTORY
    if not directory.is_absolute():
        directory = ROOT / directory
    if not directory.is_dir():
        print(f"snapshot headers: {directory} does not exist; nothing to check", file=sys.stderr)
        return 1

    dirty = dirty_files(directory)
    if not dirty:
        print(f"snapshot headers: {directory.relative_to(ROOT).as_posix()} is clean")
        return 0

    try:
        hook = load_header_tool()
    except (OSError, RuntimeError) as exc:
        print(f"snapshot headers: {exc}", file=sys.stderr)
        return 1

    restored: list[str] = []
    changed: list[str] = []
    for relative in dirty:
        path = ROOT / relative
        try:
            if has_staged_changes(relative) or not path.is_file():
                raise ValueError("staged or absent; refusing to touch it")
            worktree = path.read_text(encoding="utf-8")
            style = hook.detect_style(path)
            if style is None:
                raise ValueError("no comment style is configured for this file")
            reinserted, did_change = hook.transform_text(worktree, path, style)
            if not did_change or reinserted != head_text(relative):
                raise ValueError("content differs beyond the copyright header")
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            print(f"snapshot headers: {relative}: {exc}", file=sys.stderr)
            changed.append(relative)
            continue
        git("checkout", "HEAD", "--", relative)
        restored.append(relative)

    if changed:
        print(
            "snapshot headers: these files changed beyond a stripped copyright header;"
            " review and commit them deliberately, or fix the tests that moved:",
            file=sys.stderr,
        )
        for relative in changed:
            print(f"  {relative}", file=sys.stderr)
        return 1

    print(
        f"snapshot headers: restored {len(restored)} file(s) whose only drift"
        " was the copyright header Vitest strips"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))