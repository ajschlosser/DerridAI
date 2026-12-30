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

// Copyright 2026 Aaron John Schlosser, PhD.
import { describe, expect, it } from "vitest";
import type { ProviderProfile } from "../../src/api/system";
import {
  flagFor,
  localeDisplayName,
  providerGeneration,
  regionFlagForLocale,
  translationRiskForModel,
} from "../../src/domain/languageWorkspace";

describe("translationRiskForModel", () => {
  it.each(["", "   ", "auto", "AUTO"])("reports no risk for model %j", (model) => {
    expect(translationRiskForModel(model)).toBeNull();
  });

  it.each([
    "bge-large",
    "nomic-embed-text",
    "mxbai-embed-large",
    "all-minilm-l6-v2",
    "e5-large-v2",
    "gte-large",
    "rerank-english-v3",
    "cross-encoder/ms-marco-MiniLM",
  ])("flags embedding model %s", (model) => {
    expect(translationRiskForModel(model)).toEqual({ kind: "embedding", label: model });
  });

  it.each([
    "codellama:13b",
    "starcoder2:latest",
    "starcoder2:3b",
    "deepseek-coder-v2",
    "qwen2.5-coder:7b",
    "granite-code:8b",
    "CodeGemma-7b-it",
  ])("flags code-focused model %s", (model) => {
    expect(translationRiskForModel(model)).toEqual({ kind: "code", label: model });
  });

  it("checks the code tier before the size tier", () => {
    // "starcoder2:3b" is also ≤ 4.5B; the code tier must win.
    expect(translationRiskForModel("starcoder2:3b")?.kind).toBe("code");
  });

  it.each([
    "phi-3-mini",
    "phi3-mini",
    "phi-4-mini",
    "PHI-3-MINI",
    "tinyllama",
    "smollm2",
    "orca-mini",
    "stablelm-2",
  ])("flags small general-purpose model %s", (model) => {
    expect(translationRiskForModel(model)).toEqual({ kind: "language", label: model });
  });

  it("checks the language tier before the size tier", () => {
    // "phi-3-mini" is also ≤ 4.5B; the language tier must win.
    expect(translationRiskForModel("phi-3-mini")?.kind).toBe("language");
  });

  it.each(["llama3.2:3b", "gemma3:4b", "qwen3:4b", "4.5b", "0.5b"])(
    "flags small model %s at or below the 4.5B cutoff",
    (model) => {
      expect(translationRiskForModel(model)).toEqual({ kind: "small", label: model });
    },
  );

  it.each(["4.6b", "5b", "13b", "mistral:7b", "llama3.1:8b"])(
    "reports no risk for %s above the 4.5B cutoff",
    (model) => {
      expect(translationRiskForModel(model)).toBeNull();
    },
  );

  it("echoes the model string exactly as supplied", () => {
    expect(translationRiskForModel("  Bge-Large  ")).toEqual({
      kind: "embedding",
      label: "  Bge-Large  ",
    });
  });
});

describe("flagFor", () => {
  it("falls back to the globe when no flag is stored", () => {
    expect(flagFor("fr-CA")).toBe("🌐");
    expect(flagFor("fr-CA", "")).toBe("🌐");
    expect(flagFor("fr-CA", undefined)).toBe("🌐");
  });

  it("returns the stored flag unchanged", () => {
    expect(flagFor("fr-CA", "🇨🇦")).toBe("🇨🇦");
  });

  it("ignores the language code", () => {
    expect(flagFor("zz-YY", "🇯🇵")).toBe("🇯🇵");
    expect(flagFor("en-US", "🇯🇵")).toBe(flagFor("zz-YY", "🇯🇵"));
  });
});

