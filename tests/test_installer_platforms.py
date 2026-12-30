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

"""Platform detection and install behavior of scripts/install-derridai.sh.

The tests exercise the real installer with stubbed system commands on PATH:
a fake uname answers the host questions, a fake sysctl answers the Rosetta
question, and a fake curl serves a local fixture instead of reaching the
network. Checksum verification, installation, and the post-install version
check all run for real, so the asset naming and checksum contract the
release workflow has to honor is pinned here too.
"""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALLER = REPO_ROOT / "scripts" / "install-derridai.sh"

FIXTURE_BINARY = '#!/bin/sh\necho "derridai 9.9.9-test"\n'
FIXTURE_VERSION = "9.9.9-test"
FIXTURE_SHA256 = hashlib.sha256(FIXTURE_BINARY.encode()).hexdigest()


def _write_stub(directory: Path, name: str, body: str) -> None:
    path = directory / name
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def build_env(
    tmp_path: Path,
    *,
    system: str,
    machine: str,
    arm64_hardware: str | None = None,
    checksum: str | None = None,
) -> dict[str, str]:
    """Create stubbed uname/sysctl/curl commands and return their environment.

    ``arm64_hardware=None`` models an Intel Mac (the hardware key does not
    exist); ``"1"`` models Apple Silicon, including under Rosetta where
    ``uname -m`` still reports x86_64.
    """
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    _write_stub(
        stubs,
        "uname",
        f'#!/bin/sh\ncase "$1" in\n  -s) echo "{system}" ;;\n  -m) echo "{machine}" ;;\n  *) exit 1 ;;\nesac\n',
    )
    sysctl_body = (
        "#!/bin/sh\nexit 1\n"
        if arm64_hardware is None
        else f'#!/bin/sh\ncase "$*" in\n  *hw.optional.arm64*) echo "{arm64_hardware}" ;;\n  *) exit 1 ;;\nesac\n'
    )
    _write_stub(stubs, "sysctl", sysctl_body)

    fixture = tmp_path / "fixture-binary"
    fixture.write_text(FIXTURE_BINARY, encoding="utf-8")
    fixture.chmod(0o755)
    expected = checksum if checksum is not None else FIXTURE_SHA256
    curl_log = tmp_path / "curl-requests.log"
    _write_stub(
        stubs,
        "curl",
        f"""#!/bin/sh
out=""
url=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    -*) shift ;;
    *) url="$1"; shift ;;
  esac
done
echo "$url" >> "{curl_log}"
case "$(basename "$url")" in
  *.sha256) printf '%s  %s\\n' "{expected}" "$(basename "$url")" > "$out" ;;
  *) cp "{fixture}" "$out" ;;
esac
""",
    )

    env = dict(os.environ)
    env["PATH"] = f"{stubs}{os.pathsep}{env['PATH']}"
    return env


def run_installer(env: dict[str, str], tmp_path: Path, *extra_args: str):
    install_dir = tmp_path / "install"
    completed = subprocess.run(
        ["sh", str(INSTALLER), *extra_args, "--install-dir", str(install_dir)],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
    )
    return completed, install_dir


def curl_requests(tmp_path: Path) -> list[str]:
    log = tmp_path / "curl-requests.log"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def test_linux_x86_64_installs_the_latest_release(tmp_path):
    env = build_env(tmp_path, system="Linux", machine="x86_64")
    completed, install_dir = run_installer(env, tmp_path)
    assert completed.returncode == 0, completed.stderr
    requests = curl_requests(tmp_path)
    assert any(
        url.endswith("/releases/latest/download/derridai-linux-x86_64") for url in requests
    )
    assert any(
        url.endswith("/releases/latest/download/derridai-linux-x86_64.sha256")
        for url in requests
    )
    installed = install_dir / "derridai"
    assert installed.is_file()
    version = subprocess.run([str(installed), "--version"], capture_output=True, text=True)
    assert FIXTURE_VERSION in version.stdout


def test_darwin_arm64_installs_the_apple_silicon_asset(tmp_path):
    env = build_env(tmp_path, system="Darwin", machine="arm64")
    completed, _ = run_installer(env, tmp_path)
    assert completed.returncode == 0, completed.stderr
    assert any(url.endswith("derridai-macos-arm64") for url in curl_requests(tmp_path))


def test_apple_silicon_under_rosetta_installs_the_arm64_asset(tmp_path):
    # Under Rosetta, uname -m reports x86_64; the hardware key says arm64.
    env = build_env(tmp_path, system="Darwin", machine="x86_64", arm64_hardware="1")
    completed, _ = run_installer(env, tmp_path)
    assert completed.returncode == 0, completed.stderr
    assert any(url.endswith("derridai-macos-arm64") for url in curl_requests(tmp_path))


def test_intel_mac_refuses_with_actionable_guidance(tmp_path):
    env = build_env(tmp_path, system="Darwin", machine="x86_64", arm64_hardware=None)
    completed, _ = run_installer(env, tmp_path)
    assert completed.returncode == 3
    assert "Intel Macs" in completed.stderr
    assert "Apple Silicon" in completed.stderr
    # The refusal happens before any download is attempted.
    assert curl_requests(tmp_path) == []


def test_unsupported_operating_system_is_refused(tmp_path):
    env = build_env(tmp_path, system="FreeBSD", machine="x86_64")
    completed, _ = run_installer(env, tmp_path)
    assert completed.returncode == 3
    assert "Unsupported DerridAI binary target" in completed.stderr


def test_checksum_mismatch_refuses_to_install(tmp_path):
    env = build_env(tmp_path, system="Linux", machine="x86_64", checksum="0" * 64)
    completed, install_dir = run_installer(env, tmp_path)
    assert completed.returncode == 5
    assert "Checksum verification failed" in completed.stderr
    assert not (install_dir / "derridai").exists()


def test_pinned_version_selects_the_tagged_release(tmp_path):
    env = build_env(tmp_path, system="Linux", machine="x86_64")
    completed, _ = run_installer(env, tmp_path, "--version", "0.83.0")
    assert completed.returncode == 0, completed.stderr
    assert any(
        "/releases/download/v0.83.0/derridai-linux-x86_64" in url
        for url in curl_requests(tmp_path)
    )


def test_unknown_argument_is_a_usage_error(tmp_path):
    env = build_env(tmp_path, system="Linux", machine="x86_64")
    completed = subprocess.run(
        ["sh", str(INSTALLER), "--nope"],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
    )
    assert completed.returncode == 2
