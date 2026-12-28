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

import { beforeEach, describe, expect, it, vi } from "vitest";
import { state } from "../../src/domain/sharedUrlState";

vi.mock("../../src/domain/sharedPdfExplorerRenderer", () => ({
  extractPdfPageSmart: vi.fn(),
}));
vi.mock("../../src/composables/notifications", () => ({ toast: vi.fn() }));

import { extractPdfPageSmart } from "../../src/domain/sharedPdfExplorerRenderer";
import { toast } from "../../src/composables/notifications";
import {
  cleanPdfPageWithLlm,
  draftPdfPageWithLlm,
  linkPdfPageWithLlm,
} from "../../src/domain/pdfPageLlmActions";

const extractMock = vi.mocked(extractPdfPageSmart);
const toastMock = vi.mocked(toast);

// The prepare-failure toasts interpolate the failure detail; a non-Error
// throw must not render as "undefined" in user-facing copy.
describe("pdf page LLM action failure toasts", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    state.pdf.page = 1;
    state.pdf.name = "page.pdf";
    state.pdf.title = "Title";
    state.pdf.author = "";
    state.files = [{ id: "f", name: "f.jsonl", records: [], dirty: new Set() }];
  });

  it.each([
    ["clean", () => cleanPdfPageWithLlm()],
    ["draft", () => draftPdfPageWithLlm()],
    ["link", () => linkPdfPageWithLlm()],
  ])("%s prepare failure keeps the detail readable for a non-Error throw", async (_name, run) => {
    extractMock.mockRejectedValue("boom");
    await run();
    expect(toastMock).toHaveBeenCalledTimes(1);
    const message = String(toastMock.mock.calls[0]?.[0] ?? "");
    expect(message).toContain("boom");
    expect(message).not.toContain("undefined");
  });
});
