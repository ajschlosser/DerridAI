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

import { nextTick, ref, type ComputedRef, type Ref } from "vue";
import { useI18nStore } from "../stores/i18n";
import { searchWorkspace } from "../domain/sharedSearchWorkspace";
import { toast } from "./notifications";
import type { RecentSearchEntry, SavedSearchView, SearchWorkspaceSnapshot } from "../types/search";

/** Borrowed state and callbacks the saved-searches workspace needs from its view. */
export interface SavedSearchesDeps {
  /** Build an account-scoped browser-storage key for the signed-in account. */
  accountStorageKey: (baseKey: string) => string;
  /** The applied workspace snapshot; recent entries record its scope and method. */
  snapshot: Ref<SearchWorkspaceSnapshot | null>;
  /** The live query draft a recent entry records. */
  query: Ref<string>;
  /** True when facet or advanced filters narrow the current view. */
  hasFilters: ComputedRef<boolean>;
  /**
   * Invalidate the in-flight database search and re-read the workspace from a
   * saved view's share href. The view owns the read pipeline; restoring a view
   * describes a different search, so its results are not yet known.
   */
  restoreSavedView: (href: string) => Promise<unknown>;
}

/**
 * Own the saved-searches workspace for one Search view: the named saved
 * views and recent searches kept in account-scoped browser storage, the
 * save/views dialogs (including their focus behavior), the share-link copy,
 * and the recent-search recording the query pipeline triggers.
 *
 * Restoring a saved view crosses into the view's read pipeline, so the
 * composable delegates that step through `restoreSavedView`; everything
 * else — storage reads and writes (their caps included), dialog opening,
 * closing, and focusing — stays inside the composable. Browser-storage
 * failures are swallowed: the lists are a convenience and must never
 * block Search.
 */
export function useSavedSearches(deps: SavedSearchesDeps) {
  const i18n = useI18nStore();
  const saveViewName = ref("");
  const savedViews = ref<SavedSearchView[]>([]);
  const recentSearches = ref<RecentSearchEntry[]>([]);
  const viewsDialog = ref<HTMLDialogElement | null>(null);
  const saveDialog = ref<HTMLDialogElement | null>(null);

  function loadSavedState() {
    try {
      savedViews.value =
        JSON.parse(
          localStorage.getItem(deps.accountStorageKey("derridai.search.savedViews.v1")) || "[]",
        ) || [];
    } catch {
      savedViews.value = [];
    }
    try {
      recentSearches.value =
        JSON.parse(
          localStorage.getItem(deps.accountStorageKey("derridai.search.recent.v1")) || "[]",
        ) || [];
    } catch {
      recentSearches.value = [];
    }
  }
  function persistSavedViews() {
    try {
      localStorage.setItem(
        deps.accountStorageKey("derridai.search.savedViews.v1"),
        JSON.stringify(savedViews.value.slice(0, 40)),
      );
    } catch {
      // Browser storage is a convenience only; quota/privacy failures must not block Search.
    }
  }
  function persistRecent() {
    try {
      localStorage.setItem(
        deps.accountStorageKey("derridai.search.recent.v1"),
        JSON.stringify(recentSearches.value.slice(0, 12)),
      );
    } catch {
      // Browser storage is a convenience only; quota/privacy failures must not block Search.
    }
  }

  function openSavedViews() {
    loadSavedState();
    viewsDialog.value?.showModal();
    void nextTick(() => viewsDialog.value?.querySelector<HTMLElement>("button")?.focus());
  }
  function closeSavedViews() {
    viewsDialog.value?.close();
  }
  function openSaveView() {
    saveViewName.value = "";
    saveDialog.value?.showModal();
    void nextTick(() => saveDialog.value?.querySelector<HTMLInputElement>("input")?.focus());
  }
  function closeSaveView() {
    saveDialog.value?.close();
  }
  function saveCurrentView() {
    const name = saveViewName.value.trim();
    if (!name) return;
    const href = searchWorkspace.getSearchShareHref();
    const now = new Date().toISOString();
    const existing = savedViews.value.find(
      (item) => item.name.toLocaleLowerCase() === name.toLocaleLowerCase(),
    );
    if (existing) {
      existing.href = href;
      existing.updated_at = now;
    } else
      savedViews.value.unshift({
        id: crypto.randomUUID(),
        name,
        href,
        created_at: now,
        updated_at: now,
      });
    persistSavedViews();
    closeSaveView();
    toast(i18n.t("search.view_saved"), { tone: "success" });
  }
  async function openSavedView(view: SavedSearchView | RecentSearchEntry) {
    viewsDialog.value?.close();
    await deps.restoreSavedView(view.href);
  }
  function removeSavedView(id: string) {
    savedViews.value = savedViews.value.filter((item) => item.id !== id);
    persistSavedViews();
  }
  async function copyLink() {
    try {
      await navigator.clipboard.writeText(searchWorkspace.getSearchShareHref());
      toast(i18n.t("search.link_copied"), { tone: "success" });
    } catch (exc) {
      toast(exc instanceof Error ? exc.message : String(exc), { tone: "danger" });
    }
  }
  function recordRecentSearch() {
    if (!deps.snapshot.value) return;
    const q = deps.query.value.trim();
    if (!q && !deps.hasFilters.value) return;
    const href = searchWorkspace.getSearchShareHref();
    const entry: RecentSearchEntry = {
      id: crypto.randomUUID(),
      query: q || i18n.t("search.filtered_view"),
      scope: deps.snapshot.value.scope,
      method: deps.snapshot.value.method,
      href,
      created_at: new Date().toISOString(),
    };
    recentSearches.value = [
      entry,
      ...recentSearches.value.filter((item) => item.href !== href),
    ].slice(0, 12);
    persistRecent();
  }
  function onDialogCancel(event: Event, dialog: HTMLDialogElement | null) {
    event.preventDefault();
    dialog?.close();
  }

  return {
    saveViewName,
    savedViews,
    recentSearches,
    viewsDialog,
    saveDialog,
    loadSavedState,
    openSavedViews,
    closeSavedViews,
    openSaveView,
    closeSaveView,
    saveCurrentView,
    openSavedView,
    removeSavedView,
    copyLink,
    recordRecentSearch,
    onDialogCancel,
  };
}
