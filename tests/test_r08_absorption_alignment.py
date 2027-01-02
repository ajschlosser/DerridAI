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

"""Neighbor absorption follows the locator contract (R08 alignment).

``safe_neighbor_absorption`` used to infer a kind from generic keys: an
unmarked unit carrying ``start`` was guessed as ``time``. The locator contract
(R08) forbids guessing a coordinate system — a generic ``start``/``end`` pair
without a marker is ambiguous (it has carried both seconds and character
offsets) and stays unsafe, like a missing locator. These tests pin the aligned
behavior: proven kinds absorb on their own adjacency semantics, everything
unprovable never folds.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

from app.corpus.corpus_record_restructure import safe_neighbor_absorption  # noqa: E402


def _unit(**kwargs) -> dict:
    return {"type": "paragraph", **kwargs}


def test_time_marked_units_absorb_on_contiguous_bounds():
    left = _unit(locator_kind="time", start=12.5, end=19.25)
    right = _unit(locator_kind="time", start=19.25, end=30.0)
    assert safe_neighbor_absorption(left, right) is True


def test_time_marked_units_do_not_absorb_across_a_gap():
    left = _unit(locator_kind="time", start=12.5, end=19.25)
    right = _unit(locator_kind="time", start=20.0, end=30.0)
    assert safe_neighbor_absorption(left, right) is False


def test_unmarked_generic_pair_is_ambiguous_and_never_absorbed():
    """The R08 regression: a generic pair without a marker must not be guessed as time.

    The values below would satisfy the old time-inference adjacency check
    (40 == 40), but the unit's coordinate system is unproven — the same pair
    could be character offsets — so absorption stays unsafe.
    """
    left = _unit(start=0, end=40)
    right = _unit(start=40, end=80)
    assert safe_neighbor_absorption(left, right) is False
    assert safe_neighbor_absorption(right, left) is False


def test_same_page_units_absorb():
    left = _unit(page=6)
    right = _unit(page=6)
    assert safe_neighbor_absorption(left, right) is True


def test_different_pages_do_not_absorb():
    left = _unit(page=6)
    right = _unit(page=7)
    assert safe_neighbor_absorption(left, right) is False


def test_kind_mismatch_never_absorbs():
    left = _unit(locator_kind="time", start=12.5, end=19.25)
    right = _unit(page=6)
    assert safe_neighbor_absorption(left, right) is False


def test_unprovable_kinds_never_absorb():
    """Character and printed units have no proven adjacency semantics here."""
    char_left = _unit(character_start=0, character_end=40)
    char_right = _unit(character_start=40, character_end=80)
    assert safe_neighbor_absorption(char_left, char_right) is False
    printed_left = _unit(printed_page_label="iv")
    printed_right = _unit(printed_page_label="iv")
    assert safe_neighbor_absorption(printed_left, printed_right) is False
    assert safe_neighbor_absorption(_unit(), _unit()) is False