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

"""Realtime notification for vector-collection mutations.

Why: every mutation that can change the collection listing or the
corpus-derived caches must tell realtime clients to refetch, and the
cache-invalidation rule is subtle - response-cache writes are operational
state and must keep the Research inventory caches warm. One decorator keeps
that rule in a single place instead of at every call site.

How: _notes_collection_change wraps a store method. After the wrapped call
it clears the corpus-derived caches (unless the mutation targets the
response cache) and notes the affected resources on the operation-events
bus. chroma_store and the chroma seam modules import it from here.
"""

from __future__ import annotations

import functools

from . import operation_events


def _notes_collection_change(*extra_resources: str):
    """Tell realtime clients that the vector-collection listing may be stale (key only, no values).

    ``extra_resources`` are noted too. A mutation addressed to the Response Library cache
    collection also notes ``response_library``.
    """

    def decorate(method):
        @functools.wraps(method)
        def wrapper(self, *args, **kwargs):
            target = args[0] if args else kwargs.get("name", kwargs.get("store"))
            response_cache_target = target in {
                "_response_cache",
                "derridai_response_cache",
            }
            try:
                result = method(self, *args, **kwargs)
            finally:
                # Response Library writes are operational state, not corpus
                # mutations. Clearing corpus-derived Research caches here made
                # every completed RAG run invalidate the Work/author inventory
                # it had just built, forcing the next run to rescan all corpus
                # metadata. Keep those caches warm across response-cache writes.
                if not response_cache_target:
                    inventory_cache = getattr(self, "_research_filter_cache", None)
                    if isinstance(inventory_cache, dict):
                        inventory_cache.clear()
                    scope_cache = getattr(self, "_research_scope_cache", None)
                    if isinstance(scope_cache, dict):
                        scope_cache.clear()
                    self._research_filter_epoch = (
                        getattr(self, "_research_filter_epoch", 0) + 1
                    )
            # Record-size samples are corpus-derived too. A response cache write
            # cannot change them and must not force another corpus sample.
            if not response_cache_target:
                size_cache = getattr(self, "_record_size_cache", None)
                if isinstance(size_cache, dict):
                    size_cache.clear()
            operation_events.note_resource_changed("vector_collections")
            for resource in extra_resources:
                operation_events.note_resource_changed(resource)
            if target == "_response_cache":
                operation_events.note_resource_changed("response_library")
            return result

        return wrapper

    return decorate
