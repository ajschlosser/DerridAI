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
import { followResource } from "../../src/realtime/follow";

// A minimal stand-in for the realtime client: followResource only reads status/live
// and registers handlers. The fallback timer drives the assertions below.
function fakeClient(status = "idle") {
  return {
    status,
    live: false,
    subscribe: vi.fn(() => vi.fn()),
    onResync: vi.fn(() => vi.fn()),
    onStatus: vi.fn(() => vi.fn()),
  };
}

describe("followResource", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("survives a rejecting refresh and keeps the fallback chain alive", async () => {
    vi.useFakeTimers();
    const client = fakeClient();
    let calls = 0;
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    const stop = followResource({
      topic: "job:j1",
      fallbackMs: 100,
      refresh: () => {
        calls += 1;
        if (calls === 1) throw new Error("transient network failure");
        return undefined;
      },
      client: client as never,
    });
    // The first fallback tick rejects; the chain must re-arm for the next tick.
    await vi.advanceTimersByTimeAsync(100);
    expect(calls).toBe(1);
    await vi.advanceTimersByTimeAsync(100);
    expect(calls).toBe(2);
    expect(warn).toHaveBeenCalled();
    stop();
  });

  it("stops following when isDone turns true after a refresh", async () => {
    vi.useFakeTimers();
    const client = fakeClient();
    let calls = 0;
    let done = false;
    const stop = followResource({
      topic: "job:j1",
      fallbackMs: 100,
      isDone: () => done,
      refresh: () => {
        calls += 1;
        if (calls === 2) done = true;
        return undefined;
      },
      client: client as never,
    });
    await vi.advanceTimersByTimeAsync(300);
    expect(calls).toBe(2);
    await vi.advanceTimersByTimeAsync(300);
    // isDone stopped the follow: no third refresh runs.
    expect(calls).toBe(2);
    stop();
  });
});
