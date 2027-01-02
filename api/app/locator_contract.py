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

"""The locator contract for documentary source spans (cELF remediation R08).

A source span locates evidence in one or more coordinate systems: seconds
of audio time, character offsets within the source text, physical PDF
pages, and printed page labels. Historically the generic ``start``/``end``
keys carried audio seconds while other consumers read the same keys as
character positions, so an audio range of 12.5–19.25 seconds was stored as
character positions 12–19: the coordinate system was lost and the
fractions with it.

This module states the contract once, so every consumer — evidence
bindings, the research object graph, and the APIs projecting them —
interprets a span identically:

* ``locator_kind`` is the authoritative marker. A span marked ``"time"``
  is located by seconds and is never presented by page or character
  offset, however those keys are spelled.
* Explicit keys name their own unit: ``time_start``/``time_end`` (seconds,
  fractions preserved), ``character_start``/``character_end`` (character
  offsets), ``physical_page_start``/``physical_page_end`` (physical
  pages), ``printed_page_start``/``printed_page_end`` (printed labels).
* A generic ``start``/``end`` pair without a marker is ambiguous: the
  keys have carried both seconds and character offsets. It is never
  consumed as either coordinate; the span carries a review marker
  instead (CORE-ID-017: never invent a value; an ambiguous historical
  pair surfaces for review rather than being guessed).
* Bounds are carried as recorded. Zero is a real bound, fractional
  seconds stay fractional, and inverted bounds are never silently
  reordered. Nothing rounds, guesses, or reconstructs a missing
  precision, and an unsupported coordinate conversion stays unset.
"""

from __future__ import annotations

import math
from typing import Any

# The coordinate systems a locator can declare.
TIME = "time"
CHAR = "char"
PAGE = "page"
PRINTED = "printed"

# Classification result for a span whose generic offsets cannot be trusted.
AMBIGUOUS = "ambiguous"

# Review markers: data the contract refuses to interpret silently.
AMBIGUOUS_OFFSETS = "ambiguous_offsets"
INVALID_TIME_OFFSETS = "invalid_time_offsets"
INVALID_CHARACTER_OFFSETS = "invalid_character_offsets"

# Bound key groups in preference order. The explicit (current) key wins
# over the legacy key. The generic ``start``/``end`` pair is never part
# of an axis's preference chain: without a marker it is ambiguous.
_TIME_START_KEYS = ("time_start", "start")
_TIME_END_KEYS = ("time_end", "end")
_CHAR_START_KEYS = ("character_start", "char_start")
_CHAR_END_KEYS = ("character_end", "char_end")
_PAGE_START_KEYS = ("physical_page_start", "pdf_page", "page")
_PAGE_END_KEYS = ("physical_page_end", "pdf_page", "page")
_PRINTED_START_KEYS = ("printed_page_start", "printed_page_label")
_PRINTED_END_KEYS = ("printed_page_end", "printed_page_label")


def _first_of(keys: tuple[str, ...], span: dict[str, Any]) -> Any:
    """The first recorded value among ``keys``; ``None``/empty means absent.

    Zero is a real bound, so absence is tested by identity, never by
    falsiness.
    """
    for key in keys:
        value = span.get(key)
        if value is not None and value != "":
            return value
    return None


def _recorded_seconds(value: Any) -> float | int | None:
    """A time bound exactly as recorded, in seconds; ``None`` when unusable.

    Integers stay integers, fractions stay fractions, and numeric strings
    bridge the legacy shape without losing their fraction. Booleans,
    non-finite numbers and unparseable values are not bounds.
    """
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number: float | int = value
    else:
        try:
            number = float(str(value).strip())
        except (TypeError, ValueError):
            return None
    if isinstance(number, float) and not math.isfinite(number):
        return None
    return number


def _recorded_int(value: Any) -> int | None:
    """An integer bound exactly as recorded; ``None`` when unusable.

    A fractional value is not an integer offset and is never truncated
    into one: truncation would invent precision the source never had.
    """
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) and value.is_integer() else None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _seconds_axis(span: dict[str, Any]) -> tuple[Any, Any, str | None]:
    """The time axis of a marker-resolved span, as recorded."""
    review = None
    raw_start = _first_of(_TIME_START_KEYS, span)
    raw_end = _first_of(_TIME_END_KEYS, span)
    start = _recorded_seconds(raw_start)
    end = _recorded_seconds(raw_end)
    if raw_start is not None and start is None:
        review = INVALID_TIME_OFFSETS
    if raw_end is not None and end is None:
        review = review or INVALID_TIME_OFFSETS
    if isinstance(start, (int, float)) and start < 0:
        start, review = None, review or INVALID_TIME_OFFSETS
    if isinstance(end, (int, float)) and end < 0:
        end, review = None, review or INVALID_TIME_OFFSETS
    return start, end, review


