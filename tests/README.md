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

# Backend test suite

Run from the repository root after installing `api/requirements-dev.txt` as described in [CONTRIBUTING.md](../CONTRIBUTING.md). The normal backend regression run excludes the two frontend/backend contract files because CI owns them as focused gates:

```bash
python -m compileall -q api/app
pytest -q -n auto --dist=worksteal \
  --ignore=tests/test_frontend_api_contract.py \
  --ignore=tests/test_frontend_graphql_contract.py

pytest -q -m contract tests/test_frontend_api_contract.py tests/test_frontend_graphql_contract.py
```

The tests need no Docker, Ollama, GPU, or real ChromaDB. Files that import `app.corpus.corpus_builder`, `app.chroma_store`, or `app.rag` install a stub `chromadb` (or `app.rag`) module first. Under pytest-xdist, each worker receives its own temporary storage root so SQLite, filesystem corpus state, and embedded-vector paths cannot collide.

## Test taxonomy

The test architecture mirrors the boundaries it protects:

```mermaid
flowchart LR
    Backend["api/app"]
    Frontend["web/src"]

    Pytest["tests/<br/>pytest regression + contract + integration"]
    Vitest["web/tests/frontend<br/>Vitest + Vue Test Utils"]
    Browser["web/tests/e2e<br/>Playwright + axe"]
    CI["Ownership-aware CI gates"]

    Backend --> Pytest
    Frontend --> Vitest
    Frontend --> Browser
    Pytest --> CI
    Vitest --> CI
    Browser --> CI
```

Frontend test placement is documented in [`web/tests/README.md`](../web/tests/README.md), with focused maps for [Vitest](../web/tests/frontend/README.md) and [Playwright](../web/tests/e2e/README.md).

DerridAI separates tests by the kind of boundary they exercise rather than by release number:

| Category         | Pytest marker / frontend command                     | Purpose                                                                                                                  |
| ---------------- | ---------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------ |
| Unit             | `unit` / `npm run test:unit`                         | Fast deterministic domain, component, store, and helper behavior.                                                        |
| Regression       | unmarked existing pytest suite                       | Broad historical regression coverage; retained without falsely relabeling persistence/route tests as pure units.         |
| Contract         | `contract`                                           | Stable compatibility boundaries. The frontend/FastAPI route-and-method contract is enforced here.                        |
| Integration      | `integration`                                        | Multiple real application subsystems exercised together. Use this only when a fake would hide the behavior being tested. |
| Characterization | `characterization` / `npm run test:characterization` | Behavior-preservation tests for legacy/refactoring-sensitive surfaces, including the legacy DOM baseline.                |
| Workflow         | `npm run test:workflow`                              | Browser-level user workflows against built Storybook and the production Vue app.                                         |
| Accessibility    | `npm run test:accessibility`                         | WCAG-oriented Storybook scans; PRs use a representative matrix, while master/global-a11y changes run the full catalogue. |
| Slow             | `slow`                                               | Orthogonal marker for intentionally expensive backend cases.                                                             |

Pytest uses strict marker registration. Add a category deliberately when a test crosses a boundary; do not use markers to hide flaky tests. The PR backend gate runs all non-contract backend tests in parallel, while the API contract has its own focused gate. Frontend PR unit coverage runs changed tests plus Vitest's dependency-related tests; master and test-infrastructure changes run the complete unit suite. Legacy DOM characterization, SDK/package validation, publication acceptance, composed browser workflows, and Storybook accessibility are separate ownership gates so an unrelated change does not re-run them.

## How to read a test file

Every file starts with a module docstring saying **what area it covers, why it exists, and how it tests it**. Every test function then has a docstring with the specific scenario and, where it is not obvious, the reason the behavior matters. Helper functions and fake classes are documented too.

## Naming

File names describe the behavior under test (for example `test_review_queues.py`, `test_boundary_adjudication.py`); they do not encode a release. Add a test to the file for its subject, or create a new topical file.

## Areas

| Area                                         | Files                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| -------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Corpus Builder: segmentation and topology    | `test_corpus_build_resilience`, `test_segmentation_default_keep`, `test_segmentation_candidates`, `test_record_topology`, `test_boundary_suspects_and_undo`, `test_boundary_adjudication`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| Corpus Builder: metadata, provenance, review | `test_hybrid_metadata`, `test_profile_identity_and_metadata_gating`, `test_primary_text_editing`, `test_review_decisions`, `test_review_queues`, `test_metadata_stage_checkpoints`, `test_human_overrides_and_reruns`, `test_human_metadata_ownership`, `test_bulk_review_during_enrichment`, `test_metadata_constraints`, `test_editorial_memory_and_provider_switch`, `test_corpus_provider_credentials`, `test_reviewer_document_structure`, `test_confident_autofill`, `test_metadata_schema`, `test_run_guidance`, `test_metadata_exemplar_projection`, `test_progressive_metadata_exemplars`, `test_progressive_metadata_retrieval`, `test_unified_memory_provenance`, `test_metadata_memory_inspector` |
| Corpus Builder: text, layout, publication    | `test_semantic_atoms_and_mla_citations`, `test_source_quality_and_publication_schema`, `test_publication_lifecycle`, `test_text_cleanup_and_adaptive_enrichment`, `test_verse_cleanup_and_rejected_records`, `test_document_layout`                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| Failure handling                             | `test_failure_visibility`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| Authentication, roles, researcher policy     | `test_roles_and_rag_request_validation`, `test_researcher_profile_generation_options`, `test_auth_hardening`, `test_researcher_rag_profile`, `test_researcher_text_policy`, `test_content_filter_false_positives`, `test_language_content_policy`, `test_researcher_route_policy`                                                                                                                                                                                                                                                                                                                                                                                                                             |
| Persistence and vector store                 | `test_sqlite_persistence`, `test_collection_name_schema`, `test_packet_reduction`, `test_chroma_connection`, `test_chroma_embedding_profiles`, `test_system_chroma_console`, `test_system_metadata_exemplars`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| Languages and translation                    | `test_locale_dictionaries`, `test_language_translation_validation`, `test_language_translation_resume`, `test_language_translation_repair`, `test_locale_and_accessibility_floor`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| Release housekeeping                         | `test_release_consistency`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |

## Conventions

- Test behavior, not source text. A few older tests still check that a hook exists in a source file; their docstrings say so.
- Do not hard-code the release version in tests; `test_release_consistency.py` is the one place that checks version agreement. Tests that pin the corpus _profile_ or _prompt_ version ids (for example `test_profile_and_prompt_ids_are_pinned`) do so deliberately, and must be updated when those ids are bumped.
- Prefer temporary directories (`tmp_path`) and monkeypatching over real services.
- Keep fixture/helper names descriptive. A test should make the scenario, stimulus, and expected invariant legible without reverse-engineering generic variables such as `x`, `data`, or `result`.
- Comment non-obvious fixture construction (revision lineage, provenance/evidence graphs, async ordering), not routine Arrange/Act/Assert steps.
- `tests/fixtures/` holds JSON inputs (for example `corpus_builder/topology_cases.json`). Add a case there to extend coverage without new test code.
