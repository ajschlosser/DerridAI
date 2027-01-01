/*
 * This file is part of DerridAI, a cELF-compliant research workspace
 * Copyright © 2026  Aaron John Schlosser, PhD
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as
 * published by the Free Software Foundation, either version 3 of the
 * License, or (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU Affero General Public License for more details.
 *
 * You should have received a copy of the GNU Affero General Public License
 * along with this program.  If not, see <https://www.gnu.org/licenses/>.
 */

// Authoritative Playwright browser check for the pre-push gate.
//
// Why: a directory glob like `chromium-*` both rejects valid installations
// (the headless-shell build lives in `chromium_headless_shell-*`) and accepts
// wrong ones (any `chromium-<something>` directory, even a revision the
// installed Playwright will not use). This script asks the installed
// Playwright itself which Chromium revision it expects and accepts either the
// full Chromium build or the headless-shell build at that revision, because
// the repository's browser suites run headless and Playwright launches either
// build for them.
//
// Exit status: 0 when a usable browser installation was found, 1 otherwise.
// Honors PLAYWRIGHT_BROWSERS_PATH through Playwright's own resolution.

"use strict";

const fs = require("fs");
const path = require("path");
const { createRequire } = require("module");

// Resolve the `playwright` package from web/ (the workspace that owns the
// browser suites) rather than from this script's location.
const webRequire = createRequire(path.join(__dirname, "..", "web", "package.json"));

function findUsableBrowser() {
  let chromium;
  try {
    ({ chromium } = webRequire("playwright"));
  } catch {
    return {
      usable: false,
      reason: "the playwright package cannot be loaded from web/",
    };
  }
  let full;
  try {
    full = chromium.executablePath();
  } catch {
    return {
      usable: false,
      reason: "Playwright could not resolve a Chromium executable path",
    };
  }
  if (fs.existsSync(full)) {
    return { usable: true, detail: full };
  }
  // The full build is absent; walk up to the revision directory
  // (`chromium-<rev>`) and check for the headless-shell build at the same
  // revision. Headless-only installations are legitimate for these suites.
  let dir = path.dirname(full);
  while (dir !== path.dirname(dir)) {
    const match = /^chromium-(\d+)$/.exec(path.basename(dir));
    if (match) {
      const shellDir = path.join(path.dirname(dir), `chromium_headless_shell-${match[1]}`);
      if (fs.existsSync(shellDir)) {
        return { usable: true, detail: shellDir };
      }
      break;
    }
    dir = path.dirname(dir);
  }
  return {
    usable: false,
    reason: `neither the Chromium build nor the headless-shell build is installed at ${full}`,
  };
}

const result = findUsableBrowser();
if (!result.usable) {
  console.error(`playwright browser check: ${result.reason}`);
  console.error("playwright browser check: run `cd web && npx playwright install chromium`");
  process.exit(1);
}
console.log(`playwright browser check: using ${result.detail}`);
process.exit(0);