def _character_axis(span: dict[str, Any]) -> tuple[Any, Any, str | None]:
    """The character axis from explicit keys only; the generic pair is not read."""
    review = None
    raw_start = _first_of(_CHAR_START_KEYS, span)
    raw_end = _first_of(_CHAR_END_KEYS, span)
    start = _recorded_int(raw_start)
    end = _recorded_int(raw_end)
    if raw_start is not None and start is None:
        review = INVALID_CHARACTER_OFFSETS
    if raw_end is not None and end is None:
        review = review or INVALID_CHARACTER_OFFSETS
    if isinstance(start, int) and start < 0:
        start, review = None, review or INVALID_CHARACTER_OFFSETS
    if isinstance(end, int) and end < 0:
        end, review = None, review or INVALID_CHARACTER_OFFSETS
    return start, end, review


def classify_span(span: dict[str, Any]) -> str | None:
    """The span's locator kind, for consumers that must name one axis.

    Returns ``TIME``, ``CHAR``, ``PAGE``, ``PRINTED``, ``AMBIGUOUS`` (a
    generic ``start``/``end`` pair no marker resolves), or ``None`` when
    the span carries no locatable bound. An explicit marker always wins;
    explicit unit-named keys resolve next; the generic pair only ever
    resolves to ``AMBIGUOUS``.
    """
    marker = str(span.get("locator_kind") or "").strip().lower()
    if marker in (TIME, CHAR, PAGE, PRINTED):
        return marker
    if _first_of(("time_start", "time_end"), span) is not None:
        return TIME
    if _first_of(_CHAR_START_KEYS + _CHAR_END_KEYS, span) is not None:
        return CHAR
    if _first_of(("start", "end"), span) is not None:
        return AMBIGUOUS
    if _first_of(_PAGE_START_KEYS + _PAGE_END_KEYS, span) is not None:
        return PAGE
    if _first_of(_PRINTED_START_KEYS + _PRINTED_END_KEYS, span) is not None:
        return PRINTED
    return None


def locator_fields(span: dict[str, Any]) -> dict[str, Any]:
    """Kind-aware locator fields for one source span, exactly as recorded.

    The result carries ``locator_kind``, the axis bounds the span
    actually has (``time_*``, ``character_*``, ``physical_page_*``,
    ``printed_*``) and a ``locator_review`` marker when a bound could
    not be interpreted. A time-marked span carries the time axis only:
    its legacy navigation page and generic offsets must not resurface
    as PDF pages or character offsets. An ambiguous generic pair is
    never consumed; the review marker says why the coordinates are
    absent. Values are never rounded, converted between axes, or
    reconstructed.
    """
    kind = classify_span(span)
    fields: dict[str, Any] = {
        "locator_kind": kind if kind in (TIME, CHAR, PAGE, PRINTED) else None,
        "time_start": None,
        "time_end": None,
        "character_start": None,
        "character_end": None,
        "physical_page_start": None,
        "physical_page_end": None,
        "printed_page_start": None,
        "printed_page_end": None,
        "locator_review": None,
    }
    if kind == TIME:
        # The marker resolves the generic keys: on a time span they are
        # seconds, and no other axis may be presented.
        start, end, review = _seconds_axis(span)
        fields["time_start"], fields["time_end"], fields["locator_review"] = start, end, review
        return fields
    # Character offsets come from explicit keys only, with integer
    # discipline; the ambiguous generic pair is never read here.
    char_start, char_end, char_review = _character_axis(span)
    fields["character_start"], fields["character_end"] = char_start, char_end
    # Physical pages and printed labels stay separate axes, carried as
    # recorded for every non-time kind — including ambiguous spans, whose
    # page and printed data is unambiguous even when their generic pair
    # is not.
    fields["physical_page_start"] = _recorded_int(_first_of(_PAGE_START_KEYS, span))
    fields["physical_page_end"] = _recorded_int(_first_of(_PAGE_END_KEYS, span))
    fields["printed_page_start"] = _first_of(_PRINTED_START_KEYS, span)
    fields["printed_page_end"] = _first_of(_PRINTED_END_KEYS, span)
    review = char_review
    if kind == AMBIGUOUS:
        # The generic pair is historical data whose unit is unknown. It
        # surfaces for review instead of being consumed as either axis.
        review = AMBIGUOUS_OFFSETS
    fields["locator_review"] = review
    return fields


def declared_locator_kind(span: dict[str, Any]) -> str | None:
    """The coordinate system a persisted locator dict claims.

    New bindings carry ``locator_kind`` explicitly. A legacy binding
    without the marker declares its system through the fields it
    carries; a locator with no bounds claims none.
    """
    kind = str(span.get("locator_kind") or "").strip().lower()
    if kind:
        return kind
    if span.get("time_start") is not None or span.get("time_end") is not None:
        return TIME
    if any(
        span.get(key) is not None
        for key in ("character_start", "character_end", "char_start", "char_end")
    ):
        return CHAR
    if any(
        span.get(key) is not None
        for key in ("physical_page_start", "physical_page_end", "page", "pdf_page")
    ):
        return PAGE
    if any(
        span.get(key) is not None
        for key in ("printed_page_start", "printed_page_end", "printed_page_label")
    ):
        return PRINTED
    return None