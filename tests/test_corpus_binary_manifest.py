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

"""Binary artifact naming and checksum contract tests."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import get_args

import pytest
from app.corpus_binary_manifest import (
    BinaryTarget,
    executable_name,
    normalize_architecture,
    release_artifact_name,
    sha256_file,
    target_key,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("x86_64", "x86_64"),
        ("AMD64", "x86_64"),
        ("x64", "x86_64"),
        ("arm64", "arm64"),
        ("aarch64", "arm64"),
    ],
)
def test_architecture_names_are_normalized(raw, expected):
    assert normalize_architecture(raw) == expected


@pytest.mark.parametrize(
    ("system", "machine", "expected"),
    [
        ("Linux", "x86_64", "linux-x86_64"),
        ("Windows", "AMD64", "windows-x86_64"),
        ("Darwin", "arm64", "macos-arm64"),
    ],
)
def test_supported_targets_have_stable_release_keys(system, machine, expected):
    assert target_key(system=system, machine=machine) == expected


def test_supported_targets_are_exactly_three():
    assert set(get_args(BinaryTarget)) == {
        "linux-x86_64",
        "windows-x86_64",
        "macos-arm64",
    }


def test_initial_linux_target_rejects_arm64():
    with pytest.raises(ValueError, match="Linux binary target is x86_64"):
        target_key(system="Linux", machine="arm64")


@pytest.mark.parametrize("machine", ["x86_64", "amd64"])
def test_macos_intel_runtime_is_rejected_with_actionable_guidance(machine):
    # Official Intel Mac binaries are discontinued. The refusal must point
    # Rosetta users at the hardware-aware installer, not imply their Mac
    # itself is unsupported.
    with pytest.raises(ValueError, match="Apple Silicon only"):
        target_key(system="Darwin", machine=machine)


def test_release_artifact_names_match_installed_platform_conventions():
    assert release_artifact_name("linux-x86_64") == "derridai-linux-x86_64"
    assert release_artifact_name("macos-arm64") == "derridai-macos-arm64"
    assert release_artifact_name("windows-x86_64") == "derridai-windows-x86_64.exe"
    assert executable_name("windows-x86_64") == "derridai.exe"
    assert executable_name("macos-arm64") == "derridai"


def test_sha256_file_streams_the_exact_artifact_bytes(tmp_path):
    artifact = tmp_path / "derridai"
    payload = b"native-binary-fixture\x00\x01"
    artifact.write_bytes(payload)

    assert sha256_file(artifact) == hashlib.sha256(payload).hexdigest()


def test_build_driver_rejects_a_target_that_mismatches_the_host():
    host_target = target_key()
    wrong_target = next(item for item in get_args(BinaryTarget) if item != host_target)
    completed = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve().parents[1] / "scripts" / "build_cli_binary.py"),
            "--target",
            wrong_target,
        ],
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 2
    assert "does not match build host" in completed.stderr


def _run_verify_cli_artifact(manifest_path: Path):
    return subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve().parents[1] / "scripts" / "verify_cli_artifact.py"),
            "--manifest",
            str(manifest_path),
        ],
        capture_output=True,
        text=True,
    )


VERIFY_FIXTURE_PAYLOAD = b"verified-fixture\x00\x01"


def _write_fixture_manifest(tmp_path: Path, sha256: str) -> Path:
    artifact = tmp_path / "derridai-linux-x86_64"
    artifact.write_bytes(VERIFY_FIXTURE_PAYLOAD)
    manifest_path = tmp_path / "binary-manifest-linux-x86_64-onefile.json"
    manifest_path.write_text(
        json.dumps(
            {
                "artifact": artifact.name,
                "artifact_path": artifact.name,
                "sha256": sha256,
            }
        ),
        encoding="utf-8",
    )
    return manifest_path


def test_verify_cli_artifact_accepts_a_matching_checksum(tmp_path):
    manifest_path = _write_fixture_manifest(
        tmp_path, hashlib.sha256(VERIFY_FIXTURE_PAYLOAD).hexdigest()
    )

    completed = _run_verify_cli_artifact(manifest_path)

    assert completed.returncode == 0
    assert "Verified" in completed.stdout


def test_verify_cli_artifact_rejects_a_checksum_mismatch(tmp_path):
    manifest_path = _write_fixture_manifest(tmp_path, "0" * 64)

    completed = _run_verify_cli_artifact(manifest_path)

    assert completed.returncode == 1
    assert "Checksum mismatch" in completed.stderr


def test_verify_cli_artifact_rejects_a_missing_artifact(tmp_path):
    manifest_path = _write_fixture_manifest(tmp_path, "0" * 64)
    (tmp_path / "derridai-linux-x86_64").unlink()

    completed = _run_verify_cli_artifact(manifest_path)

    assert completed.returncode == 1
    assert "missing" in completed.stderr
