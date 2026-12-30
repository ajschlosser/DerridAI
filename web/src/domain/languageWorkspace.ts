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
import type { ProviderProfile } from "../api/system";

// Pure helpers for the Languages workspace, extracted from the Languages view so they can be
// unit-tested without mounting it. All five are copied verbatim except `localeDisplayName`: in
// the view it read the interface locale from the i18n store, which a pure module cannot import.
// It takes the locale as a parameter instead, so callers pass their current locale (the view
// passes `i18n.locale`).

/**
 * Warns about models that are poor fits for translating a language dictionary. Returns null when
 * no known risk applies — including empty and "auto" model ids — otherwise the risk kind and the
 * model string exactly as supplied. Tiers are checked in order: embedding and reranking models,
 * code-focused models, small general-purpose models (the phi-mini, tinyllama, smollm, orca-mini,
 * and stablelm families), then any model at or below 4.5B parameters.
 */
export function translationRiskForModel(model: string) {
  const id = model.trim().toLowerCase();
  if (!id || id === "auto") return null;
  if (
    /(?:bge(?:-|_)|nomic[-_.]?embed|mxbai[-_.]?embed|all[-_.]?minilm|e5[-_.]|gte[-_.]|rerank|cross[-_.]?encoder)/i.test(
      id,
    )
  ) {
    return { kind: "embedding", label: model };
  }
  if (
    /(?:codegemma|codellama|starcoder|deepseek[^/:]*coder|qwen[^/:]*coder|granite[^/:]*code)/i.test(
      id,
    )
  ) {
    return { kind: "code", label: model };
  }
  if (/(?:phi[-_. ]?[34]?[-_. ]?mini|tinyllama|smollm|orca[-_. ]?mini|stablelm)/i.test(id)) {
    return { kind: "language", label: model };
  }
  const size = id.match(/(?:^|[^0-9])(\d+(?:\.\d+)?)b(?:[^a-z]|$)/i);
  if (size && Number(size[1]) <= 4.5) return { kind: "small", label: model };
  return null;
}

// A language's flag is plain stored data; nothing here depends on which language it is.
export function flagFor(_code: string, stored = "🌐") {
  return stored || "🌐";
}

/**
 * The language name for a locale code, in the given interface locale, from the browser's CLDR
 * data. An unknown or malformed code is shown as the code itself. (`locale` replaces the i18n
 * store ref that the view version read directly; see the note at the top of this file.)
 */
export function localeDisplayName(code: string, locale: string) {
  try {
    return new Intl.DisplayNames([locale], { type: "language" }).of(code) || code;
  } catch {
    return code;
  }
}

/**
 * The flag emoji for a locale code's region subtag (for example "fr-CA" → the Canadian flag).
 * Shows the globe when the code carries no two-letter region or cannot be parsed at all.
 */
export function regionFlagForLocale(code: string) {
  try {
    const region = new Intl.Locale(code.replaceAll("_", "-")).region;
    if (!region || !/^[A-Z]{2}$/i.test(region)) return "🌐";
    return region
      .toUpperCase()
      .replace(/[A-Z]/g, (char) => String.fromCodePoint(127397 + char.charCodeAt(0)));
  } catch {
    return "🌐";
  }
}

/**
 * Builds the generation settings sent with a language-translation install from a provider
 * profile. Fields the profile leaves unset fall back to fixed defaults (temperature 0, top_k 0,
 * top_p 1, mirostat 0) or are omitted entirely. Note the two fallback styles: fields combined
 * with `||` treat an explicit zero (or empty string) as unset, while fields combined with `??`
 * keep it.
 */
export function providerGeneration(profile: ProviderProfile) {
  const value = (key: string) => profile[key];
  return {
    num_ctx: value("num_ctx") || undefined,
    num_predict: value("metadata_num_predict") || value("num_predict") || undefined,
    think: value("think") ?? undefined,
    temperature: value("temperature") ?? 0,
    top_k: value("top_k") ?? 0,
    top_p: value("top_p") ?? 1,
    min_p: value("min_p") || undefined,
    repeat_penalty: value("repeat_penalty") || undefined,
    seed: value("seed") || undefined,
    mirostat: value("mirostat") ?? 0,
    mirostat_eta: value("mirostat_eta") || undefined,
    mirostat_tau: value("mirostat_tau") || undefined,
    keep_alive: value("keep_alive") || undefined,
  };
}
