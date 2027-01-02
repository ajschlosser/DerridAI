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

# Static-analysis follow-ups

This is the current registry for intentional Ruff, mypy, ESLint, and TypeScript debt that remains visible in source/config suppressions. It is not a snapshot of line numbers from a past release.

When adding a suppression, give it a narrow reason and either attach it to an existing item below or add a new tracked item. When the underlying debt is removed, remove both the suppression and the registry item.

## Backend

- **SA-01 — legacy compact Python statements.** Expand E701/E702-style compact statements module-by-module with behavior-preserving diffs rather than mixing repository-wide formatting into feature work. The `corpus_segmentation.py` tranche is complete and its Ruff exemption has been removed; the `auth.py`, `bibliography.py`, and `llm_tools.py` tranche (2027-01-02) followed the same pattern. Remaining exempt modules are listed directly in `ruff.toml`.
- **SA-02 — strict optional typing.** `mypy.ini` still has `strict_optional = False`; enable it only after nullable dictionary/payload boundaries are explicitly typed.
- **SA-07 — enrichment/checkpoint contracts.** Continue replacing broad dictionary payloads in enrichment/checkpoint orchestration with precise typed models where doing so clarifies real boundaries.
- **SA-18 — strict zip checks.** Enable Ruff `B905` only where equal-length invariants have been established; do not mechanically add `strict=True` to code whose truncation semantics are intentional.
- **SA-19 — Python formatting.** Apply `ruff format` in reviewed module-sized tranches together with SA-01 cleanup rather than as a noisy whole-repository rewrite.
- **SA-20 — remaining test style.** The `tests/` tree keeps broad per-file-ignores (E401, E402, E701, E702, E731, Bugbear, Bandit) because tests import the app after conftest sets storage paths, and some compact statements survive from the same SA-01 pass. Bugbear/Bandit land on `api/app` first; the remaining test style is cleaned in SA-01-style tranches afterwards.

Completed 0.61-era typing items and the old `main.py`-specific debt are preserved in git/release history and are no longer listed as open work.

## Frontend

- **SA-10 — remaining legacy compatibility code.** The `web/src/runtime/` directory was retired on
  2026-10-04 and its compatibility surface now lives in `web/src/domain/` (`legacyApi`,
  `legacyCompat`, `legacyDomListeners`, `legacyClickDelegation`, and the `shared*` modules).
  Remove unused compatibility exports/callbacks only after tracing bridge/event consumers and
  preserving characterization coverage. (Review note 2026-12-27: item previously said "runtime
  compatibility code"; re-pointed after the directory retirement.)
- **SA-12 — best-effort browser fallbacks.** Audit persistence/refresh/clipboard/teardown catches. User-relevant failures should be actionable; genuinely harmless cleanup failures may remain suppressed with a local explanation.
- **SA-13 — unused setup bindings.** Remove compatibility bindings as their owning workflows become Vue/domain-owned instead of disabling the rule broadly.
- **SA-14 — legacy regex/string escapes.** Simplify only with fixtures that pin matching/serialization semantics.
- **SA-15 — OCR Unicode character classes.** Verify character-class changes against real extraction/text-cleanup fixtures before changing semantics.
- **SA-16 — sparse Storybook fixtures.** Replace repeated `as any` story fixtures with reusable typed partial-data builders where that reduces noise without forcing stories to fabricate irrelevant domain state.

The former SA-11 “missing runtime symbol” inventory is retired: those exact names/locations no longer describe current source. A new undefined/stale-reference defect should fail lint/typecheck or receive a new issue tied to its current code path rather than resurrecting the historical item.

## Gate ownership

- Ruff is configured in `ruff.toml`.
- mypy is configured in `mypy.ini`.
- frontend lint/type gates are defined in `web/package.json` and TypeScript/ESLint config.
- repository-wide Prettier ownership is defined by `web/package.json`, `web/.prettierrc`, and the root `.prettierignore`; generated legacy DOM snapshots are excluded because formatting would alter characterization baselines.
- CI orchestration and path/shard behavior live in `.github/workflows/frontend.yml`.
- Accessibility regressions belong to Playwright/axe and focused semantic tests, not static-analysis suppressions.

Do not copy the historical suppression/line-number inventory back into this file; source-local comments are the precise location record and git history preserves the original audit.
