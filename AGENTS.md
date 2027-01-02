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

# AGENTS.md

## Project purpose and authoritative documents

DerridAI is a local-first scholarly research workspace and the reference implementation of cELF. It supports source acquisition, corpus construction, human review, publication, search, and evidence-grounded research. A reviewer must be able to trace a claim back to its evidence and distinguish what the source says from what a model inferred or a person confirmed.

Start with the [README](README.md). For the behavior you are changing, consult the relevant authority:

- [SPECIFICATION.md](SPECIFICATION.md) defines the normative cELF information model, invariants, and conformance profiles. Read the applicable requirements in Appendix B before changing a cELF contract.
- [Product requirements](docs/requirements/README.md) define DerridAI behavior and acceptance criteria. DerridAI may impose stricter safeguards than a profile requires.
- [Architecture](docs/ARCHITECTURE.md) describes implementation boundaries, persistence, and runtime behavior. Follow the focused contracts it references.
- The [user guide](docs/USER_GUIDE.md) describes current workflows. [Project context](docs/PROJECT_CONTEXT.md) explains the scholarly rationale and includes intended capabilities.
- [CONTRIBUTING.md](CONTRIBUTING.md) covers setup, commands, and CI. Use the [backend](tests/README.md) and [frontend](web/tests/README.md) test guides to select coverage.

Verify implemented behavior against code and tests. If implementation and requirements differ, identify the discrepancy explicitly. Preserve applicable conformance requirements when fixing the implementation. Do not weaken the specification to accommodate a bug.

## Collaboration and change discipline

- **Use the existing checkout.** Do all DerridAI work in the checkout provided by the working directory of OpenCode or whichever process launched you. Never create a separate clone, copy, or Git worktree for your own workspace. If the checkout is missing, stop and notify the user.
- Inspect the working tree and relevant diffs before editing. Other contributors and agents may be working concurrently. Preserve unrelated work, including untracked files. Never reset or overwrite someone else's changes.
- If local changes prevent you from safely creating or switching to the required branch, **stop and notify the user**. Report the current branch, intended branch, and blocking paths. Do not stash, commit, discard, or move changes to force the switch. Wait for instructions.
- Keep changes focused. Coordinate edits to schemas, migrations, prompts, generated artifacts, translations, and release metadata. Resolve conflicts by checking behavior and provenance on both sides.
- Version persisted contracts, prompts, and schemas when their semantics change. Plan compatibility and migration for existing data. Document intentional breaks.
- Use the repository owner’s commit identity, Aaron Schlosser, PhD <aaron@aaronschlosser.com>. Commit only when asked. Never push or force-push without explicit authorization.

### Working efficiently

- Inspect relevant code and tests with targeted searches and bounded output. Revisit large files only when changes or unresolved questions warrant it.
- Batch related edits and checks where practical. Investigate failures before repeating unchanged checks.
- Preserve decisions, open questions, and validation results in handoffs. Give correctness and complete verification priority over token savings.

### Development-stage compatibility policy

DerridAI is under active development, has not reached a stable
public release, and has no active users. Only the latest application
version and current canonical data contracts are supported. There is
no need to remain compatible with a prior release or even with the
commit immediately before HEAD: the owner typically tests from a clean
state, so no migration path for older artifacts is required.

- Do not introduce backward-compatibility layers, legacy readers,
  migration bridges, deprecated aliases, transitional schemas,
  dual-read/dual-write mechanisms, or compatibility shims unless
  explicitly requested by the repository owner.
- Owner ruling (D19/D22, 2027-01-02): remove the v1
  `CorpusProcessingConfig` run-config adapter and the legacy plaintext
  `.jsonl` publication reader. Accept only the current compressed
  `.jsonl.zst` ledger format and the current v2 run envelope, and
  reject anything else clearly. Do not keep these as compatibility
  shims.
- When changing a contract, update its producers, consumers,
  documentation, fixtures, and tests together.
- Remove superseded implementations when replacing them.
- Prefer clean, intentional breaking changes during development.
- Disposable caches and derived artifacts may be invalidated and
  recomputed when their contracts change.
- Version cache keys and semantic contracts where necessary to
  prevent stale or incorrect reuse.
- Never silently reinterpret incompatible authoritative data.
  Report incompatibility clearly. Do not automatically delete
  or overwrite user-authored or scholarly data.
- Maintain current cELF compliance, provenance, durability,
  integrity, and reproducibility requirements.
- Do not add regression tests solely to preserve obsolete behavior.

This policy takes precedence over general recommendations to
maintain compatibility with earlier application versions.

## cELF conformance and scholarly safeguards

