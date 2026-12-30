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
import { afterEach, describe, expect, it, vi } from "vitest";

// The bundled English defaults load as their own chunk via dynamic import, so the
// tests control that chunk's arrival by mocking the JSON module: a throwing factory
// simulates a failed fetch, a value-returning factory simulates a successful one,
// and the shared factory counts how many fetch attempts a given sequence of actions
// produces. The loading policy under test lives in englishDefault.ts itself, not in
// the mocks. The shared Vitest setup preloads the real table once per file; because
// every test re-imports the module with a cleared registry (vi.resetModules()),
// that preload cannot mask the initialization state under test here.
//
// doMock registrations survive vi.resetModules(), so the real-table helper unmocks
// the path first and the afterEach hook restores it, keeping tests order-independent.
const DEFAULTS_MODULE = "../../src/i18n/enUsDefaults.json";
const SYSTEM_API_MODULE = "../../src/api/system";

async function realEnglishDefaults() {
  vi.doUnmock(DEFAULTS_MODULE);
  vi.resetModules();
  return import("../../src/i18n/englishDefault");
}

// A small stand-in table. The key set mirrors the real table's common.* entries so
// alias-resolution and recovery assertions read the same way as production copy.
const SAMPLE_DEFAULTS: Record<string, string> = {
  "common.apply": "Apply",
  "common.cancel": "Cancel",
  "bundled.only": "Bundled copy",
  "ui.baseOnly": "Bundled base-only copy",
};

type ChunkState = { attempts: number; available: boolean };

// One factory, mutable outcome: every import() attempt counts, and `available`
// decides whether the attempt lands or fails. Flipping it between attempts lets a
// test simulate a transient failure that later recovers.
function chunkFactory(state: ChunkState) {
  return () => {
    state.attempts += 1;
    if (!state.available) throw new Error("simulated chunk failure");
    return { default: SAMPLE_DEFAULTS };
  };
}

// A fresh i18n store backed by a stubbed backend dictionary and a fresh copy of the
// defaults module, so precedence, degradation, and recovery can be asserted without
// a server. `dictionaryByCode` keys are the locales the store loads: the active
// dictionary and the en-US base dictionary. Returns the store and the very
// englishDefault instance the store's t() falls through to.
async function freshStore(
  dictionaryByCode: Record<string, Record<string, string>>,
  state: ChunkState,
) {
  vi.resetModules();
  vi.doMock(DEFAULTS_MODULE, chunkFactory(state));
  vi.doMock(SYSTEM_API_MODULE, () => ({
    systemApi: {
      languages: async () => ({
        languages: Object.keys(dictionaryByCode).map((code) => ({
          code,
          name: code,
          flag: code === "fr-CA" ? "🇨🇦" : "🇺🇸",
        })),
      }),
      language: async (code: string) => ({
        code,
        name: code,
        flag: code === "fr-CA" ? "🇨🇦" : "🇺🇸",
        dictionary: dictionaryByCode[code] ?? {},
      }),
    },
  }));
  const { useI18nStore } = await import("../../src/stores/i18n");
  const mod = await import("../../src/i18n/englishDefault");
  return { store: useI18nStore(), mod };
}

const BACKEND_DICTIONARIES = {
  "fr-CA": { "ui.known": "Backend French copy" },
  "en-US": { "ui.baseOnly": "Backend English base copy" },
};

afterEach(() => {
  vi.useRealTimers();
  vi.doUnmock(DEFAULTS_MODULE);
  vi.doUnmock(SYSTEM_API_MODULE);
});

