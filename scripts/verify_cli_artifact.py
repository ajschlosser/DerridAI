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

"""Verify a compiled CLI artifact against the checksum in its build manifest.

Both the manual build and the release workflows run this gate before an
artifact is uploaded or published, so the check exists once and behaves
identically on every shell.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API_ROOT = ROOT / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from app.corpus_binary_manifest import sha256_file  # noqa: E402


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser()
    command.add_argument("--manifest", required=True, type=Path)
    return command


def main() -> int:
    args = parser().parse_args()
    manifest_path = args.manifest.resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    artifact = manifest_path.parent / str(manifest["artifact_path"])
    if not artifact.is_file():
        print(f"Manifest artifact is missing: {artifact}", file=sys.stderr)
        return 1
    actual = sha256_file(artifact)
    expected = str(manifest["sha256"])
    if actual != expected:
        print(
            f"Checksum mismatch for {artifact.name}: manifest says {expected}, "
            f"artifact is {actual}",
            file=sys.stderr,
        )
        return 1
    print(f"Verified {manifest['artifact']} {actual}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
