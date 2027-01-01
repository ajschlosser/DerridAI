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

import { type Page } from "@playwright/test";

/**
 * Apply a color scheme to a Storybook/app page and wait until it is verifiably
 * in effect before anything reads computed styles.
 *
 * The accessibility sweeps used to set `data-color-scheme` and sleep a fixed
 * interval. A fixed sleep races slow runners: a scan taken before the theme
 * settled observes a palette that does not exist on the settled page (the
 * 2027-01-01 dark-mode contrast false positive was exactly this class of race).
 * Instead, poll inside the page until the attribute has stuck AND the text
 * token has resolved and is stable across consecutive polls, so the scan only
 * ever sees a coherent theme.
 */
export async function applyAndWaitForTheme(page: Page, scheme: "light" | "dark"): Promise<void> {
  await page.evaluate((s) => {
    document.documentElement.dataset.colorScheme = s;
  }, scheme);
  await page.waitForFunction(
    (s) => {
      const root = document.documentElement;
      const probe = window as unknown as {
        __derridaiThemeStable?: { token: string; count: number };
      };
      const attribute = root.dataset.colorScheme ?? "";
      const token = getComputedStyle(root).getPropertyValue("--text-2").trim();
      if (attribute === s && token) {
        if (probe.__derridaiThemeStable?.token === token) {
          probe.__derridaiThemeStable.count += 1;
        } else {
          probe.__derridaiThemeStable = { token, count: 1 };
        }
      } else {
        probe.__derridaiThemeStable = { token: "", count: 0 };
      }
      return (probe.__derridaiThemeStable?.count ?? 0) >= 2;
    },
    scheme,
    { timeout: 15_000 },
  );
  // A short floor for layout/mount settling after the theme is coherent.
  await page.waitForTimeout(250);
}
