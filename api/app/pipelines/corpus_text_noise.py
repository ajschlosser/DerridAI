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

"""Pipeline adapter for the Corpus Builder text-noise second reader.

During build preparation an optional second reader asks a chat model to
re-score the legibility of each flagged Record's text excerpt. The pipeline
controls only how those calls run (see ``structured_llm_stage``); one session
covers the whole pass and records one trace, like the segmentation second
reader.

Everything else stays domain code outside the pipeline: the deterministic
mid-band that decides which Records to ask about, the excerpt prompt, and the
fusion rule that lets the model only raise the deterministic noise score
(``text_noise.fuse_record_noise``). A failed Record keeps its deterministic
score; an unresolvable pipeline keeps every score and adds one build warning.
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

TEXT_NOISE_FEATURE = "corpus_text_noise"
TEXT_NOISE = StructuredStageFeature(
    feature=TEXT_NOISE_FEATURE,
    purpose="corpus_text_noise",
    strategy="llm.text_noise",
    label="text noise",
)


def compile_text_noise_pipeline(pipeline: PipelineDefinition) -> StructuredStagePlan:
    """Accept: one text-noise stage, optionally escalating to one other provider role."""
    return compile_structured_stage_pipeline(pipeline, TEXT_NOISE)


class TextNoiseSession(StructuredStageSession):
    """One resolved text-noise pipeline used for one pass, recorded as a single trace."""

    @classmethod
    def open(
        cls,
        request: dict[str, Any] | None = None,
    ) -> TextNoiseSession:
        return cls.open_for(TEXT_NOISE, request=request)
