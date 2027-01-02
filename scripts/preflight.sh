#!/bin/sh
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

#
# Change-aware merge-readiness gate. Run it by hand (`scripts/preflight.sh`) or let
# `.githooks/pre-push` run it. The frontend browser suites run locally when the
# change plan flags them, so a push discovers failures here instead of in CI;
# publication Docker acceptance needs Docker and stays in CI.
# Set DERRIDAI_SKIP_PREFLIGHT=1 to bypass (CI will still enforce everything).
set -u

ROOT=$(git rev-parse --show-toplevel)
cd "$ROOT" || exit 1
# Hooks can supply a relative GIT_DIR; let Git rediscover this worktree after
# frontend gates change directory, rather than resolving it against web/.
unset GIT_DIR GIT_WORK_TREE
BASE_REF=${DERRIDAI_BASE_REF:-origin/master}
fail=0
say() { printf 'preflight: %s\n' "$*" >&2; }
gate() {
  name=$1
  shift
  say "running $name"
  "$@" || {
    say "$name failed"
    fail=1
  }
}
web_gate() {
  name=$1
  shift
  say "running $name"
  (cd web && "$@") || {
    say "$name failed"
    fail=1
  }
}

git fetch -q origin master 2>/dev/null || say "could not fetch origin/master; freshness check skipped"
if ! git rev-parse -q --verify "$BASE_REF" >/dev/null; then
  say "no $BASE_REF; nothing to compare against"
  exit 0
fi
MERGE_BASE=$(git merge-base HEAD "$BASE_REF")
CHANGED=$(git diff --name-only --diff-filter=d "$MERGE_BASE" HEAD)
PY=${PYTHON:-python}
PLAN=$(printf '%s\n' "$CHANGED" | "$PY" scripts/preflight_plan.py --format shell) || {
  say "could not derive the change-impact plan"
  exit 1
}
eval "$PLAN"

say "plan: backend=$BACKEND frontend=$FRONTEND unit=$FRONTEND_UNIT build=$FRONTEND_BUILD sdk=$SDK storybook=$STORYBOOK e2e=$E2E a11y=$A11Y legacy=$LEGACY contract=$CONTRACT publication=$PUBLICATION prereq_sb=$PREREQ_STORYBOOK prereq_app=$PREREQ_APP"

# 1. Freshness: CI tests the merge with master, so a stale branch is tested against a tree
#    the author never ran.
behind=$(git rev-list --count "HEAD..$BASE_REF")
if [ "$behind" -gt 0 ]; then
  say "branch is $behind commit(s) behind $BASE_REF. Merge or rebase it, then re-run the tests:"
  say "  git merge $BASE_REF"
  fail=1
fi

# 2. Files that must never be committed (build output, caches, dependencies).
bad=$(git diff --name-only --diff-filter=A "$MERGE_BASE" HEAD | grep -E '(^|/)(node_modules|dist|storybook-static|test-results|playwright-report|\.pytest_cache|__pycache__)/' || true)
if [ -n "$bad" ]; then
  say "build output or caches are committed; unstage them (git rm -r --cached <path>):"
  printf '%s\n' "$bad" | head -10 >&2
  fail=1
fi

# 3. Prettier on exactly the files CI checks (changed, supported text formats).
PRETTIER=web/node_modules/.bin/prettier
if [ "$FORMAT" = true ] && [ -x "$PRETTIER" ]; then
  unformatted=$(printf '%s\n' "$CHANGED" | grep -vE '^$' | tr '\n' '\0' |
    xargs -0 --no-run-if-empty "$PRETTIER" --list-different --config web/.prettierrc \
      --ignore-path .prettierignore --ignore-unknown 2>/dev/null || true)
  if [ -n "$unformatted" ]; then
    say "Prettier would reformat these files (run: web/node_modules/.bin/prettier --write <file>):"
    printf '%s\n' "$unformatted" | head -20 >&2
    fail=1
  fi
elif [ "$FORMAT" = true ]; then
  say "web/node_modules missing; cannot run required formatting gate (run: cd web && npm ci)"
  fail=1
fi

# 4. Generated artifacts must match their generators. Regenerate with the repo's own
#    scripts and toolchain, never by hand and never from another environment.
if [ "$GENERATED" = true ]; then
  if PYTHONPATH=api "$PY" -m pytest -q tests/test_graphql_schema_artifact.py tests/test_pipeline_catalog_fixture.py >/dev/null 2>&1; then
    :
  else
    say "generated artifacts are stale: run scripts/export_graphql_schema.py and scripts/export_pipeline_catalog_fixture.py"
    fail=1
  fi
fi

