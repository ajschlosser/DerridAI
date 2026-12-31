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

describe("SourceDerivedLabel", () => {
  beforeEach(() => setActivePinia(createPinia()));

  it("names the origin asset and the applied unit rule", () => {
    const wrapper = mount(SourceDerivedLabel, {
      props: { originId: "pdf-c3ed1f900c36c3f2641cfacf", policy: { mode: "paragraph", per: 3 } },
    });
    const text = wrapper.text();
    expect(text).toContain("Derived unit");
    expect(text).toContain("Every paragraph");
    expect(text).toContain("pdf-c3ed1f900c36c3f2641cfacf");
  });

  it("omits the rule when no policy was applied or it is the default", () => {
    for (const policy of [null, undefined, { mode: "default" } as const]) {
      const wrapper = mount(SourceDerivedLabel, {
        props: { originId: "pdf-abc", policy },
      });
      const text = wrapper.text();
      expect(text).toContain("Derived unit");
      expect(text).toContain("pdf-abc");
      expect(text).not.toContain("unit rule");
    }
  });

  it("renders nothing without an origin asset", () => {
    const wrapper = mount(SourceDerivedLabel, { props: { originId: "" } });
    expect(wrapper.text()).toBe("");
  });
});