describe("localeDisplayName", () => {
  const displayNames = (locale: string) => new Intl.DisplayNames([locale], { type: "language" });

  it.each(["en-US", "fr-CA", "de-DE"])(
    "names %s exactly as Intl.DisplayNames does in English",
    (code) => {
      expect(localeDisplayName(code, "en")).toBe(displayNames("en").of(code));
    },
  );

  it("names common locales in the interface language", () => {
    expect(localeDisplayName("en-US", "en")).toBe("American English");
    expect(localeDisplayName("fr-CA", "en")).toBe("Canadian French");
    expect(localeDisplayName("de-DE", "en")).toBe("German (Germany)");
    expect(localeDisplayName("fr-CA", "fr")).toBe("français canadien");
  });

  it("returns the code itself when no name is known", () => {
    expect(localeDisplayName("zz", "en")).toBe(displayNames("en").of("zz"));
    expect(localeDisplayName("zz", "en")).toBe("zz");
  });

  it("returns the code itself when Intl rejects it", () => {
    expect(localeDisplayName("not a language", "en")).toBe("not a language");
  });
});

describe("regionFlagForLocale", () => {
  it.each([
    ["en-US", "🇺🇸"],
    ["en-us", "🇺🇸"],
    ["en-GB", "🇬🇧"],
    ["fr-CA", "🇨🇦"],
    ["fr_CA", "🇨🇦"],
    ["de-DE", "🇩🇪"],
  ])("derives the flag for %s", (code, expected) => {
    expect(regionFlagForLocale(code)).toBe(expected);
  });

  it.each(["en", "fr", "en-419", "en-###", "not a locale"])(
    "shows the globe for %s with no usable two-letter region",
    (code) => {
      expect(regionFlagForLocale(code)).toBe("🌐");
    },
  );
});

describe("providerGeneration", () => {
  const profile = (overrides: Partial<ProviderProfile> = {}): ProviderProfile => ({
    id: "profile-1",
    name: "Local Ollama",
    type: "ollama",
    ...overrides,
  });

  it("applies fixed defaults when the profile sets nothing", () => {
    expect(providerGeneration(profile())).toStrictEqual({
      num_ctx: undefined,
      num_predict: undefined,
      think: undefined,
      temperature: 0,
      top_k: 0,
      top_p: 1,
      min_p: undefined,
      repeat_penalty: undefined,
      seed: undefined,
      mirostat: 0,
      mirostat_eta: undefined,
      mirostat_tau: undefined,
      keep_alive: undefined,
    });
  });

  it("passes every configured field through", () => {
    expect(
      providerGeneration(
        profile({
          num_ctx: 4096,
          num_predict: 256,
          think: true,
          temperature: 0.7,
          top_k: 40,
          top_p: 0.9,
          min_p: 0.05,
          repeat_penalty: 1.1,
          seed: 42,
          mirostat: 2,
          mirostat_eta: 0.1,
          mirostat_tau: 5,
          keep_alive: "5m",
        }),
      ),
    ).toStrictEqual({
      num_ctx: 4096,
      num_predict: 256,
      think: true,
      temperature: 0.7,
      top_k: 40,
      top_p: 0.9,
      min_p: 0.05,
      repeat_penalty: 1.1,
      seed: 42,
      mirostat: 2,
      mirostat_eta: 0.1,
      mirostat_tau: 5,
      keep_alive: "5m",
    });
  });

  it("prefers metadata_num_predict over num_predict", () => {
    expect(
      providerGeneration(profile({ metadata_num_predict: 512, num_predict: 256 })).num_predict,
    ).toBe(512);
    expect(providerGeneration(profile({ num_predict: 256 })).num_predict).toBe(256);
    // A zero metadata value counts as unset, so the plain field still applies.
    expect(
      providerGeneration(profile({ metadata_num_predict: 0, num_predict: 256 })).num_predict,
    ).toBe(256);
  });

  it("keeps explicit zeros for ?? fields but drops them for || fields", () => {
    const generation = providerGeneration(
      profile({ think: false, top_k: 0, top_p: 0, min_p: 0, seed: 0, num_ctx: 0 }),
    );
    expect(generation.think).toBe(false);
    expect(generation.top_k).toBe(0);
    expect(generation.top_p).toBe(0);
    expect(generation.min_p).toBeUndefined();
    expect(generation.seed).toBeUndefined();
    expect(generation.num_ctx).toBeUndefined();
  });
});