describe("bundled English defaults", () => {
  it("serves direct keys, alias keys and clean misses after loading", async () => {
    const { englishDefault, ensureEnglishDefaults } = await realEnglishDefaults();
    await ensureEnglishDefaults();
    expect(englishDefault("common.apply")).toBe("Apply");
    // runtime.apply is not a direct key; it resolves through COMMON_KEY_ALIASES.
    expect(englishDefault("runtime.apply")).toBe(englishDefault("common.apply"));
    expect(englishDefault("no.such.key.exists")).toBe("");
  });

  it("re-runs reactive effects that reached the fallback when the defaults arrive", async () => {
    const mod = await realEnglishDefaults();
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
    const mod = await realEnglishDefaults();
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

describe("bundled English defaults loading contract", () => {
  it("coalesces concurrent triggers into a single import", async () => {
    const state: ChunkState = { attempts: 0, available: true };
    vi.resetModules();
    vi.doMock(DEFAULTS_MODULE, chunkFactory(state));
    const mod = await import("../../src/i18n/englishDefault");
    const first = mod.ensureEnglishDefaults();
    const second = mod.ensureEnglishDefaults();
    mod.englishDefault("common.apply");
    mod.onEnglishDefaultsReady(() => {});
    // Every trigger while one attempt is in flight shares it.
    expect(first).toBe(second);
    await Promise.all([first, second]);
    expect(state.attempts).toBe(1);
  });

  it("a ready subscription alone starts the fetch", async () => {
    const state: ChunkState = { attempts: 0, available: true };
    vi.resetModules();
    vi.doMock(DEFAULTS_MODULE, chunkFactory(state));
    const mod = await import("../../src/i18n/englishDefault");
    let notified = 0;
    mod.onEnglishDefaultsReady(() => {
      notified += 1;
    });
    // No lookup happened: the subscription itself started (and finished) the fetch.
    await mod.ensureEnglishDefaults();
    expect(state.attempts).toBe(1);
    expect(notified).toBe(1);
  });

  it("a fallback lookup alone starts the fetch", async () => {
    const state: ChunkState = { attempts: 0, available: true };
    vi.resetModules();
    vi.doMock(DEFAULTS_MODULE, chunkFactory(state));
    const mod = await import("../../src/i18n/englishDefault");
    // Not loaded yet: the lookup returns "" and starts the fetch.
    expect(mod.englishDefault("common.apply")).toBe("");
    await mod.ensureEnglishDefaults();
    expect(state.attempts).toBe(1);
    expect(mod.englishDefault("common.apply")).toBe("Apply");
  });

  it("store initialization alone starts the fetch — the documented startup trigger", async () => {
    // The i18n store subscribes while it initializes, and subscribing starts the
    // fetch. This pins the real startup contract: the table is normally in flight
    // from app start onwards, even in a session whose backend dictionary covers
    // every key. "Started on first fallback use" would describe something else:
    // the store's subscription makes the fetch start at app initialization.
    const state: ChunkState = { attempts: 0, available: true };
    vi.resetModules();
    vi.doMock(DEFAULTS_MODULE, chunkFactory(state));
    const { useI18nStore } = await import("../../src/stores/i18n");
    const { ensureEnglishDefaults } = await import("../../src/i18n/englishDefault");
    // Store setup only: no locale load, no lookup, no initialize() call.
    useI18nStore();
    await ensureEnglishDefaults(); // coalesces with the store's in-flight import
    expect(state.attempts).toBe(1);
  });
});

describe("bundled English defaults failure recovery", () => {
  it("does not re-fetch inside the cooldown window, however many lookups arrive", async () => {
    const state: ChunkState = { attempts: 0, available: false };
    vi.resetModules();
    vi.doMock(DEFAULTS_MODULE, chunkFactory(state));
    const mod = await import("../../src/i18n/englishDefault");
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-01-01T00:00:00Z"));
    await mod.ensureEnglishDefaults();
    expect(state.attempts).toBe(1);
    vi.advanceTimersByTime(10_000); // mid-cooldown
    for (let i = 0; i < 50; i += 1) mod.englishDefault("common.apply");
    await mod.ensureEnglishDefaults();
    // Renders reach the fallback constantly; the cooldown gate must keep them
    // from turning one failed fetch into a request storm.
    expect(state.attempts).toBe(1);
  });

  it("re-attempts after the cooldown and applies the recovered table reactively", async () => {
    const state: ChunkState = { attempts: 0, available: false };
    vi.resetModules();
    vi.doMock(DEFAULTS_MODULE, chunkFactory(state));
    const mod = await import("../../src/i18n/englishDefault");
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-01-01T00:00:00Z"));
    await mod.ensureEnglishDefaults();
    expect(state.attempts).toBe(1);
    expect(mod.englishDefault("common.apply")).toBe("");

    let runs = 0;
    const stop = effect(() => {
      mod.englishDefault("common.apply");
      runs += 1;
    });
    expect(runs).toBe(1);
    let notified = 0;
    mod.onEnglishDefaultsReady(() => {
      notified += 1;
    });

    vi.advanceTimersByTime(mod.ENGLISH_DEFAULTS_RETRY_COOLDOWN_MS + 1);
    state.available = true;
    // The lookup after the cooldown re-attempts; the table has not landed yet.
    expect(mod.englishDefault("common.apply")).toBe("");
    await mod.ensureEnglishDefaults();
    expect(state.attempts).toBe(2);
    expect(mod.englishDefault("common.apply")).toBe("Apply");
    await nextTick();
    // Recovery must reach everyone who was waiting: the reactive effect re-ran,
    // and the queued subscriber was notified.
    expect(runs).toBe(2);
    expect(notified).toBe(1);
    stop();
  });

  it("keeps retries to one coalesced attempt per cooldown window, repeatedly", async () => {
    const state: ChunkState = { attempts: 0, available: false };
    vi.resetModules();
    vi.doMock(DEFAULTS_MODULE, chunkFactory(state));
    const mod = await import("../../src/i18n/englishDefault");
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-01-01T00:00:00Z"));
    await mod.ensureEnglishDefaults();
    expect(state.attempts).toBe(1);
    // Inside the window: a burst of lookups adds nothing.
    for (let i = 0; i < 50; i += 1) mod.englishDefault("common.apply");
    expect(state.attempts).toBe(1);
    // After the window: one coalesced retry, however large the burst.
    vi.advanceTimersByTime(mod.ENGLISH_DEFAULTS_RETRY_COOLDOWN_MS + 1);
    for (let i = 0; i < 50; i += 1) mod.englishDefault("common.apply");
    await mod.ensureEnglishDefaults();
    expect(state.attempts).toBe(2);
    // And the cycle repeats, measured from the newest failure.
    vi.advanceTimersByTime(mod.ENGLISH_DEFAULTS_RETRY_COOLDOWN_MS + 1);
    for (let i = 0; i < 10; i += 1) mod.englishDefault("common.apply");
    await mod.ensureEnglishDefaults();
    expect(state.attempts).toBe(3);
  });

  it("degrades gracefully when the fallback table never loads", async () => {
    const state: ChunkState = { attempts: 0, available: false };
    vi.resetModules();
    vi.doMock(DEFAULTS_MODULE, chunkFactory(state));
    const mod = await import("../../src/i18n/englishDefault");
    // Repeated settles never throw: an unavailable table is degradation, not error.
    await mod.ensureEnglishDefaults();
    await mod.ensureEnglishDefaults();
    expect(mod.englishDefault("common.apply")).toBe("");
    expect(mod.englishDefault("runtime.apply")).toBe("");
    expect(mod.englishDefault("no.such.key.exists")).toBe("");
  });

  it("one throwing subscriber does not prevent the others from being notified", async () => {
    const mod = await realEnglishDefaults();
    const notified: string[] = [];
    mod.onEnglishDefaultsReady(() => {
      notified.push("first");
      throw new Error("subscriber failure");
    });
    mod.onEnglishDefaultsReady(() => {
      notified.push("second");
    });
    await mod.ensureEnglishDefaults();
    expect(notified).toEqual(["first", "second"]);
    // A subscriber's exception must not be mistaken for a load failure: the
    // table is still available to later subscribers.
    let late = 0;
    mod.onEnglishDefaultsReady(() => {
      late += 1;
    });
    expect(late).toBe(1);
  });

  it("a disposed subscriber stops receiving notifications", async () => {
    const mod = await realEnglishDefaults();
    let disposedNotified = 0;
    let keptNotified = 0;
    const dispose = mod.onEnglishDefaultsReady(() => {
      disposedNotified += 1;
    });
    mod.onEnglishDefaultsReady(() => {
      keptNotified += 1;
    });
    dispose();
    await mod.ensureEnglishDefaults();
    expect(disposedNotified).toBe(0);
    expect(keptNotified).toBe(1);
  });

  it("the subscriber queue stays bounded when many subscribers arrive before the load lands", async () => {
    const state: ChunkState = { attempts: 0, available: true };
    vi.resetModules();
    vi.doMock(DEFAULTS_MODULE, chunkFactory(state));
    const mod = await import("../../src/i18n/englishDefault");
    const notified: number[] = [];
    // Far beyond any sane queue bound: the oldest subscribers must be dropped
    // rather than accumulated without limit for a load that may never land.
    for (let i = 0; i < 80; i += 1) {
      const index = i;
      mod.onEnglishDefaultsReady(() => {
        notified.push(index);
      });
    }
    await mod.ensureEnglishDefaults();
    expect(notified).not.toContain(0); // oldest dropped
    expect(notified).toContain(79); // newest kept
    expect(notified.length).toBeLessThan(80); // bounded
  });
});

describe("i18n store fallback behavior", () => {
  it("resolves keys as dictionary > base dictionary > caller fallback > bundled defaults > raw key", async () => {
    const state: ChunkState = { attempts: 0, available: true };
    const { store, mod } = await freshStore(BACKEND_DICTIONARIES, state);
    await mod.ensureEnglishDefaults();
    await store.setLocale("fr-CA");

    // The active dictionary wins over everything.
    expect(store.t("ui.known")).toBe("Backend French copy");
    expect(store.t("ui.known", "Caller copy")).toBe("Backend French copy");
    // The en-US base dictionary fills the active dictionary's gaps, ahead of the
    // bundled table (ui.baseOnly exists in both, with different copy).
    expect(store.t("ui.baseOnly")).toBe("Backend English base copy");
    // A caller-supplied fallback beats the bundled table.
    expect(store.t("bundled.only", "Caller copy")).toBe("Caller copy");
    // The bundled table fills what neither backend table covers.
    expect(store.t("bundled.only")).toBe("Bundled copy");
    // Aliases resolve through the bundled table's common.* keys.
    expect(store.t("runtime.apply")).toBe("Apply");
    // Nothing covers the key: the raw key is the last resort, never a crash.
    expect(store.t("ui.missing")).toBe("ui.missing");
  });

  it("keeps localized UI usable while the bundled table is unavailable", async () => {
    const state: ChunkState = { attempts: 0, available: false };
    const { store, mod } = await freshStore(BACKEND_DICTIONARIES, state);
    await mod.ensureEnglishDefaults();
    await store.setLocale("fr-CA");

    // Backend-covered keys are unaffected by the failed fallback fetch.
    expect(store.t("ui.known")).toBe("Backend French copy");
    expect(store.t("ui.baseOnly")).toBe("Backend English base copy");
    // Caller fallbacks and raw keys still resolve; nothing throws.
    expect(store.t("bundled.only", "Caller copy")).toBe("Caller copy");
    expect(store.t("bundled.only")).toBe("bundled.only");
    expect(store.t("ui.missing")).toBe("ui.missing");
  });

  it("recovers store lookups when a retry lands after the cooldown", async () => {
    const state: ChunkState = { attempts: 0, available: false };
    const { store, mod } = await freshStore(
      { "fr-CA": { "ui.known": "Backend French copy" }, "en-US": {} },
      state,
    );
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-01-01T00:00:00Z"));
    await mod.ensureEnglishDefaults();
    await store.setLocale("fr-CA");
    expect(store.t("bundled.only")).toBe("bundled.only");

    vi.advanceTimersByTime(mod.ENGLISH_DEFAULTS_RETRY_COOLDOWN_MS + 1);
    state.available = true;
    expect(mod.englishDefault("bundled.only")).toBe(""); // retry in flight
    await mod.ensureEnglishDefaults();
    expect(state.attempts).toBe(2);
    // The recovered table now covers what the backend dictionaries did not.
    expect(store.t("bundled.only")).toBe("Bundled copy");
  });
});
