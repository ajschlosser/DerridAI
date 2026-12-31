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

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app.source.source_registry import list_sources  # noqa: E402


def _write_asset(tmp_path: Path, asset_id: str, **extra: object) -> None:
    meta = {
        "asset_id": asset_id,
        "filename": "essay.pdf",
        "media_kind": "pdf",
        "sha256": "ab" * 32,
        "created_at": "2026-12-30T00:00:00Z",
        **extra,
    }
    (tmp_path / f"{asset_id}.json").write_text(json.dumps(meta), encoding="utf-8")


def test_listing_surfaces_derivation_and_unit_policy(tmp_path: Path):
    # A derived unit asset shares the origin's bytes, so the Sources table is
    # the only place a reviewer can tell the two rows apart. The listing must
    # carry the origin id and the unit rule that shaped the derived units.
    _write_asset(
        tmp_path,
        "pdf-derived",
        derived_from_asset_id="pdf-origin",
        unit_policy={"mode": "paragraph", "per": 2},
        block_count=10,
    )
    _write_asset(tmp_path, "pdf-origin", block_count=12)

    items = list_sources(tmp_path, builds=[], links={}, filters={})["items"]
    by_id = {row["source_document_id"]: row for row in items}

    derived = by_id["pdf-derived"]
    assert derived["derived_from_asset_id"] == "pdf-origin"
    assert derived["unit_policy"] == {"mode": "paragraph", "per": 2}

    origin = by_id["pdf-origin"]
    assert origin["derived_from_asset_id"] is None
    assert origin["unit_policy"] is None