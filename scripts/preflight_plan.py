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

"""Derive local and CI test obligations from changed repository paths."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass


@dataclass
class PreflightPlan:
    backend: bool = False
    frontend: bool = False
    frontend_unit: bool = False
    unit_full: bool = False
    frontend_build: bool = False
    storybook: bool = False
    e2e: bool = False
    a11y: bool = False
    a11y_full: bool = False
    sdk: bool = False
    contract: bool = False
    format: bool = False
    publication: bool = False
    generated: bool = False
    legacy: bool = False
    # The browser suites serve the static Storybook and production-build
    # artifacts. An artifact left over from an earlier run may be stale, so a
    # selected browser suite must never consume it blindly: these flags say
    # when the artifact a selected suite needs was NOT produced by a build
    # gate earlier in this same preflight, and must be built now instead.
    prereq_storybook: bool = False
    prereq_app: bool = False


FORMAT_SUFFIXES = (
    ".md",
    ".json",
    ".yml",
    ".yaml",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".vue",
    ".css",
    ".scss",
    ".html",
)

PUBLICATION_PATHS = {
    "api/app/site_publication.py",
    "api/app/routers/sites.py",
    "api/app/site_assets/derridai-site.js",
    "api/app/site_assets/derridai-sdk.js",
    "web/vite.sdk.config.ts",
    "web/vite.sdk.package.config.ts",
    "web/vite.site.config.ts",
    "web/tsconfig.site.json",
    "web/playwright.publication.config.ts",
    "scripts/build_publication_acceptance_fixtures.py",
    "scripts/check_publication_artifacts.sh",
}

CONTRACT_BACKEND_PREFIXES = (
    "api/app/routers/",
    "api/app/graphql/",
    "api/app/celf_queries/",
)

FRONTEND_UI_PREFIXES = (
    "web/src/components/",
    "web/src/views/",
    "web/src/router/",
    "web/src/stores/",
    "web/src/composables/",
    "web/src/styles/",
)

A11Y_FULL_PATHS = {
    "web/src/style.css",
    "web/src/styles/tokens.css",
    "web/tests/e2e/corpus-builder-theme-sweep.spec.ts",
    "web/playwright.a11y.config.ts",
}

# Vue-owned surfaces that are still intentionally characterized by the legacy DOM suite.
# Keep this list narrow so unrelated view work does not pay for the legacy browser catalogue.
LEGACY_CHARACTERIZATION_PATHS = {
    "web/src/views/SearchView.vue",
}


def _mark_full_frontend(plan: PreflightPlan) -> None:
    plan.frontend = True
    plan.frontend_unit = True
    plan.unit_full = True
    plan.frontend_build = True
    plan.storybook = True
    plan.e2e = True
    plan.a11y = True
    plan.a11y_full = True
    plan.legacy = True
    plan.sdk = True


def build_plan(paths: list[str]) -> PreflightPlan:
    plan = PreflightPlan()
    for raw_path in paths:
        path = raw_path.replace("\\", "/")
        while path.startswith("./"):
            path = path[2:]
        if not path:
            continue

        if path == ".github/workflows/frontend.yml":
            # Frontend test gates are selected by web/ changes only. A
            # workflow-only edit still exercises the backend policy suite,
            # contracts, and formatting; the browser suites the workflow
            # dispatches run in CI, and locally when web/ actually changes.
            plan.backend = plan.contract = plan.format = plan.publication = True
        elif path.startswith(".github/"):
            # CI configuration encodes repository policy; changes to it should
            # exercise the suite that validates that policy.
            plan.backend = True
        elif path.startswith("scripts/"):
            # Repository automation should test the automation it can affect, not every application surface.
            plan.backend = True
            if path in {
                "scripts/check_frontend_api_contract.py",
                "scripts/check_frontend_graphql_contract.py",
            }:
                plan.contract = True
            if path in PUBLICATION_PATHS:
                plan.publication = True
        elif path.startswith("api/"):
            plan.backend = True
            if (
                path.startswith(CONTRACT_BACKEND_PREFIXES)
                or path in {"api/app/application.py", "api/app/models.py"}
            ):
                plan.contract = True
        elif path in {
            "tests/test_frontend_api_contract.py",
            "tests/test_frontend_graphql_contract.py",
            "pytest.ini",
        }:
            plan.backend = plan.contract = True
        elif path.startswith("tests/") or path in {"ruff.toml", "mypy.ini"}:
            plan.backend = True

        # SDK/publication work is a frontend concern but does not require the app browser suite.
        if (
            path.startswith("web/sdk/")
            or path.startswith("web/tests/fixtures/sdk-consumer/")
            or path == "web/scripts/check-sdk-consumer.mjs"
            or path.startswith("web/vite.sdk")
        ):
            plan.frontend = plan.frontend_unit = plan.sdk = True
            plan.publication = True
        elif path == "api/app/site_assets/derridai-sdk.js":
            # The shipped SDK asset is an API-side file; the frontend test
            # gates belong to web/ changes, but the SDK distribution check is
            # what validates this asset.
            plan.sdk = True
            plan.publication = True

        if (
            path.startswith("web/site/")
            or path == "web/vite.site.config.ts"
            or path == "web/tsconfig.site.json"
        ):
            plan.frontend = plan.frontend_build = plan.a11y = True
            plan.publication = True

        if path.startswith("web/src/api/"):
            plan.frontend = plan.frontend_unit = plan.frontend_build = plan.contract = True
        elif path.startswith("web/tests/frontend/"):
            plan.frontend = plan.frontend_unit = True
            if path == "web/tests/frontend/setup.ts":
                plan.unit_full = True
        elif path.startswith("web/tests/e2e/legacy-dom"):
            plan.frontend = plan.frontend_build = plan.legacy = True
        elif path == "web/tests/e2e/corpus-builder-theme-sweep.spec.ts":
            plan.frontend = plan.storybook = plan.a11y = plan.a11y_full = True
        elif path == "web/tests/e2e/static-site-export.spec.ts":
            plan.frontend = True
            plan.publication = True
        elif path.startswith("web/tests/e2e/static-site-"):
            plan.frontend = plan.frontend_build = plan.storybook = plan.e2e = True
            plan.publication = True
        elif path.startswith("web/tests/e2e/"):
            plan.frontend = plan.frontend_build = plan.storybook = plan.e2e = True
        elif path == "web/playwright.config.ts":
            plan.frontend = plan.frontend_build = plan.storybook = plan.e2e = True
        elif path == "web/playwright.legacy.config.ts":
            plan.frontend = plan.frontend_build = plan.legacy = True
        elif path == "web/playwright.a11y.config.ts":
            plan.frontend = plan.storybook = plan.a11y = plan.a11y_full = True
        elif path == "web/playwright.publication.config.ts":
            plan.frontend = plan.publication = True
        elif path.startswith("web/.storybook"):
            plan.frontend = plan.storybook = plan.e2e = plan.a11y = plan.a11y_full = True
        elif path in {
            "web/vite.config.ts",
            "web/vitest.config.ts",
            "web/tsconfig.json",
            "web/tsconfig.tests.json",
        }:
            plan.frontend = plan.frontend_unit = plan.frontend_build = True
            if path in {"web/vitest.config.ts", "web/tsconfig.tests.json"}:
                plan.unit_full = True
        elif path in {"web/package.json", "web/package-lock.json"}:
            _mark_full_frontend(plan)
            plan.publication = True
        elif path.startswith("web/src/"):
            if ".stories." in path:
                plan.frontend = plan.storybook = plan.a11y = True
            else:
                plan.frontend = plan.frontend_unit = plan.frontend_build = True
                if path.startswith(FRONTEND_UI_PREFIXES) or path in {
                    "web/src/App.vue",
                    "web/src/style.css",
                }:
                    plan.storybook = plan.e2e = True
                if (
                    path.startswith(("web/src/components/", "web/src/views/"))
                    or path in A11Y_FULL_PATHS
                ):
                    plan.a11y = True
                if path == "web/src/App.vue" or path in LEGACY_CHARACTERIZATION_PATHS:
                    plan.legacy = True

        if (
            path in A11Y_FULL_PATHS
            or path.startswith("web/src/components/ui/")
            or path.startswith("web/src/styles/")
        ):
            plan.a11y = plan.a11y_full = True
            plan.storybook = True
            plan.e2e = True

        if path in {
            "README.md",
            "CONTRIBUTING.md",
            "AGENTS.md",
            ".prettierignore",
            ".editorconfig",
        } or path.startswith("docs/"):
            plan.format = True
        if path.endswith(FORMAT_SUFFIXES):
            plan.format = True

        if (
            path in PUBLICATION_PATHS
            or path.startswith("web/site/")
            or path.startswith("web/sdk/")
            or path.startswith("web/tests/e2e/static-site-")
            or path.startswith("web/tests/fixtures/sdk-consumer/")
            or path == "web/scripts/check-sdk-consumer.mjs"
        ):
            plan.publication = True

        if (
            path.startswith(
                ("api/app/graphql/", "api/app/celf_queries/", "api/app/pipelines/")
            )
            or path.startswith("web/src/api/graphql/")
            or path.startswith("web/src/components/pipelines/fixtures/")
            or path.startswith("scripts/export_")
        ):
            plan.generated = True

    # Pair every selected browser suite with the build that produces the
    # artifact it serves. The composed e2e suite serves the static Storybook
    # and the production build; the accessibility sweep serves Storybook; the
    # legacy suite serves the production build. When the matching build gate
    # is not part of this plan, the artifact must be built before the suite
    # runs: an artifact left by an earlier run may predate the current source,
    # and existence alone cannot establish that.
    plan.prereq_storybook = (plan.e2e or plan.a11y) and not plan.storybook
    plan.prereq_app = (plan.e2e or plan.legacy) and not plan.frontend_build

    return plan


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--format", choices=("json", "shell"), default="json")
    parser.add_argument("paths", nargs="*")
    args = parser.parse_args()
    paths = args.paths or [line.rstrip("\n") for line in sys.stdin]
    values = asdict(build_plan(paths))
    if args.format == "json":
        print(json.dumps(values, sort_keys=True))
        return
    for key, value in values.items():
        print(f"{key.upper()}={'true' if value else 'false'}")


if __name__ == "__main__":
    main()
