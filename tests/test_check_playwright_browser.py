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

"""Regression coverage for the preflight Playwright browser probe.

The gate used to accept any `chromium-*` directory, which both rejected a
valid headless-shell-only installation and accepted a revision the installed
Playwright would not use. The probe asks the installed Playwright itself for
the expected revision and accepts either the full Chromium build or the
headless-shell build there. These tests build fake browser directories and
check the probe's verdicts; they never download or launch a browser.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "scripts" / "check_playwright_browser.js"
WEB = ROOT / "web"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None or not (WEB / "node_modules" / "playwright").is_dir(),
    reason="the probe needs Node.js and web/node_modules/playwright",
)


def _expected_layout() -> tuple[Path, Path]:
    """Ask the installed Playwright where it expects Chromium and derive the layout."""
    result = subprocess.run(
        [
            shutil.which("node"),  # type: ignore[arg-type]
            "-e",
            "const {chromium}=require('playwright');"
            "process.stdout.write(chromium.executablePath());",
        ],
        cwd=WEB,
        capture_output=True,
        text=True,
        check=True,
    )
    executable = Path(result.stdout.strip())
    revision_dir = executable.parent
    while not re.match(r"^chromium-\d+$", revision_dir.name):
        revision_dir = revision_dir.parent
    return executable, revision_dir


def _run_probe(browsers: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PLAYWRIGHT_BROWSERS_PATH": str(browsers)}
    return subprocess.run(
        [shutil.which("node"), str(PROBE)],  # type: ignore[arg-type]
        capture_output=True,
        text=True,
        env=env,
    )


def test_full_chromium_installation_is_accepted(tmp_path):
    executable, revision_dir = _expected_layout()
    base = tmp_path / "browsers"
    target = base / executable.relative_to(revision_dir.parent)
    target.parent.mkdir(parents=True)
    target.write_bytes(b"")

    result = _run_probe(base)

    assert result.returncode == 0, result.stderr


def test_headless_shell_only_installation_is_accepted(tmp_path):
    # The suites run headless; Playwright launches the headless-shell build
    # for them, so a headless-shell-only installation is legitimate even
    # though the full Chromium build is absent.
    _, revision_dir = _expected_layout()
    base = tmp_path / "browsers"
    shell_dir = base / revision_dir.name.replace("chromium-", "chromium_headless_shell-")
    shell_dir.mkdir(parents=True)

    result = _run_probe(base)

    assert result.returncode == 0, result.stderr
    assert str(shell_dir) in result.stdout


def test_missing_installation_is_rejected_with_install_guidance(tmp_path):
    base = tmp_path / "browsers"
    base.mkdir()

    result = _run_probe(base)

    assert result.returncode == 1
    assert "npx playwright install chromium" in result.stderr


def test_wrong_revision_is_rejected(tmp_path):
    # A chromium directory the installed Playwright did not ask for proves
    # nothing; the old directory glob accepted it.
    base = tmp_path / "browsers"
    (base / "chromium-99999").mkdir(parents=True)

    result = _run_probe(base)

    assert result.returncode == 1
    assert "Traceback" not in result.stderr
