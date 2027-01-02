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

# WCAG 2.2 AA deferred TODOs

Status: active tracker (October 2026 engineering sweep; converted from the
original plain-text list, wording unchanged).

This list intentionally contains the larger/manual work deferred from the
low-impact WCAG sweep. Do not claim complete WCAG 2.2 AA conformance until
these items are closed or an applicable WCAG exception is documented.

## P1 — 2.5.7 Dragging Movements (closed 2027-01-02 PST)

Closed by commit `63c021160`:

- `DocumentStructureConfigurator.vue` gains an "Add region" button —
  default footprint (the infobox preset size), edge-clamped and stepped
  down for each existing non-main region, created through the existing
  `regionFromRect`/`fullPageMain` path, selected on creation, and
  announced through a `role="status"` paragraph that later structural
  changes retire so the count never goes stale. Disabled at the region
  limit and when the configurator is disabled.
- `DocumentLayoutRegionLayer.vue` treats a press-and-release in drawing
  mode that never travels beyond the existing 0.03 drag threshold as a
  click: it places a default-sized region centered on the press point.
  Drag-to-draw remains available as an additional affordance; keyboard
  move/resize were already in place for refining regions.
- Coverage: `web/tests/frontend/document-layout-region-creation.test.ts`
  (9 tests — creation without any drag, focusable control with live
  status announcement, limit/disabled gating, drag-path regression,
  click-to-place geometry, threshold semantics, drawing-mode gate,
  keyboard move/resize/delete regression). User-facing strings added to
  en-US and fr-CA; the web-side defaults artifact regenerated.

## P1 — 2.4.11 Focus Not Obscured (Minimum) (closed 2027-01-02 PST)

Closed by commit `f604f99e2`:

- New `web/tests/e2e/focus-not-obscured.spec.ts` (36 tests), the repository's
  first keyboard-traversal occlusion harness: at every focus stop it samples a
  3x3 grid inside the focused element, counting a point as obscured when
  `document.elementFromPoint` resolves to a different element and as clipped
  when it lands outside the viewport. A stop fails only when all nine points
  are obscured or the element never intersects the viewport at all; partial
  covering is recorded rather than failed, because it is below the SC minimum.
  Trap/cycle detection and dialog containment are included.
- The traversal covers 26 non-research routes, the operation dock collapsed and
  expanded, the sticky review bars, the Focus Review view, the facet and mobile
  drawers at drawer and phone widths, and four dialogs. The research surfaces
  are a separate ownership package and are deliberately not traversed here.
- Five real fully-obscured-focus failures fixed: review-queue checkboxes under
  the sticky pager and "About metadata review" under the sticky detail tabs
  (scroll-padding on `.records-pane` and `.review-inspector`); the expanded
  operations dock dropdown collapsing when keyboard focus leaves it (a
  TopbarChrome focusin dismissal); the closed facet drawer at narrow width
  leaving the tab order (`visibility: hidden`); and Tab wrapping inside the
  open facet drawer.

## P1 — 1.4.10 Reflow / 1.4.12 Text Spacing (closed 2027-01-02 PST)

Closed by commit `4ff3a868f`:

- New `web/tests/e2e/reflow-text-spacing.spec.ts` (26 tests): every
  substantive non-research route is loaded at 320 CSS px, the page must
  not scroll horizontally, and a clipping audit (scroll size beyond client
  size under hidden/clip overflow) is diffed against the standard
  text-spacing overrides. Only findings that are new under the overrides
  fail; text already ellipsized at normal spacing is a pre-existing design
  state. Overlay occlusion stays with the 2.4.11 harness — a generic
  pairwise-overlap heuristic would false-positive on sticky bars, which
  overlay scrollable content by design.
- Eight failing routes, four causes, fixed: the breadcrumb path clipped
  its items and its trailing description (now wraps between items, and the
  description wraps with `white-space: normal`); the compare view's
  single-column grid used a bare `1fr` that floored at min-content width
  (now `minmax(0, 1fr)`, matching the base rule's guard); locale names and
  provider meta lines were nowrap-plus-ellipsis (now wrap).
- Out-of-scope observation recorded in the progress doc: provider names
  remain ellipsized at 320px even at normal spacing (pre-existing
  narrow-width design; the full name is available through the summary
  button's accessible name).

## P1 — 2.5.8 Target Size (Minimum) (closed 2027-01-02 PST)

Closed by commit `51792deae`:

- New `web/tests/e2e/target-size-minimum.spec.ts` (6 tests) audits the
  relation map, the semantic map, and the review workspaces with their
  bespoke compact controls at desktop width. Every interactive target
  (native controls, links, summary, tabbable elements, ARIA
  button/checkbox/switch — the graph surfaces' interactive roles included)
  is measured as its effective pointer target: the element box plus any
  absolutely positioned pseudo-element that receives pointer events.
- Findings and fixes: the review splitters' invisible hit extension
  measured 22px effective (8px element + 1px borders + 10px each side) —
  widened to a 26px target; the queue-toggle « button measured 22.6px —
  24px minimum; the queue's row and header checkboxes measured 18px —
  24px (explicit min-height, because a global min-height rule outranked
  block-size); the /records table select checkboxes — 24px inside the
  existing column.
- Two undersized targets remain compliant under the SC's spacing
  exception: their 24px centering circles reach no other target (the
  context toggle at 13px, the "Why this value?" summary at 19.5px). The
  harness reports them for reference and fails only on spacing-failing
  targets.
- Verification: 6/6 routes; mutation sanity (reverting the splitter
  extension reproduced the exact failures; revert byte-identical); the
  2.4.11 and reflow suites 62/62 against the changed geometry; full e2e
  422 plus legacy DOM 71; full vitest 2,645/2,645.

## P2 — 1.4.11 Non-text Contrast

- Complete a forced-colors/high-contrast pass on custom graph boundaries,
  selection states, status marks, and focus indicators.

## P2 — 3.3.7 Redundant Entry

- Review multi-step Corpus Builder, capture/import, and administrative
  workflows for repeated data entry.
- Reuse previously supplied values unless re-entry is essential,
  security-sensitive, or used to confirm data.

## P2 — 3.3.8 Accessible Authentication (Minimum)

- Verify password-manager fill, paste, and browser autofill in AuthScreen.vue.
- Verify any deployment-specific MFA or identity-provider flow.

## P2 — 3.2.6 Consistent Help

- Verify Help access remains in a consistent relative location across routes,
  modal workspaces, and narrow-screen shell states.

## P2 — screen-reader behavior

- Complete NVDA plus Firefox/Chrome and VoiceOver plus Safari passes.
- Verify accessible names, state changes, live-region verbosity, modal
  boundaries, graph navigation, and focus return.

## Exit evidence for a 100% claim

- All configured axe/WCAG 2.2 AA suites pass in light and dark themes.
- Route-complete keyboard-only traversal passes without traps, unreachable
  actions, or obscured focus.
- Every substantive route passes 320 CSS px reflow and WCAG text-spacing checks.
- Dragging functionality has a non-drag alternative unless dragging is
  essential.
- Rendered pointer targets satisfy 2.5.8 or a documented exception.
- Authentication and redundant-entry criteria are verified against the
  deployed workflow.
- At least one Windows screen-reader/browser combination and VoiceOver/Safari
  complete the primary research, search, corpus-review, administration, and
  publication workflows.
