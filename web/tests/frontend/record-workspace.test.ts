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

import { describe, expect, it, vi } from "vitest";
import { createRecordWorkspace } from "../../src/domain/recordWorkspace";
import { createRuntimeState } from "../../src/state/runtimeState";

// The rendered Record view is covered by the legacy baseline's record scenarios (recorded before this logic moved);
// these pin the commands that do not need a full workspace to run.
function setup(overrides: Record<string, unknown> = {}) {
  const state = createRuntimeState() as unknown as Record<string, any>;
  const calls: string[] = [];
  const deps = new Proxy(
    { state, tr: (_key: string, fallback: string) => fallback, ...overrides } as Record<
      string,
      unknown
    >,
    {
      get: (target, name: string) => {
        if (name in target) return target[name];
        return vi.fn(() => {
          if (name === "persistRecordViewPreferences" || name === "syncUrl") calls.push(name);
        });
      },
    },
  );
  const workspace = createRecordWorkspace(deps as never) as Record<
    string,
    (...args: unknown[]) => unknown
  >;
  return { state, calls, workspace };
}

describe("record workspace commands", () => {
  it("sets the find text, saves and syncs the URL", () => {
    const { state, calls, workspace } = setup();
    expect(workspace.setRecordWorkspaceFind("outside")).toBe("outside");
    expect(state.recordFind).toBe("outside");
    expect(calls).toEqual(["persistRecordViewPreferences", "syncUrl"]);
    expect(workspace.setRecordWorkspaceFind(null)).toBe("");
  });

  it("refuses to save changes for a researcher or a role that cannot edit", async () => {
    await expect(
      setup({ isResearcher: () => true, canUse: () => true }).workspace.saveCurrentRecordChanges({
        text: "x",
      }),
    ).rejects.toThrow("Your role cannot edit local records.");
    await expect(
      setup({ isResearcher: () => false, canUse: () => false }).workspace.saveCurrentRecordChanges({
        text: "x",
      }),
    ).rejects.toThrow("Your role cannot edit local records.");
  });

  it("needs a loaded record to save changes", async () => {
    const { workspace } = setup({
      isResearcher: () => false,
      canUse: () => true,
      activeFile: () => null,
    });
    await expect(workspace.saveCurrentRecordChanges({ text: "x" })).rejects.toThrow(
      "No record selected",
    );
  });

  // A researcher's "load newer" must read the server's current copy of the record on
  // screen instead of restating a cached store page, and a server failure must stay
  // visible so the reader keeps the newer-data notice.
  function researcherSetup(api: (...args: unknown[]) => Promise<unknown>) {
    const harness = setup({
      isResearcher: () => true,
      api,
      researcherDbRecords: () => [{ _chroma_id: "c1", record_id: "r9", text: "cached" }],
    });
    harness.state.activeStore = "s";
    harness.state.researcherRecordId = "c1";
    const current = harness.workspace.researcherCurrentRecord as (
      options?: { fresh?: boolean },
      established?: { serverFetched: boolean },
    ) => Promise<Record<string, unknown> | null>;
    return { ...harness, current };
  }

  // The out-parameter reports whether the returned record object came from the
  // server: a view acknowledges a newer-data notice only when it did.
  async function callCurrent(
    current: ReturnType<typeof researcherSetup>["current"],
    options?: { fresh?: boolean },
  ) {
    const established = { serverFetched: false };
    const record = await current(options, established);
    return { record, serverFetched: established.serverFetched };
  }

  it("serves an ordinary researcher read from the merged cache without a server call", async () => {
    const api = vi.fn(async () => ({ _chroma_id: "c1", record_id: "r9", text: "fresh" }));
    const { current } = researcherSetup(api);

    const { record, serverFetched } = await callCurrent(current);
    expect(api).not.toHaveBeenCalled();
    expect(record?.text).toBe("cached");
    expect(serverFetched).toBe(false);
  });

  it("a fresh researcher read asks the server for the current record", async () => {
    const api = vi.fn(async (..._args: unknown[]) => ({
      _chroma_id: "c1",
      record_id: "r9",
      text: "fresh",
    }));
    const { current } = researcherSetup(api);

    const { record, serverFetched } = await callCurrent(current, { fresh: true });
    expect(api).toHaveBeenCalledTimes(1);
    expect(String(api.mock.calls[0][0])).toContain("/api/stores/s/records/c1");
    expect(record?.text).toBe("fresh");
    expect(serverFetched).toBe(true);
  });

  it("a fresh researcher read surfaces a server failure instead of the cached copy", async () => {
    const api = vi.fn(async () => {
      const error = new Error("store unavailable");
      Object.assign(error, { status: 500 });
      throw error;
    });
    const { current } = researcherSetup(api);

    await expect(callCurrent(current, { fresh: true })).rejects.toThrow("store unavailable");
  });

  it("a fresh read of a record the server no longer has falls back like any other miss", async () => {
    const api = vi.fn(async () => {
      const error = new Error("gone");
      Object.assign(error, { status: 404 });
      throw error;
    });
    const { state, current } = researcherSetup(api);
    state.storeRecords = [{ _chroma_id: "c2", record_id: "r8" }];

    const { record, serverFetched } = await callCurrent(current, { fresh: true });
    expect(record?.record_id).toBe("r8");
    expect(state.researcherRecordId).toBe("c2");
    // The stand-in is not the current data the reader asked for: the caller
    // must be able to tell, so a "load newer" does not acknowledge on it.
    expect(serverFetched).toBe(false);
  });

  it("a fresh read surfaces a store-list failure instead of reporting no records", async () => {
    // Without this, a fresh read would render "no records" for a store-list
    // outage and the view would acknowledge a notice the read never covered.
    const harness = setup({
      isResearcher: () => true,
      api: vi.fn(async () => ({ _chroma_id: "c1" })),
      refreshStores: vi.fn(async () => {
        throw new Error("stores unavailable");
      }),
      researcherDbRecords: () => [],
    });
    // The workspace state groups are shared across setups in one run; this
    // test is about the store list being absent, so say so explicitly.
    harness.state.activeStore = "";
    harness.state.researcherRecordId = "c1";
    const current = harness.workspace.researcherCurrentRecord as (
      options?: { fresh?: boolean },
      established?: { serverFetched: boolean },
    ) => Promise<Record<string, unknown> | null>;

    await expect(current({ fresh: true })).rejects.toThrow("stores unavailable");
    // The ordinary read keeps its best-effort behavior.
    await expect(current()).resolves.toBeNull();
  });
});
