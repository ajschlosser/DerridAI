<!--
This file is part of DerridAI, a cELF-compliant research workspace
Copyright © 2026  Aaron John Schlosser, PhD

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU Affero General Public License as
published by the Free Software Foundation, either version 3 of the
License, or (at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU Affero General Public License for more details.

You should have received a copy of the GNU Affero General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>.
-->

# Archived documents

Everything here is a point-in-time record: a completed migration, a dated
handoff, or an audit pinned to a specific commit. These documents explain
how work reached its current state. They do not describe current behavior,
and where they conflict with the [living documentation](../README.md),
ARCHITECTURE.md, or the requirements corpus, the living sources win.

They are kept for provenance — release reviewers and future maintainers
sometimes need to know why a decision was made or what a branch intended —
not as references for implementation work.

| Document                                                                                   | Archived as                                                                                          |
| ------------------------------------------------------------------------------------------ | ---------------------------------------------------------------------------------------------------- |
| [RESEARCH_THREADS_IMPLEMENTATION_PLAN.md](RESEARCH_THREADS_IMPLEMENTATION_PLAN.md)         | Completed — threaded Research shipped; current turn/attempt fencing is documented in ARCHITECTURE.md |
| [SOURCEUNIT_PUBLICATION_FINALIZATION_PLAN.md](SOURCEUNIT_PUBLICATION_FINALIZATION_PLAN.md) | Completed — PR #532 merged                                                                           |
| [PROGRESSIVE_LOADING_UX_PLAN.md](PROGRESSIVE_LOADING_UX_PLAN.md)                           | Completed — merged 2026-10-06                                                                        |
| [PROGRESS.md](PROGRESS.md)                                                                 | Checkpoint pointer for the progressive-loading plan (2026-10-06)                                     |
| [METADATA_SCHEMAS_REFACTOR.md](METADATA_SCHEMAS_REFACTOR.md)                               | Completed — implementation done, validation green                                                    |
| [FRONTEND_STATE_OWNERSHIP_MIGRATION.md](FRONTEND_STATE_OWNERSHIP_MIGRATION.md)             | Completed — implemented and merged (PR #584 era)                                                     |
| [SETTINGS_OVERVIEW_REFACTOR.md](SETTINGS_OVERVIEW_REFACTOR.md)                             | Completed — merged (PR #449); residual phases finished per the document's final update               |
| [PIPELINE_MIGRATION_HANDOFF.md](PIPELINE_MIGRATION_HANDOFF.md)                             | Handoff pinned to master @ 6632098 (2026-09-29)                                                      |
| [PIPELINE_STUDIO_BUILDER_HANDOFF.md](PIPELINE_STUDIO_BUILDER_HANDOFF.md)                   | Handoff pinned to PRs #368–#375, all merged (2026-10-01)                                             |
| [RETRIEVAL_RERANKING_LLM_AUDIT.md](RETRIEVAL_RERANKING_LLM_AUDIT.md)                       | Audit pinned to its stated master commit                                                             |
