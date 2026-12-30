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

"""Pipeline adapter for Corpus Builder page-marker choices during source ingestion.

When deterministic page-number detection finds no printed sequence, ingestion
asks a chat model which candidate lines are printed page numbers. The pipeline
controls only how that call runs (see ``structured_llm_stage``).

Everything else stays domain code outside the pipeline: candidate listing, the
prompt, and the deterministic verification that a chosen sequence is a
plausible increasing page run (``page_markers.detect_with_llm``). Any failure
here, including an unresolvable pipeline, propagates to the ingestion caller,
which keeps the deterministic detection result and records why the model pass
failed; page numbering never rests on a model answer alone.
"""

from __future__ import annotations

from typing import Any

from .models import PipelineDefinition
from .structured_llm_stage import (
    StructuredStageFeature,
    StructuredStagePlan,
    StructuredStageSession,
    compile_structured_stage_pipeline,
)

PAGE_MARKER_FEATURE = "corpus_page_markers"
PAGE_MARKER_CHOICE = StructuredStageFeature(
    feature=PAGE_MARKER_FEATURE,
    purpose="corpus_page_markers",
    strategy="llm.page_marker_choice",
    label="page marker choice",
)


def compile_page_markers_pipeline(pipeline: PipelineDefinition) -> StructuredStagePlan:
    """Accept: one page-marker-choice stage, optionally escalating to one other provider role."""
    return compile_structured_stage_pipeline(pipeline, PAGE_MARKER_CHOICE)


class PageMarkerChoiceSession(StructuredStageSession):
    """One resolved page-marker pipeline used for one detection, recorded as its own trace."""

    @classmethod
    def open(
        cls,
        request: dict[str, Any] | None = None,
    ) -> PageMarkerChoiceSession:
        return cls.open_for(PAGE_MARKER_CHOICE, request=request)
