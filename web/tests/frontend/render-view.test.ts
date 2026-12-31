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

const calls = vi.hoisted(() => ({
  unmountOperationsPanel: vi.fn(),
}));
vi.mock("../../src/domain/operationsPanelHost", () => ({
  unmountOperationsPanel: calls.unmountOperationsPanel,
}));

import { renderView, repaintAfterLocationChange } from "../../src/domain/sharedNavigation";
import { setShellRefreshHook } from "../../src/domain/sharedWorkspaceStorage";
import { state } from "../../src/domain/sharedUrlState";

afterEach(() => {
  document.body.innerHTML = "";
  setShellRefreshHook(() => {});
});

describe("renderView", () => {
  it("only refreshes the shell on native Vue routes without #main", () => {
    const refresh = vi.fn();
    setShellRefreshHook(refresh);
    const before = state.view;
    expect(renderView()).toBeNull();
    expect(refresh).toHaveBeenCalled();
    expect(state.view).toBe(before);
  });
});

describe("native-route operations panel teardown", () => {
  // The operations view owns its panel lifecycle: it mounts the panel in
  // onMounted and unmounts it in onBeforeUnmount. A compatibility resync
  // that lands while the view is still mounted — a history pop back onto
  // the same route, a URL-state write — used to tear the freshly mounted
  // panel down, blanking the page with no error and no recovery.
  const operationsDom =
    '<main class="vue-native-page operations-page"><div id="operationsPanelHost"></div></main>';

  it("repaintAfterLocationChange keeps the panel while its host is mounted", () => {
    document.body.innerHTML = operationsDom;
    repaintAfterLocationChange();
    expect(calls.unmountOperationsPanel).not.toHaveBeenCalled();
  });

  it("renderView keeps the panel while its host is mounted", () => {
    document.body.innerHTML = operationsDom;
    renderView();
    expect(calls.unmountOperationsPanel).not.toHaveBeenCalled();
  });

  it("repaintAfterLocationChange releases a leftover panel whose host is gone", () => {
    document.body.innerHTML = '<main class="vue-native-page help-page"></main>';
    repaintAfterLocationChange();
    expect(calls.unmountOperationsPanel).toHaveBeenCalledTimes(1);
  });
});
