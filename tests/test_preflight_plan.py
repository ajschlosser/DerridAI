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

"""Change-impact regression coverage for the merge-readiness preflight."""

from scripts.preflight_plan import build_plan


def test_documentation_change_only_requires_formatting():
    plan = build_plan(["docs/ARCHITECTURE.md"])

    assert plan.format
    assert not plan.backend
    assert not plan.frontend
    assert not plan.contract


def test_backend_graphql_change_requires_contract_and_generated_checks():
    plan = build_plan(["api/app/graphql/schema.py"])

    assert plan.backend
    assert plan.contract
    assert plan.generated
    assert not plan.frontend


def test_backend_internal_change_does_not_pay_for_frontend_contract_install():
    plan = build_plan(["api/app/bibliography.py"])

    assert plan.backend
    assert not plan.contract
    assert not plan.frontend


def test_frontend_api_change_requires_contract_but_not_browser_catalogues():
    plan = build_plan(["web/src/api/client.ts"])

    assert plan.frontend
    assert plan.frontend_unit
    assert not plan.unit_full
    assert plan.frontend_build
    assert plan.contract
    assert plan.format
    assert not plan.storybook
    assert not plan.e2e
    assert not plan.a11y
    assert not plan.legacy


def test_component_change_gets_related_units_and_representative_browser_quality():
    plan = build_plan(["web/src/components/CorpusBuildReadiness.vue"])

    assert plan.frontend
    assert plan.frontend_unit
    assert plan.frontend_build
    assert plan.storybook
    assert plan.e2e
    assert plan.a11y
    assert not plan.a11y_full
    assert not plan.legacy


def test_search_view_change_runs_legacy_characterization():
    plan = build_plan(["web/src/views/SearchView.vue"])

    assert plan.frontend
    assert plan.frontend_build
    assert plan.e2e
    assert plan.legacy


def test_shared_ui_or_global_css_change_requires_full_a11y():
    component = build_plan(["web/src/components/ui/UiButton.vue"])
    stylesheet = build_plan(["web/src/styles/tokens.css"])

    assert component.a11y and component.a11y_full
    assert stylesheet.a11y and stylesheet.a11y_full


def test_legacy_and_publication_paths_select_specialized_acceptance_gates():
    plan = build_plan(
        [
            "web/tests/e2e/legacy-dom-baseline.spec.ts",
            "web/sdk/src/client.ts",
        ]
    )

    assert plan.frontend
    assert plan.legacy
    assert plan.publication
    assert plan.sdk
    assert not plan.e2e



def test_static_site_browser_test_stays_in_composed_browser_and_publication_gates():
    plan = build_plan(["web/tests/e2e/static-site-a11y.spec.ts"])

    assert plan.publication
    assert plan.frontend_build
    assert plan.storybook
    assert plan.e2e


def test_published_site_vue_source_runs_build_accessibility_and_publication_gates():
    plan = build_plan(["web/site/PublishedResearchResult.vue"])

    assert plan.frontend
    assert plan.frontend_build
    assert plan.a11y
    assert plan.publication


def test_publication_export_browser_test_does_not_force_general_app_e2e():
    plan = build_plan(["web/tests/e2e/static-site-export.spec.ts"])

    assert plan.publication
    assert not plan.e2e


def test_related_unit_selector_change_does_not_run_frontend_tests_without_web_changes():
    # Frontend test gates are selected by web/ changes only; a change to the
    # dispatcher script itself must not pay for them.
    plan = build_plan(["scripts/run_frontend_related_tests.sh"])

    assert plan.backend
    assert not plan.frontend
    assert not plan.frontend_unit
    assert not plan.e2e

def test_preflight_script_change_tests_automation_without_every_frontend_gate():
    plan = build_plan(["scripts/preflight.sh"])

    assert plan.backend
    assert not plan.frontend
    assert not plan.contract
    assert not plan.storybook
    assert not plan.e2e


def test_workflow_change_exercises_backend_policy_without_frontend_test_gates():
    # Frontend test gates are selected by web/ changes only; a workflow-only
    # edit exercises the backend policy suite, contracts, formatting, and
    # publication notes, but no frontend suites.
    plan = build_plan([".github/workflows/frontend.yml"])

    assert plan.backend
    assert plan.contract
    assert plan.format
    assert plan.publication
    assert not plan.frontend
    assert not plan.frontend_unit
    assert not plan.e2e
    assert not plan.a11y
    assert not plan.legacy


