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

"""The Q27 disclosure contract and its client-side mirror share one fixture set.

The frontend presents the documentary translation disclosure (finding Q27,
owner ruling D20) through a client-side mirror of
``corpus_models.translation_disclosure`` — workspace-mode records never reach
the backend, so a backend-only computation would leave half the record
inspector uncovered. The mirror is pinned against the same records the
authoritative contract is pinned against here, so the two implementations
cannot drift apart silently: if the contract changes, the shared cases change
with it, and the frontend mirror test fails until the mirror follows.

The cases live in ``tests/fixtures/q27_translation_disclosure_shared_cases.json``;
this suite is the authoritative half — the contract must produce exactly the
expected disclosure for every case record.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from app.corpus.corpus_models import translation_disclosure

ROOT = Path(__file__).resolve().parents[1]
CASES_PATH = ROOT / "tests" / "fixtures" / "q27_translation_disclosure_shared_cases.json"


def _cases() -> list[dict]:
    return json.loads(CASES_PATH.read_text(encoding="utf8"))["cases"]


def test_every_shared_case_has_a_name_and_expected_disclosure():
    cases = _cases()
    assert len(cases) >= 10
    for case in cases:
        assert case["name"]
        assert set(case["expected"]) == {
            "declared",
            "method",
            "status",
            "translation_flag",
            "original_title",
            "original_language",
            "translator",
            "issues",
        }


@pytest.mark.parametrize("case", _cases(), ids=lambda case: case["name"])
def test_contract_resolves_the_shared_cases_exactly(case):
    """The authoritative contract produces the shared expectations verbatim."""
    assert translation_disclosure(case["record"]) == case["expected"]