# 5. Backend gates use the same commands as CI, including the full regression suite.
if [ "$BACKEND" = true ]; then
  if command -v ruff >/dev/null 2>&1; then
    gate "backend lint" ruff check api/app tests scripts/check_frontend_api_contract.py scripts/check_frontend_graphql_contract.py
  else
    say "backend lint failed or ruff is missing (install ruff==0.16.8)"
    fail=1
  fi
  if command -v mypy >/dev/null 2>&1; then
    gate "backend types" mypy
  else
    say "backend typecheck failed or mypy is missing (install mypy==2.3.1)"
    fail=1
  fi
  gate "Python syntax" "$PY" -m compileall -q api/app
  gate "backend regression tests" "$PY" -m pytest -q -n auto --dist=worksteal \
    --ignore=tests/test_frontend_api_contract.py \
    --ignore=tests/test_frontend_graphql_contract.py
fi

# 6. Shared REST/GraphQL contracts are their own CI boundary.
if [ "$CONTRACT" = true ]; then
  gate "frontend/backend contract tests" "$PY" -m pytest -q -m contract \
    tests/test_frontend_api_contract.py tests/test_frontend_graphql_contract.py
fi

# 7. Frontend gates are selected by ownership. Expensive browser/catalogue work is not
#    useful when an SDK-only, API-client-only, or test-only change cannot affect those surfaces.
if [ "$FRONTEND" = true ]; then
  if [ ! -x web/node_modules/.bin/eslint ]; then
    say "web/node_modules missing; cannot run required frontend gates (run: cd web && npm ci)"
    fail=1
  else
    web_gate "frontend lint" npm run lint
    web_gate "application typecheck" npm run typecheck:app
    web_gate "published-site typecheck" npm run typecheck:site
    web_gate "test typecheck" npm run typecheck:tests
    if [ "$LEGACY" = true ]; then
      web_gate "legacy snapshot ownership" npm run check:legacy-snapshots
    fi
    if [ "$FRONTEND_UNIT" = true ]; then
      # The push gate runs the full suite. CI's pull-request shard runs only the
      # changed-related subset, but a branch is pushed many times and the full
      # suite costs about half a minute: it catches cross-file regressions the
      # subset cannot see, and it is what the master-push shards run anyway.
      web_gate "frontend unit tests" npm run test:unit
      # Vitest rewrites every snapshot file a run touches and drops the copyright
      # header it does not know about. Restore header-only drift so a green run
      # leaves the tree clean; fail on real snapshot changes instead of hiding them.
      if ! "$PY" scripts/restore_snapshot_headers.py web/tests/frontend/__snapshots__; then
        fail=1
      fi
    fi
    if [ "$FRONTEND_BUILD" = true ]; then
      web_gate "production app build" npm run build:app:ci
    fi
  fi
fi

# The SDK distribution check validates the shipped SDK asset, which lives on
# the API side. It runs whenever the plan selects it, independent of the
# frontend test gates that web/ changes select.
if [ "$SDK" = true ]; then
  web_gate "SDK distribution and package checks" npm run build:sdk:ci
fi

# 8. Storybook build and the Playwright browser suites run locally when the plan flags them,
#    mirroring the CI surfaces for the changed paths. The composed and accessibility suites
#    serve the static Storybook build and the legacy/composed suites serve the production
#    build, exactly as CI does; the configs refuse to reuse an already-listening server.
if [ "$STORYBOOK" = true ]; then
  web_gate "Storybook build" npm run build-storybook
fi

if [ "$PUBLICATION" = true ]; then
  say "publication Docker acceptance is not run locally; CI runs it (Docker required)"
fi

if [ "$E2E" = true ] || [ "$LEGACY" = true ] || [ "$A11Y" = true ]; then
  browsers="${PLAYWRIGHT_BROWSERS_PATH:-$HOME/.cache/ms-playwright}"
  if ! command -v node >/dev/null 2>&1; then
    say "node is missing; the browser suites need it (see CONTRIBUTING.md)"
    fail=1
  elif ! node scripts/check_playwright_browser.js >/dev/null; then
    say "Playwright Chromium is not usable under $browsers; run: cd web && npx playwright install chromium"
    fail=1
  else
    # The suites serve the static artifacts, and a build gate that ran earlier
    # in this preflight already produced a current one. When the plan did not
    # pair a selected suite with its build gate, build the artifact now instead
    # of consuming whatever an earlier run left behind: existence proves
    # nothing about freshness.
    if [ "$PREREQ_STORYBOOK" = true ]; then
      web_gate "Storybook build (browser-suite prerequisite)" npm run build-storybook
    fi
    if [ "$PREREQ_APP" = true ]; then
      web_gate "production app build (browser-suite prerequisite)" npm run build:app:ci
    fi
    [ "$LEGACY" = true ] && web_gate "legacy DOM characterization" npm run test:e2e:legacy
    [ "$E2E" = true ] && web_gate "composed browser workflows" npm run test:e2e
    [ "$A11Y" = true ] && web_gate "accessibility browser sweep" npm run test:e2e:a11y
  fi
fi

[ "$fail" -eq 0 ] && say "ok"
exit "$fail"
