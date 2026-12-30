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

"""Corpus API façade: composition of the per-workspace routers.

The corpus API once lived in this module as a single router holding all
112 handlers. It is now composed from per-workspace routers — setup
(acquisition and the pre-build asset lifecycle), segmentation, build
lifecycle, metadata, review, semantic projections, publication, and
diagnostics — with the helpers they share in ``corpus_common``. This
module mounts them in workspace order under the single
``corpus-builder`` tag the OpenAPI document and the admin-only route
policy expect; ``application.py`` mounts this router unchanged.

The URL contract is pinned by ``tests/test_corpus_route_table.py``:
every method, path, handler name, and deprecation flag must survive any
recomposition. Sub-routers stay untagged on purpose — FastAPI applies
the façade's tag to included routes when the OpenAPI document is
built, and tagging both would duplicate it.
"""

from __future__ import annotations

from fastapi import APIRouter

from .corpus_build import router as corpus_build_router
from .corpus_diagnostics import router as corpus_diagnostics_router
from .corpus_metadata import router as corpus_metadata_router
from .corpus_publication import router as corpus_publication_router
from .corpus_review import router as corpus_review_router
from .corpus_segmentation import router as corpus_segmentation_router
from .corpus_semantics import router as corpus_semantics_router
from .corpus_setup import router as corpus_setup_router

router = APIRouter(tags=["corpus-builder"])
router.include_router(corpus_setup_router)
router.include_router(corpus_segmentation_router)
router.include_router(corpus_build_router)
router.include_router(corpus_metadata_router)
router.include_router(corpus_review_router)
router.include_router(corpus_semantics_router)
router.include_router(corpus_publication_router)
router.include_router(corpus_diagnostics_router)
