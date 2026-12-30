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

"""Transport-model vocabularies match the canonical metadata vocabularies.

Why: DiscourseMetadataModel validates LLM output against closed Literal
vocabularies that duplicate corpus_metadata's REGION_TYPES / DISCOURSE_ROLES.
Nothing else pins the parity, so a vocabulary change in one place would
silently break (or loosen) validation in the other.
How: compare the Literal members with the canonical lists at runtime.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any, get_args

try:
    import chromadb  # type: ignore  # noqa: F401
except ModuleNotFoundError:
    sys.modules["chromadb"] = types.SimpleNamespace()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))
from app.corpus.corpus_metadata import DISCOURSE_ROLES, REGION_TYPES
from app.corpus.corpus_models import DiscourseMetadataModel


def _literal_members(annotation: Any) -> set[str]:
    for arg in get_args(annotation):
        members = get_args(arg)
        if members:
            return {str(member) for member in members}
    raise AssertionError(f"No Literal found in annotation: {annotation!r}")


def test_discourse_model_region_vocabulary_matches_corpus_metadata() -> None:
    """The region_type Literal accepts exactly the canonical region types."""
    annotation = DiscourseMetadataModel.model_fields["region_type"].annotation
    assert _literal_members(annotation) == set(REGION_TYPES)


def test_discourse_model_role_vocabulary_matches_corpus_metadata() -> None:
    """The discourse_role Literal accepts exactly the canonical discourse roles."""
    annotation = DiscourseMetadataModel.model_fields["discourse_role"].annotation
    assert _literal_members(annotation) == set(DISCOURSE_ROLES)