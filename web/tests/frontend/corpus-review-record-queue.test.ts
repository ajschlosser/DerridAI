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
import { nextTick } from "vue";
import { describe, expect, it } from "vitest";
import type { CorpusRecord } from "../../src/api/corpus";
import { queueRowFromRecord } from "../../src/features/corpus-builder/domain/queueRows";
import { useI18nStore } from "../../src/stores/i18n";
import CorpusReviewRecordQueue from "../../src/components/corpus-builder/CorpusReviewRecordQueue.vue";

function record(overrides: Partial<CorpusRecord> = {}): CorpusRecord {
  return {
    record_id: "record-1",
    text: "A record under review.",
    text_length: 22,
    inline_citation: "Derrida, p. 12",
    source_block_ids: ["block-1"],
    source_spans: [],
    review_state: "ready",
    ...overrides,
  };
}

function row(overrides: Partial<CorpusRecord> = {}) {
  return queueRowFromRecord(record(overrides));
}

function mountQueue(overrides: Record<string, unknown> = {}) {
  return mount(CorpusReviewRecordQueue, {
    props: {
      rows: [row()],
      recordTotal: 1,
      selectedRecordId: "record-1",
      selectedReviewIds: new Set<string>(),
      allVisibleSelected: false,
      loading: false,
      hydrated: true,
      disabled: false,
      ...overrides,
    },
  });
}

describe("Corpus Builder review record queue", () => {
  it("exposes the queue root used by focus and viewport restoration", () => {
    const wrapper = mountQueue();

    expect(wrapper.emitted("rootChange")?.[0]?.[0]).toBe(wrapper.get("nav").element);

    wrapper.unmount();
    expect(wrapper.emitted("rootChange")?.at(-1)).toEqual([null]);
  });

  it("leads each row with the short sequence number but keeps the full ID for assistive technology", () => {
    const wrapper = mountQueue({
      rows: [row({ record_id: "derrida-jacques-on-cosmopolitanism-00012" })],
    });
    const head = wrapper.get(".record-row-head b");
    expect(head.get("[aria-hidden='true']").text()).toBe("#12");
    expect(head.get(".sr-only").text()).toBe("derrida-jacques-on-cosmopolitanism-00012");
    expect(head.attributes("title")).toBe("derrida-jacques-on-cosmopolitanism-00012");
  });

  it("pages the list from a footer that appears only when there is more than one page", async () => {
    const single = mountQueue({ pageNumber: 1, pageCount: 1 });
    expect(single.find(".pager").exists()).toBe(false);
    const wrapper = mountQueue({
      pageNumber: 2,
      pageCount: 3,
      hasPreviousPage: true,
      hasNextPage: true,
    });
    expect(wrapper.get(".pager").text()).toContain("2 / 3");
    const [previous, next] = wrapper.findAll(".pager button");
    await previous.trigger("click");
    await next.trigger("click");
    expect(wrapper.emitted("previousPage")).toHaveLength(1);
    expect(wrapper.emitted("nextPage")).toHaveLength(1);
  });

  it("shows an ID without a trailing sequence number unchanged", () => {
    const wrapper = mountQueue({ rows: [row({ record_id: "intro" })] });
    expect(wrapper.get(".record-row-head b [aria-hidden='true']").text()).toBe("intro");
  });

  it("preserves active-row and queue-selection semantics", async () => {
    const wrapper = mountQueue();

    expect(wrapper.get(".record-row").attributes("aria-current")).toBe("true");

    await wrapper.get(".record-select input").setValue(true);
    expect(wrapper.emitted("toggleRecord")?.at(-1)).toEqual(["record-1", true]);

    await wrapper.get(".select-visible input").setValue(true);
    expect(wrapper.emitted("toggleVisible")?.at(-1)).toEqual([true]);

    await wrapper.get(".record-row").trigger("click");
    expect(wrapper.emitted("selectRecord")?.at(-1)?.[0]).toMatchObject({
      record_id: "record-1",
    });
  });

  it("keeps queued Records as Preparing with the original refresh icon", () => {
    const wrapper = mountQueue({
      rows: [row({ review_state: "preparing" })],
    });

    expect(wrapper.get(".record-row-status").text()).toBe("Preparing");
    expect(wrapper.find(".record-processing-spinner").exists()).toBe(false);
    expect(wrapper.find(".record-state-icon svg").exists()).toBe(true);
  });

  it("shows only actively processing Records as Enriching with a spinner", () => {
    const wrapper = mountQueue({
      rows: [row({ review_state: "preparing" })],
      activeProcessingRecordIds: new Set(["record-1"]),
    });

    expect(wrapper.get(".record-row-status").text()).toBe("Enriching");
    expect(wrapper.find(".record-processing-spinner").exists()).toBe(true);
    expect(wrapper.find(".record-state-icon svg").exists()).toBe(false);
  });

  it("renders non-colour state cues and the LLM-processed marker", () => {
    const wrapper = mountQueue({
      rows: [
        row({
          review_state: "ready",
          metadata_enrichment_finished: true,
        }),
      ],
    });

    expect(wrapper.get(".record-state-icon").attributes("data-state")).toBe("ready");
    expect(wrapper.find(".record-llm-processed").exists()).toBe(true);
  });

  it("surfaces source warnings as a dedicated action", async () => {
    const warned = row({
      source_quality_issues: [{ code: "ocr_noise", severity: "warning" }],
    });
    const wrapper = mountQueue({ rows: [warned] });

    await wrapper.get(".record-source-warn").trigger("click");

    expect(wrapper.emitted("sourceWarning")?.at(-1)?.[0]).toMatchObject({
      record_id: "record-1",
    });
  });

  it("shows loading and empty recovery states", async () => {
    const loading = mountQueue({ rows: [], recordTotal: 0, loading: true, hydrated: false });
    expect(loading.text()).toContain("Loading");

    const empty = mountQueue({ rows: [], recordTotal: 0, loading: false, hydrated: true });
    await empty.get(".rail-empty button").trigger("click");
    expect(empty.emitted("showAll")).toHaveLength(1);
  });

  it("keeps the LLM-processed tooltip in step with a locale switch", async () => {
    const wrapper = mountQueue({ rows: [row({ metadata_enrichment_finished: true })] });
    const tooltip = () => document.querySelector(".ui-tooltip-content")?.textContent?.trim() ?? "";
    expect(tooltip()).toContain("waiting for human review");

    const i18n = useI18nStore();
    i18n.locale = "fr-CA";
    i18n.dictionary = {
      "pdf_corpus.llm_processed_help":
        "Exécution d'enrichissement terminée ; examen humain en attente.",
    };
    await nextTick();

    expect(tooltip()).toContain("examen humain en attente");
    wrapper.unmount();
  });
});
