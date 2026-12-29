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

import { effect, nextTick } from "vue";
import { describe, expect, it, vi } from "vitest";

// The bundled English defaults load as their own chunk. Each test re-imports the
// module with a cleared registry so its load state is deterministic and isolated.
async function freshEnglishDefaults() {
  vi.resetModules();
  return import("../../src/i18n/englishDefault");
}

describe("bundled English defaults", () => {
  it("serves direct keys, alias keys and clean misses after loading", async () => {
    const { englishDefault, ensureEnglishDefaults } = await freshEnglishDefaults();
    await ensureEnglishDefaults();
    expect(englishDefault("common.apply")).toBe("Apply");
    // runtime.apply is not a direct key; it resolves through COMMON_KEY_ALIASES.
    expect(englishDefault("runtime.apply")).toBe(englishDefault("common.apply"));
    expect(englishDefault("no.such.key.exists")).toBe("");
  });

  it("re-runs reactive effects that reached the fallback when the defaults arrive", async () => {
    const mod = await freshEnglishDefaults();
    // A fresh module has no defaults yet: the first lookup starts the load and
    // returns "" until it lands. Nothing between these lines yields to the event
    // loop, so the load cannot have resolved before the effect is created.
    expect(mod.englishDefault("common.apply")).toBe("");
    let runs = 0;
    const stop = effect(() => {
      mod.englishDefault("common.apply");
      runs += 1;
    });
    expect(runs).toBe(1);
    await mod.ensureEnglishDefaults();
    await nextTick();
    // The effect subscribed to the defaults ref, so landing the table re-ran it.
    expect(runs).toBe(2);
    stop();
  });

  it("notifies ready subscribers when the defaults land, and immediately once loaded", async () => {
    const mod = await freshEnglishDefaults();
    let notifications = 0;
    mod.onEnglishDefaultsReady(() => {
      notifications += 1;
    });
    expect(notifications).toBe(0);
    await mod.ensureEnglishDefaults();
    expect(notifications).toBe(1);
    // A subscriber that arrives after the load is served right away.
    mod.onEnglishDefaultsReady(() => {
      notifications += 1;
    });
    expect(notifications).toBe(2);
  });
});
