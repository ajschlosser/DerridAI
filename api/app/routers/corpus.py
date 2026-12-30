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

from __future__ import annotations

import logging

from fastapi import (
    APIRouter,
)

from .corpus_build import router as corpus_build_router
from .corpus_diagnostics import router as corpus_diagnostics_router
from .corpus_metadata import router as corpus_metadata_router
from .corpus_publication import router as corpus_publication_router
from .corpus_review import router as corpus_review_router
from .corpus_segmentation import router as corpus_segmentation_router
from .corpus_semantics import router as corpus_semantics_router
from .corpus_setup import router as corpus_setup_router

logger = logging.getLogger(__name__)
router = APIRouter(tags=["corpus-builder"])
router.include_router(corpus_setup_router)
router.include_router(corpus_segmentation_router)
router.include_router(corpus_build_router)
router.include_router(corpus_metadata_router)
router.include_router(corpus_review_router)
router.include_router(corpus_semantics_router)
router.include_router(corpus_publication_router)
router.include_router(corpus_diagnostics_router)
