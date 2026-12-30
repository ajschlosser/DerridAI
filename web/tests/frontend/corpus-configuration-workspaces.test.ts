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
import { describe, expect, it } from "vitest";
import CorpusExecutionSettings from "../../src/components/corpus-builder/CorpusExecutionSettings.vue";
import CorpusHandsFreeSettings from "../../src/components/corpus-builder/CorpusHandsFreeSettings.vue";
import CorpusMetadataConfiguration from "../../src/components/corpus-builder/CorpusMetadataConfiguration.vue";
import CorpusAdvancedConfiguration from "../../src/components/corpus-builder/CorpusAdvancedConfiguration.vue";

const schemaChoices = [
  {
    id: "default",
    name: "DerridAI default",
    description: "Default scholarly metadata",
    builtin: true,
    field_count: 8,
    groups: ["discourse"],
    hash: "hash",
  },
  {
    id: "custom",
    name: "Attribution study",
    description: "Custom scholarly metadata",
    builtin: false,
    field_count: 12,
    groups: ["discourse", "attribution"],
    hash: "custom-hash",
  },
];

describe("Corpus Builder configuration workspaces", () => {
  it("owns both metadata schema and run-guidance surfaces in one tabpanel", async () => {
    const wrapper = mount(CorpusMetadataConfiguration, {
      props: {
        schemaId: "custom",
        runGuidance: {},
        schemaChoices,
        chosenSchema: schemaChoices[1],
        runGuidanceFields: [{ name: "speaker", label: "Speaker", group: "Discourse" }],
        disabled: false,
      },
    });

    const panel = wrapper.get("#corpus-config-panel-metadata");
    expect(panel.attributes("role")).toBe("tabpanel");
    expect(panel.attributes("aria-labelledby")).toBe("corpus-config-tab-metadata");
    expect(
      Array.from(panel.element.children).filter((element) => element.tagName === "DETAILS"),
    ).toHaveLength(2);

    await wrapper.get("button").trigger("click");
    expect(wrapper.emitted("manageSchemas")).toHaveLength(1);

    await wrapper.get("select").setValue("default");
    expect(wrapper.emitted("update:schemaId")?.at(-1)).toEqual(["default"]);
  });

  it("owns hands-free and execution settings in one advanced tabpanel", () => {
    const wrapper = mount(CorpusAdvancedConfiguration, {
      props: {
        handsFree: {
          enabled: false,
          passes: 1,
          min_confidence: 0.8,
          unresolved: "best_guess",
          accept_records: true,
          publish: false,
        },
        generation: {},
        stageLimits: {},
        stageTimeouts: {},
        maxConcurrentRequests: 1,
        useProfileDefaults: true,
        disabled: false,
      },
    });

    const panel = wrapper.get("#corpus-config-panel-advanced");
    expect(panel.attributes("role")).toBe("tabpanel");
    expect(panel.attributes("aria-labelledby")).toBe("corpus-config-tab-advanced");
    expect(wrapper.findComponent(CorpusHandsFreeSettings).exists()).toBe(true);
    expect(wrapper.findComponent(CorpusExecutionSettings).exists()).toBe(true);
  });

  it("forwards execution-setting changes without moving provider policy into the view", () => {
    const wrapper = mount(CorpusAdvancedConfiguration, {
      props: {
        handsFree: {
          enabled: false,
          passes: 1,
          min_confidence: 0.8,
          unresolved: "best_guess",
          accept_records: true,
          publish: false,
        },
        generation: { num_ctx: 8192 },
        stageLimits: { segmentation_window_tokens: 5000 },
        stageTimeouts: { segmentation: 300 },
        maxConcurrentRequests: 2,
        useProfileDefaults: false,
        disabled: false,
      },
    });

    wrapper.findComponent(CorpusExecutionSettings).vm.$emit("update:generation", {
      num_ctx: 16384,
    });

    expect(wrapper.emitted("update:generation")?.at(-1)).toEqual([{ num_ctx: 16384 }]);
  });
});
