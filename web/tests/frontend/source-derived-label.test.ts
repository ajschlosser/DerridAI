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

import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it } from "vitest";
import SourceDerivedLabel from "../../src/components/sources/SourceDerivedLabel.vue";
import type { SourceUnitPolicy } from "../../src/api/corpus";

function labelFor(policy: SourceUnitPolicy | null | undefined, originId = "pdf-abc") {
  const wrapper = mount(SourceDerivedLabel, { props: { originId, policy } });
  return wrapper.text();
}

describe("SourceDerivedLabel", () => {
  beforeEach(() => setActivePinia(createPinia()));

  it("names the origin asset and the applied unit rule", () => {
    const text = labelFor({ mode: "paragraph", per: 3 }, "pdf-c3ed1f900c36c3f2641cfacf");
    expect(text).toContain("Derived unit");
    expect(text).toContain("Every 3 paragraphs");
    expect(text).toContain("pdf-c3ed1f900c36c3f2641cfacf");
  });

  it("omits the rule when no policy was applied or it is the default", () => {
    for (const policy of [null, undefined, { mode: "default" } as const]) {
      const text = labelFor(policy);
      expect(text).toContain("Derived unit");
      expect(text).toContain("pdf-abc");
      expect(text).not.toContain("unit rule");
    }
  });

  it("renders nothing without an origin asset", () => {
    const wrapper = mount(SourceDerivedLabel, { props: { originId: "" } });
    expect(wrapper.text()).toBe("");
  });

  // The rule is only useful if it says what the units actually are: a
  // grouping size, a window size or a segmentation language changes the rule
  // even when the mode name stays the same.
  it("states the grouping size for grouped sentences", () => {
    expect(labelFor({ mode: "sentence", per: 5 })).toContain("Every 5 sentences");
  });

  it("names the mode alone when grouping is absent or out of the accepted range", () => {
    expect(labelFor({ mode: "sentence" })).toContain("Every sentence");
    expect(labelFor({ mode: "paragraph" })).toContain("Every paragraph");
    for (const per of [0, 1, 51, -3, "3", 2.5, null]) {
      expect(labelFor({ mode: "sentence", per } as unknown as SourceUnitPolicy)).toContain(
        "Every sentence",
      );
    }
  });

  it("states the actual window size for character rules", () => {
    expect(labelFor({ mode: "chars", chars: 500 })).toContain("Every 500 characters");
  });

  it("falls back to the mode name when the window size is missing or unusable", () => {
    expect(labelFor({ mode: "chars" })).toContain("Every n characters");
    for (const chars of [0, 59, 20001, "500", null]) {
      expect(labelFor({ mode: "chars", chars } as unknown as SourceUnitPolicy)).toContain(
        "Every n characters",
      );
    }
  });

  it("describes automatic segmentation with its paragraph limit", () => {
    const text = labelFor({ mode: "auto", max_chars: 800 });
    expect(text).toContain("800");
    expect(text).toContain("divided into sentences");
  });

  it("describes automatic segmentation generically when the limit is missing or unusable", () => {
    const text = labelFor({ mode: "auto" } as SourceUnitPolicy);
    expect(text).toContain("Automatic");
    expect(text).not.toContain("pdf_corpus.units_mode_auto");
    for (const max_chars of [0, 59, 100001, "800", null]) {
      expect(labelFor({ mode: "auto", max_chars } as unknown as SourceUnitPolicy)).not.toContain(
        "pdf_corpus.",
      );
    }
  });

  it("names the segmentation language in the reader's language", () => {
    expect(labelFor({ mode: "sentence", language: "fr" })).toContain("in French");
    expect(labelFor({ mode: "auto", max_chars: 800, language: "de" })).toContain("in German");
  });

  it("does not name a language for rules that never consulted it", () => {
    expect(labelFor({ mode: "paragraph", language: "fr" })).not.toContain("French");
    expect(labelFor({ mode: "line", language: "fr" })).not.toContain("French");
    expect(labelFor({ mode: "chars", chars: 500, language: "fr" })).not.toContain("French");
  });

  it("shows the stored code when the platform cannot name it, and ignores blanks", () => {
    // "sh" is a valid ISO 639-1 shape; whatever the platform returns, the
    // label must render something truthful and never crash.
    const text = labelFor({ mode: "sentence", language: "sh" });
    expect(text).toContain("unit rule");
    expect(labelFor({ mode: "sentence", language: "  " })).toContain("Every sentence");
    expect(labelFor({ mode: "sentence", language: "" })).toContain("Every sentence");
  });

  it("survives legacy, malformed and unknown policies", () => {
    // A policy without a mode carries no rule to name.
    expect(labelFor({ language: "fr" } as unknown as SourceUnitPolicy)).not.toContain("unit rule");
    // A mode outside the current vocabulary: show the stored token, not a
    // fabricated rule and not a broken translation key.
    const text = labelFor({ mode: "tokens" } as unknown as SourceUnitPolicy);
    expect(text).toContain("tokens");
    expect(text).not.toContain("pdf_corpus.");
    // A non-string mode degrades to its stored text rather than crashing.
    expect(labelFor({ mode: 7 } as unknown as SourceUnitPolicy)).toContain("7");
    // A policy that is not an object at all (legacy metadata) must not throw.
    expect(labelFor("sentence" as unknown as SourceUnitPolicy)).not.toContain("unit rule");
  });
});
