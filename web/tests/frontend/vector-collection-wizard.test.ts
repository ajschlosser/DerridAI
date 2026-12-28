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

import { afterEach, describe, expect, it, vi } from "vitest";
import { createVectorCollectionBridge } from "../../src/domain/vectorCollectionBridge";
import { esc, icon } from "../../src/domain/html";

// The wizard renders its steps as template strings into dialog.innerHTML;
// every user-influenced value must pass through esc() like the rest of the
// renderer does. The dimension field is free text, so a crafted value must
// never reach the review step as live markup.
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

function openWizard() {
  const bridge = createVectorCollectionBridge({
    state: {},
    workIndex: () => new Map([["W", { work: "W", rows: [{ record_id: "r", text: "t" }] }]]),
    recordStores: () => [],
    tr: (_key: string, fallback = "") => fallback,
    trf: (_key: string, fallback = "") => String(fallback),
    esc,
    icon,
    api: vi.fn(async () => ({})),
    refreshStores: vi.fn(async () => undefined),
    persistVectorPreferences: vi.fn(),
    upsertRows: vi.fn(async () => true),
    decorateDisabledControls: vi.fn(),
    showAppModal: vi.fn(),
  });
  bridge.openCollectionCreationWizard({});
  const dialog = document.querySelector("dialog.collection-wizard-dialog");
  expect(dialog).not.toBeNull();
  return dialog as HTMLDialogElement;
}

describe("vector collection wizard", () => {
  afterEach(() => {
    document.querySelectorAll("dialog.collection-wizard-dialog").forEach((d) => d.remove());
  });

  it("escapes the free-text dimension value on the review step", async () => {
    const dialog = openWizard();
    const payload = '<img src=x onerror="window.__wizardXss=1">';
    // Step 0 (source) -> step 1 (retrieval): the default name is non-empty.
    dialog.querySelector<HTMLButtonElement>("#wizardNext")?.click();
    await tick();
    const dimension = dialog.querySelector<HTMLInputElement>("#wizardEmbeddingDimension");
    expect(dimension).not.toBeNull();
    dimension!.value = payload;
    // Step 1 -> preflight -> step 2 (review); the preflight resolves without
    // an embedding_dimension, so the review step falls back to the form value.
    dialog.querySelector<HTMLButtonElement>("#wizardNext")?.click();
    await tick();
    await tick();
    const html = dialog.innerHTML;
    expect(html).not.toContain("<img src=x");
    expect(html).toContain("&lt;img");
    expect((window as unknown as Record<string, unknown>).__wizardXss).toBeUndefined();
  });
});