def test_other_workflow_changes_run_the_backend_policy_suite():
    # Workflow configuration encodes CI policy (for example which events may
    # compile native binaries), and the tests that pin that policy live in the
    # backend suite. A workflow edit must exercise them without dragging in
    # every frontend gate.
    plan = build_plan([".github/workflows/release-binaries.yml"])

    assert plan.backend
    assert not plan.frontend
    assert not plan.contract
    assert not plan.e2e


def test_browser_suites_selected_without_their_build_gate_get_prerequisite_builds():
    # Some paths select a browser suite without also selecting the build that
    # produces the artifact it serves. The plan must say so explicitly: the
    # gate then builds the artifact instead of consuming a stale one.
    theme_sweep = build_plan(["web/tests/e2e/corpus-builder-theme-sweep.spec.ts"])
    assert theme_sweep.e2e and theme_sweep.a11y
    assert theme_sweep.prereq_app
    assert not theme_sweep.prereq_storybook

    a11y_config = build_plan(["web/playwright.a11y.config.ts"])
    assert a11y_config.e2e
    assert a11y_config.prereq_app

    storybook_config = build_plan(["web/.storybook/main.ts"])
    assert storybook_config.e2e
    assert storybook_config.prereq_app

    # Published-site source feeds the Storybook-backed accessibility sweep but
    # does not itself select the Storybook build gate.
    site = build_plan(["web/site/PublishedResearchResult.vue"])
    assert site.a11y
    assert site.prereq_storybook
    assert not site.prereq_app


def test_browser_gates_paired_with_builds_do_not_double_build():
    plan = build_plan(["web/src/components/CorpusBuildReadiness.vue"])

    assert plan.e2e and plan.a11y
    assert plan.storybook and plan.frontend_build
    assert not plan.prereq_storybook
    assert not plan.prereq_app

    legacy = build_plan(["web/tests/e2e/legacy-dom/whatever.ts"])
    assert legacy.legacy
    assert legacy.frontend_build
    assert not legacy.prereq_app
    assert not legacy.prereq_storybook


def test_selected_browser_suit_always_have_a_current_artifact_plan():
    # Invariant: no path may select a browser suite whose served artifact has
    # neither a build gate in the same plan nor a prerequisite build flag.
    paths = [
        "web/src/components/Foo.vue",
        "web/src/views/Foo.vue",
        "web/src/composables/useFoo.ts",
        "web/src/stores/foo.ts",
        "web/src/router/index.ts",
        "web/src/styles/tokens.css",
        "web/src/style.css",
        "web/src/App.vue",
        "web/src/Foo.stories.ts",
        "web/src/components/ui/UiButton.vue",
        "web/tests/e2e/foo.spec.ts",
        "web/tests/e2e/legacy-dom/whatever.ts",
        "web/tests/e2e/corpus-builder-theme-sweep.spec.ts",
        "web/tests/e2e/static-site-a11y.spec.ts",
        "web/playwright.config.ts",
        "web/playwright.legacy.config.ts",
        "web/playwright.a11y.config.ts",
        "web/.storybook/main.ts",
        "web/site/PublishedResearchResult.vue",
        "web/package.json",
    ]
    for path in paths:
        plan = build_plan([path])
        if plan.e2e or plan.a11y:
            assert plan.storybook or plan.prereq_storybook, path
        if plan.e2e or plan.legacy:
            assert plan.frontend_build or plan.prereq_app, path


def test_non_web_paths_never_select_frontend_test_gates():
    # Owner policy: frontend test gates run only when files under web/ change.
    for path in [
        ".github/workflows/frontend.yml",
        "scripts/run_frontend_related_tests.sh",
        "scripts/preflight.sh",
        "api/app/site_assets/derridai-sdk.js",
        "tests/test_preflight_plan.py",
    ]:
        plan = build_plan([path])
        assert not plan.frontend, path
        assert not plan.frontend_unit, path
        assert not plan.storybook, path
        assert not plan.e2e, path
        assert not plan.a11y, path
        assert not plan.legacy, path


def test_sdk_asset_change_keeps_distribution_check_without_frontend_tests():
    plan = build_plan(["api/app/site_assets/derridai-sdk.js"])

    assert plan.sdk
    assert plan.publication
    assert not plan.frontend
    assert not plan.frontend_unit