Use the [invariants and profile matrix](SPECIFICATION.md#required-invariants-and-profile-applicability) when reviewing a change. Pay particular attention to these failure modes:

- **Loss of documentary identity.** Preserve source coverage through segmentation and make text transformations auditable. Resolve evidence through its authoritative locator, including direct source spans. Pin the applicable revision when changes can affect evidence. Surface stale bindings instead of silently substituting newer text.
- **False attribution.** Derrida may state another philosopher's position in his own voice. Preserve distinctions among author, speaker, quoted speaker, and position holder where applicable. Keep editorial and translation material identifiable. Preserve negation, qualifications, and exact quotations.
- **False certainty.** Keep derivation, evaluation, authority, and value status distinct. Follow CORE-ID-017 for omitted, unavailable, and numeric confidence. A missing model response cannot establish confirmed absence. Keep unresolved results and failures visible to reviewers.
- **Unsupported claims.** Retrieved passages, prior answers, and conversational context do not establish support by themselves. Preserve structured evidence bindings independently of citation formatting. Derive available citation facts deterministically from authoritative metadata. Report missing facts. Never invent evidence, quotations, pages, or citations.

## DerridAI implementation constraints

### Sources, builds, and review

- Treat uploaded and remote content as inert. Never execute embedded code or active objects. Bound downloads, expansion, parsing, media decoding, and transcription before expensive work. Preserve original extraction, extractor provenance, and subsequent human revisions separately. Use locators appropriate to the medium.
- Build and Review can overlap. Before applying background results, recheck Record identity, revision, text, and source bindings. Merge only the intended changes and preserve intervening reviewer edits. Reviewer-confirmed structure takes precedence over inference.
- Keep deterministic and model proposals inspectable. Populate valid non-empty proposals for review without treating population as verification. Reserve `autofilled=true` for the calibrated policy, including evidence and reviewer-precision gates.
- Keep canonical scholarly state authoritative. Chroma, embeddings, NLP annotations, and semantic indexes are rebuildable projections. Invalidate text-bound annotations when reviewed text changes. Keep provider annotations out of canonical publication JSONL. Corpus builds must never download model weights.
- Distinguish observational graph edges from asserted semantic relations. Preserve disputed and unreviewed occurrences in aggregates. Apply blind second-opinion restrictions before producing graphs, exports, or other projections.

### Models, pipelines, and Research

- Route JSON-object tasks through `structured_completion.complete_structured_json` or `rag.structured_chat_complete`. Use shared parsing, retry, and token-budget policy. Never repair truncated output. Validate schemas, vocabularies, and evidence before accepting model output. Keep provider-specific behavior behind the provider and transport boundaries.
- Keep reviewed metadata exemplars separate from Research response and claim memory. Never promote unreviewed output into trusted precedent. Reuse confirmed absence only with an explicit reviewed decision and bound source evidence.
- Run migrated features through their assigned pipeline. Resolve immutable pipeline ID, version, and content hash. Execute only registered server strategies. Make fallback paths explicit. Tuning must preserve authorization, scholarly validation, and reviewer decisions.
- Check `pipelines/contracts.py`, `pipelines/wiring.py`, and the registered adapter before changing bindings. Keep wiring changes inspect-only unless the adapter declares `honours_bindings` and executes the resolved wiring. Use `wiring.rewired_warnings` for those adapters’ traces. Allow constants only on declared tuning ports. They may narrow request limits but must never raise them or weaken safeguards. Omit empty `inputs` and absent binding `value` fields from serialization to preserve recorded pipeline hashes.
- Keep traces bounded and free of source text, prompts, responses, secrets, and sealed values. Preserve run identity, warnings, and reproducibility information. Attach grades to their run and identify the grader model. Warn on self-grading.
- Enforce thread ownership server-side and one active turn per thread. Keep thread, turn, attempt, job, and saved-response identities distinct. Preserve attempt-specific context snapshots across retries. Distinguish history selected for a turn from history actually sent to a model. Thread deletion must preserve independent saved responses and scholarly provenance.

### Access, transport, and operations

- Enforce permissions, ownership, and disclosure limits at the API boundary. Preserve researcher-safe text projections. Allow authorized actions such as managing personal threads and writing annotations without granting broader corpus-editing rights. Scope cached results to the authorized account and discard stale responses after access changes.
- REST owns commands. [GraphQL](docs/GRAPHQL.md) is query-only, with explicit permissions per root field. Share reads through `celf_queries/`. [WebSockets](docs/REALTIME.md) carry bounded notifications. Re-fetch authorized state after invalidation or reconnect. Keep job managers independent of realtime transport.
- Use narrow request schemas and sparse updates. Make long operations cancellable and observable. Respect provider concurrency limits. Checkpoint jobs durably and reconcile interrupted jobs and turns on restart without silently replaying work.
- Apply retention only to explicitly registered operational stores. Protect active work, dependency pins, and canonical scholarly state. Delete through owning managers. Report caps that protected records prevent meeting.
- Use one Chroma writer per persistence path. Keep the response cache separate from corpus collections and Research memory. Never log or commit credentials, provider secrets, sensitive backups, or runtime data.

### User interface

- Add user-facing strings to both English (`en-US`) and Canadian French (`fr-CA`) in the relevant locale modules. Match keys and placeholders. Avoid hard-coded UI strings.
- Meet WCAG 2.2 AA in both themes. Preserve keyboard operation, visible focus, semantic status announcements, responsive layouts, and the 12px minimum type size. Use [design tokens](docs/DESIGN_TOKENS.md) for color, typography, status, and surfaces. Keep overlays opaque and glass at least 90% opaque.
- Add or update Storybook stories for components and test behavior with keyboard and accessibility checks.

## Repository navigation

- `api/app/` contains the FastAPI backend. Start at `application.py` for composition and `routers/` for endpoints. Keep domain logic outside transports.
- Follow `source_*`, `corpus_*`, and `metadata_*` for ingestion and review; those prefixes now live in the `source/`, `corpus/`, and `metadata/` packages, with Research in `research/`. Corpus Capture uses `jobs/job_capture.py` and the flat `capture_store.py`. Put job behavior in its owning `job_*.py` manager. The `jobs/` package's `__init__.py` (formerly `jobs.py`) is the compatibility layer.
- For Research, start with `routers/research_threads.py`, `research_thread_store.py`, `research_context.py`, `job_rag.py`, and `rag.py`. Check `researcher_view.py` for disclosure rules and `pipelines/` for execution contracts.
- `web/src/` contains the Vue and TypeScript application. Follow views and components into composables, Pinia stores, domain modules, and API clients. Check shared SDK and publication-site consumers when changing interfaces.

## Validation and contribution workflow

Install hooks once per clone with `sh scripts/install-git-hooks.sh`. Use the project virtual environment. Run focused checks while editing and add regression coverage for changed behavior. Test outcomes and contracts. Avoid assertions that merely search documentation or source text.

Before opening or updating a PR, integrate current `origin/master` and run `scripts/preflight.sh` from the repository root. The pre-push hook runs the same script on every push; treat a green local gate as the minimum bar for pushing, and never bypass the hooks without an explicit owner decision. Set `PYTHON` to the project interpreter if needed. Use `python scripts/preflight_plan.py --format json <paths...>` to inspect check selection.

The gate is slow when a change touches the frontend — the browser suites alone can run for several minutes — so let it finish and keep its full output. Launch it in the background with all output redirected to a log file instead of watching a truncated stream, and do not put a hard timeout on it: a timeout that fires mid-run kills the gate and destroys the work in flight. When it fails, the cause is usually below the last passing step, so read the end of the log file to diagnose rather than re-running the whole gate to find out why. Never pipe a long gate through `tail` or `head` to watch it; a cut-off view of a failure hides the reason.

- Follow CONTRIBUTING for the broad pytest run. Run the focused REST and GraphQL contract suites separately for transport changes.
- From `web/`, select the relevant type checks, Vitest tests, builds, and Storybook checks. The full build includes SDK, site, packaging, and application work. Playwright, legacy characterization, and accessibility suites have separate commands. Local preflight runs the browser suites when the diff flags them; publication Docker acceptance stays in CI.
- Regenerate schema and pipeline fixtures with `scripts/export_graphql_schema.py` and `scripts/export_pipeline_catalog_fixture.py` as applicable. Run `npm run codegen` from `web/` when GraphQL schema or client operations change. Verify with `npm run codegen:check`. Never hand-edit generated output.
- When porting an imperative dialog to Vue, retire its legacy snapshot, update `nonSnapshotScenarios` in `web/scripts/check-legacy-snapshots.mjs`, and cover behavior directly. Investigate unexpected baseline changes before updating snapshots.
- Format every changed Prettier-owned file, including Markdown. Stage by path. Exclude build output, caches, dependencies, and test results. Bypass hooks only by explicit owner decision and still run applicable CI checks.
- Report checks run, failures, and checks omitted. For authorized pushes, inspect the complete CI result and fix related failures together before pushing again.

## Release and documentation obligations

- Preserve the project's copyright and AGPL headers and follow existing header conventions in new source files.
- Update current documentation with behavior changes. Keep release history in `docs/notes/<version>.md`. Avoid one-off progress files. Treat versioned status documents as historical records.
- For a release, synchronize version and codename across `web/package.json`, `api/app/config.py`, `web/index.html`, and the README. Begin the release note after its header with `# <version> — <codename>`, then a summary, changes, and a `## Validation` section recording actual results. Run `tests/test_release_consistency.py`.
- Require passing production frontend, Storybook, and Docker builds before declaring release readiness. Never move an existing release tag. Report an unpushed or missing tag as unfinished release work.

When authorized to tag and push, verify that `HEAD` is the release bump commit, `VERSION` matches its `APP_VERSION` without a leading `v`, and `NAME` matches the release codename. Confirm the tag is unused locally and on the remote, then run

```bash
git tag -a "v$VERSION" -m "$VERSION - $NAME" &&
  git push origin "v$VERSION"
```
