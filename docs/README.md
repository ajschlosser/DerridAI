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

# DerridAI documentation index

This directory is organized by how much a document's content should be
trusted as current behavior:

- **Top level — living documentation.** Architecture, contracts, guides, and
  subsystem references describing what DerridAI does today. If behavior
  changes, these documents change with it.
- **[plans/](plans/README.md) — active plans and trackers.** Work that is
  proposed, in progress, or deliberately paused — including the headless
  corpus CLI contract, whose progress table is part of that same document. A
  plan moves to the archive in the change that completes it.
- **[archive/](archive/README.md) — point-in-time records.** Completed
  migrations, dated handoffs, and audits. They record history and must not be
  read as current behavior.
- **[requirements/](requirements/README.md) — normative product
  requirements.** The traceability corpus, machine-enforced by
  `tests/test_requirements_docs.py`.
- **[notes/](notes/) — release history.** Per-version release notes;
  historical records by convention.

## Living documentation (top level)

| Document                                                                 | Covers                                                                                      |
| ------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------- |
| [ARCHITECTURE.md](ARCHITECTURE.md)                                       | Runtime boundaries, persistence, and data flow for the current release                      |
| [USER_GUIDE.md](USER_GUIDE.md)                                           | Feature and workflow reference for users                                                    |
| [PROJECT_CONTEXT.md](PROJECT_CONTEXT.md)                                 | Scholarly rationale; implemented-versus-intended distinctions                               |
| [CONFORMANCE_REPORTING.md](CONFORMANCE_REPORTING.md)                     | How conformance labels, claim packages, and release dispositions stay within their evidence |
| [GRAPHQL.md](GRAPHQL.md)                                                 | Read-only cELF GraphQL façade                                                               |
| [REALTIME.md](REALTIME.md)                                               | WebSocket notification plane and resynchronization                                          |
| [INGESTION_VALIDATION.md](INGESTION_VALIDATION.md)                       | Source ingestion safety, fidelity, and medium-specific locators                             |
| [PIPELINE_CONFIGURATION_CONTRACT.md](PIPELINE_CONFIGURATION_CONTRACT.md) | Pipeline Studio ↔ application ↔ runner configuration contract                             |
| [METADATA_SCHEMAS.md](METADATA_SCHEMAS.md)                               | Configurable field contracts, profiles, and model guidance                                  |
| [METADATA_MEMORY.md](METADATA_MEMORY.md)                                 | Reviewed precedents and authority boundaries                                                |
| [DOCUMENT_INTELLIGENCE.md](DOCUMENT_INTELLIGENCE.md)                     | Document-scale analysis and the semantic content graph                                      |
| [BROWSER_EMBEDDINGS.md](BROWSER_EMBEDDINGS.md)                           | Browser-native multilingual embeddings                                                      |
| [FIELD_ASSERTION_MIGRATION.md](FIELD_ASSERTION_MIGRATION.md)             | Canonical assertion model (migration complete; the canonical boundary is current contract)  |
| [DESIGN_TOKENS.md](DESIGN_TOKENS.md)                                     | Shared color, typography, and status tokens                                                 |
| [LOCALIZATION_FR_CA.md](LOCALIZATION_FR_CA.md)                           | French (fr-CA) localization standard                                                        |
| [CODE_READABILITY.md](CODE_READABILITY.md)                               | Readability and provenance-preservation conventions                                         |
| [STATIC_ANALYSIS_FOLLOWUPS.md](STATIC_ANALYSIS_FOLLOWUPS.md)             | Current registry of intentional lint/type suppressions                                      |

## Conventions

- Every plan and tracker opens with a `Status:` line stating whether it is
  active, proposed, paused, or completed (with a date).
- Archived documents state the commit or PR they are pinned to and carry no
  current-behavior claims.
- Normative conformance semantics live in [SPECIFICATION.md](../SPECIFICATION.md)
  and the requirements corpus; other documents reference them rather than
  restating them.
