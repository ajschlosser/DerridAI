<!--
This file is part of DerridAI, a cELF-compliant research workspace
Copyright © 2026  Aaron John Schlosser, PhD

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU Affero General Public License as
published by the Free Software Foundation, either version 3 of the
License, or (at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU Affero General Public License for more details.

You should have received a copy of the GNU Affero General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>.
-->

<script setup lang="ts">
import { toast } from "../composables/notifications";
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { searchWorkspace } from "../domain/sharedSearchWorkspace";
import { setSearchQueryDraft, updateSearchQuery } from "../domain/sharedSearchQuery";
import { openDatabaseCreationFromResearch } from "../domain/databaseCreationRequest";
import { useI18nStore } from "../stores/i18n";
import { useAuthStore } from "../stores/auth";
import {
  accountScopedBrowserStorageKey,
  browserStorageAccountScope,
} from "../domain/browserStorageScope";
import { useNewerData } from "../composables/useNewerData";
import NewerDataBanner from "../components/ui/NewerDataBanner.vue";
import { useShellStore } from "../stores/shell";
import { corpusState } from "../state/workspaceState";
import AppIcon from "../components/AppIcon.vue";
import AccessibleEmptyState from "../components/AccessibleEmptyState.vue";
import UiLoadingState from "../components/ui/UiLoadingState.vue";
import SearchWorkspaceHeader from "../components/search/SearchWorkspaceHeader.vue";
import SearchFacetPanel from "../components/search/SearchFacetPanel.vue";
import SearchAdvancedFilters from "../components/search/SearchAdvancedFilters.vue";
import SearchSelectionBar from "../components/search/SearchSelectionBar.vue";
import SearchResultsPanel from "../components/search/SearchResultsPanel.vue";
import UiTableColumnsDialog from "../components/ui/UiTableColumnsDialog.vue";
import type {
  SearchFilter,
  SearchLayout,
  SearchMethod,
  SearchResult,
  SearchScope,
  SearchWorkspaceSnapshot,
} from "../types/search";
import UiTooltip from "../components/ui/UiTooltip.vue";
import { useSavedSearches } from "../composables/useSavedSearches";
import { useSearchFilterSchema } from "../composables/useSearchFilterSchema";
import { forwardVerticalWheelToDocument } from "../composables/forwardVerticalWheelToDocument";

const route = useRoute();
const i18n = useI18nStore();
const auth = useAuthStore();
const shell = useShellStore();
const accountIdentity = computed(() => browserStorageAccountScope(auth.user));
const accountStorageKey = (baseKey: string) => accountScopedBrowserStorageKey(baseKey, auth.user);
const snapshot = ref<SearchWorkspaceSnapshot | null>(null);
/**
 * Workspace read state. `refreshing` and `stale` keep the already-loaded workspace mounted, so a
 * slow or failed refresh never replaces content the reviewer is working in; `pending` and `error`
 * are only reachable before anything has loaded (or after access is withdrawn).
 */
type ReadPhase = "pending" | "refreshing" | "ready" | "error" | "stale";
const phase = ref<ReadPhase>("pending");
const busy = computed(() => phase.value === "pending" || phase.value === "refreshing");
const error = ref("");
/**
 * Request identity for every workspace read. A response from a superseded read must never
 * overwrite the newer one, so scope, store, locale and navigation changes cannot resurrect
 * results the reviewer has already moved on from.
 */
let readRequest = 0;
/**
 * The submitted corpus-database query the visible results belong to, or `null` when no search has
 * run. Typing in the input does not change it, so edited text cannot make older results look current.
 */
const shownQuery = ref<string | null>(null);
/** Local state of an explicit corpus-database search, independent of the workspace read. */
const searchPhase = ref<"idle" | "pending" | "refreshing">("idle");
let searchTicket = 0;
const query = ref("");
const facetDrawerOpen = ref(false);
const columnsDialog = ref<{ open: () => void; close: () => void } | null>(null);
const advancedOpen = ref(false);
const draftColumns = ref<string[]>([]);
let localSearchTimer = 0;
let recentTimer = 0;
let browserHistoryNavigation = false;
let redirectedForDatabase = false;
/**
 * Derived from the applied snapshot rather than assigned after it, so the workspace is never
 * rendered for one frame as though a corpus were available.
 */
const noDatabase = computed(
  () =>
    Boolean(snapshot.value) && !snapshot.value?.has_database && !snapshot.value?.has_loaded_records,
);

const scope = computed<SearchScope>(() => snapshot.value?.scope || "loaded");
const databaseMode = computed(() => scope.value === "database");
const resultKeys = computed(
  () =>
    snapshot.value?.results
      .filter((result) => result.kind === "workspace")
      .map((result) => result.key) || [],
);
const activeFacetChips = computed(
  () =>
    snapshot.value?.facets.flatMap((facet) =>
      facet.values
        .filter((item) => item.selected)
        .map((item) => ({
          field: facet.field,
          fieldLabel: facet.label,
          value: item.value,
          label: item.label,
        })),
    ) || [],
);
const hasFilters = computed(() =>
  Boolean(activeFacetChips.value.length || snapshot.value?.filters.length),
);
const searchPlaceholder = computed(() =>
  databaseMode.value ? i18n.t("search.database_placeholder") : i18n.t("search.loaded_placeholder"),
);
function searchMethodHelp(method: SearchMethod) {
  if (method === "mmr") return i18n.t("search.mmr_help");
  if (method === "filter") return i18n.t("search.filter_only_help");
  return i18n.t("search.similarity_help");
}
const {
  schemaSummaries,
  filterSchemaId,
  newFilterField,
  newFilterOp,
  newFilterValue,
  associatedSchemaId,
  schemaFilterFields,
  syncFilterSchema,
  changeFilterSchema,
  filterOps,
  onFilterFieldChange,
  suggestionsFor,
} = useSearchFilterSchema({ snapshot, databaseMode });

function accessWithdrawn(cause: unknown) {
  return (
    Boolean(cause) &&
    typeof cause === "object" &&
    "status" in (cause as object) &&
    [401, 403].includes(Number((cause as { status?: unknown }).status))
  );
}

function applySnapshot(next: SearchWorkspaceSnapshot) {
  snapshot.value = next;
  query.value = next.query;
  advancedOpen.value = next.advanced_open;
  // Loaded-record results are recomputed for the current query on every read, so they always
  // belong to it. Corpus-database results belong to the last submitted search; adopt the query
  // only when a search has actually run and no submitted query is being tracked yet.
  if (next.scope !== "database") shownQuery.value = next.query;
  else if (!next.search_has_run) shownQuery.value = null;
  else if (shownQuery.value === null) shownQuery.value = next.query.trim();
}

/**
 * Run one workspace read under a fresh request identity. A superseded response is dropped, and a
 * failure keeps any workspace already on screen instead of replacing the page.
 */
async function readSnapshot(operation: () => Promise<unknown>) {
  const request = ++readRequest;
  phase.value = snapshot.value ? "refreshing" : "pending";
  try {
    const next = (await operation()) as SearchWorkspaceSnapshot;
    if (request !== readRequest) return null;
    applySnapshot(next);
    phase.value = "ready";
    error.value = "";
    return next;
  } catch (exc) {
    if (request !== readRequest) return null;
    error.value = exc instanceof Error ? exc.message : String(exc);
    if (accessWithdrawn(exc)) {
      snapshot.value = null;
      shownQuery.value = null;
    }
    phase.value = snapshot.value ? "stale" : "error";
    return null;
  }
}

async function load(
  options: {
    refresh?: boolean;
    autoRun?: boolean;
    acknowledge?: boolean;
    rerun?: boolean;
  } = {},
) {
  // Only an explicit "load newer" acknowledges: that is the reader choosing to
  // accept current data. Mount, local re-projections (pagination, sorting,
  // filtering, layout, selection, history), retries and account switches
  // re-derive what is loaded and must preserve notices they did not fetch.
  const token = options.acknowledge ? newer.beginRead() : null;
  let rerunFailed = false;
  if (options.rerun) {
    // Database-scope results come from the reader's last search run; the
    // store-list refresh inside the snapshot does not repeat it. Re-run the
    // search inside this read's window — after the token — so the
    // acknowledgment covers what was actually fetched. A failed re-run
    // fetched nothing current: the notice stands and the error shows.
    const rerun = await readSnapshot(() =>
      Promise.resolve(searchWorkspace.runSearchWorkspace({ silent: true })),
    );
    rerunFailed = !rerun || Boolean(rerun.search_error);
  }
  const next = await readSnapshot(() =>
    Promise.resolve(
      searchWorkspace.getSearchWorkspaceSnapshot({
        refresh: options.refresh !== false,
        autoRun: options.autoRun !== false,
      }),
    ),
  );
  if (!next) return;
  const request = readRequest;
  const mustCreateDatabase =
    !next.has_database && (next.scope === "database" || !next.has_loaded_records);
  // Both early returns still render the state this fetch brought back (the
  // database-less empty state), so a successful fetching read covers the
  // notices that predate it.
  const acknowledge = () => {
    if (token !== null && !rerunFailed) newer.acknowledgeRead(token);
  };
  if (noDatabase.value) {
    acknowledge();
    return;
  }
  if (mustCreateDatabase && next.capabilities.can_manage_database && !redirectedForDatabase) {
    redirectedForDatabase = true;
    acknowledge();
    toast(i18n.t("search.redirect_database"), { tone: "info" });
    openDatabaseCreationFromResearch();
    return;
  }
  redirectedForDatabase = false;
  await syncFilterSchema(next);
  if (request !== readRequest) return;
  if (
    !newFilterField.value ||
    !schemaFilterFields.value.some((field) => field.key === newFilterField.value)
  )
    newFilterField.value = schemaFilterFields.value[0]?.key || next.filter_fields[0]?.key || "";
  // The read covered the notices that predated it; a notice that landed while it
  // was in flight may describe a change this snapshot does not contain.
  acknowledge();
}
function applyQuery(value: string) {
  query.value = value;
  // Keep typing on the Search-owned draft path. Persistence and shareable URL
  // compression are committed only after the loaded-record debounce or on an
  // explicit database search.
  setSearchQueryDraft(value);
  if (databaseMode.value) return;
  window.clearTimeout(localSearchTimer);
  localSearchTimer = window.setTimeout(() => {
    updateSearchQuery(value, { replace: true });
    void load({ refresh: false, autoRun: false });
    window.clearTimeout(recentTimer);
    recentTimer = window.setTimeout(() => recordRecentSearch(), 650);
  }, 150);
}
async function runSearch() {
  if (!snapshot.value) return;
  const submitted = query.value.trim();
  updateSearchQuery(query.value, { replace: true });
  // Re-running the same query may keep its rows visible; a different query must not leave the
  // previous results standing in as the current result.
  const ticket = ++searchTicket;
  searchPhase.value = shownQuery.value === submitted ? "refreshing" : "pending";
  const next = await readSnapshot(() => Promise.resolve(searchWorkspace.runSearchWorkspace()));
  if (ticket !== searchTicket) return;
  searchPhase.value = "idle";
  if (!next) return;
  shownQuery.value = submitted;
  recordRecentSearch();
}

async function clearQuery() {
  query.value = "";
  updateSearchQuery("", { replace: true });
  if (databaseMode.value) {
    await readSnapshot(() =>
      Promise.resolve(
        searchWorkspace.getSearchWorkspaceSnapshot({ refresh: false, autoRun: false }),
      ),
    );
    return;
  }
  await load({ refresh: false, autoRun: false });
}
/**
 * Builds one of the view's uniform workspace commands: apply the workspace
 * mutation, then re-read the snapshot so the view renders the new state.
 * The re-read turns off the optional store refresh and the automatic
 * database search: the mutation already describes the search state the
 * reviewer asked for, and re-running either step would do work the command
 * did not ask for.
 */
function workspaceCommand<A extends unknown[]>(apply: (...args: A) => void) {
  return async (...args: A) => {
    apply(...args);
    await load({ refresh: false, autoRun: false });
  };
}
const updateMmrOption = workspaceCommand((key: "fetch_k" | "lambda_mult", value: number) =>
  searchWorkspace.setSearchMmrOptions({ [key]: value }),
);
async function changeScope(next: SearchScope) {
  searchTicket += 1;
  searchPhase.value = "idle";
  const applied = await readSnapshot(() => Promise.resolve(searchWorkspace.setSearchScope(next)));
  if (!applied) return;
  const request = readRequest;
  await syncFilterSchema(applied);
  if (request !== readRequest) return;
  if (next === "database" && !applied.has_database && applied.capabilities.can_manage_database)
    openDatabaseCreationFromResearch();
}
const changeStore = workspaceCommand((value: string) => searchWorkspace.setSearchStore(value));
const changeMethod = workspaceCommand((value: SearchMethod) =>
  searchWorkspace.setSearchMethod(value),
);
const changeLayout = workspaceCommand((value: SearchLayout) =>
  searchWorkspace.setSearchLayout(value),
);
const changePageSize = workspaceCommand((value: number) =>
  searchWorkspace.setSearchPageSize(value),
);
async function changePage(page: number) {
  searchWorkspace.setSearchPage(page);
  await load({ refresh: false, autoRun: false });
  document
    .querySelector(".search-results-panel")
    ?.scrollIntoView({ behavior: "smooth", block: "start" });
}
const sortBy = workspaceCommand((key: string) => searchWorkspace.setSearchSort(key));
const toggleFacet = workspaceCommand((field: string, value: string) =>
  searchWorkspace.toggleSearchFacet(field, value),
);
// Removing a facet chip deselects that value — the same toggle operation.
const removeFacet = toggleFacet;
const clearFacets = workspaceCommand(() => searchWorkspace.clearSearchFacetFilters());
async function clearAll() {
  query.value = "";
  updateSearchQuery("", { replace: true });
  searchWorkspace.clearSearchAllFilters();
  await load({ refresh: false, autoRun: false });
}
// The off-canvas facet drawer covers the results behind its scrim, so focus
// that Tabbed past the drawer's last control would land on content that is
// completely covered. While the drawer is open at drawer widths, wrap focus
// inside it; the close button and the scrim remain the ways out.
function handleFacetDrawerKeydown(event: KeyboardEvent) {
  if (event.key !== "Tab" || !facetDrawerOpen.value) return;
  if (!window.matchMedia("(max-width: 1050px)").matches) return;
  const shell = event.currentTarget as HTMLElement | null;
  if (!shell) return;
  const nodes = Array.from(
    shell.querySelectorAll<HTMLElement>(
      'button:not([disabled]),[href],input:not([disabled]),select:not([disabled]),textarea:not([disabled]),summary,[tabindex]:not([tabindex="-1"])',
    ),
  ).filter((node) => node.offsetParent !== null);
  if (nodes.length < 2) return;
  const first = nodes[0];
  const last = nodes[nodes.length - 1];
  if (!first || !last) return;
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}
async function toggleAdvanced(open: boolean) {
  advancedOpen.value = open;
  searchWorkspace.setSearchAdvancedOpen(open);
}
async function addAdvancedFilter() {
  const op = newFilterOp.value;
  const requiresValue = !["empty", "notempty"].includes(op);
  if (requiresValue && !newFilterValue.value.trim()) return;
  searchWorkspace.addSearchAdvancedFilter({
    field: newFilterField.value,
    op,
    value: newFilterValue.value,
    kind:
      schemaFilterFields.value.find((item) => item.key === newFilterField.value)?.kind || "text",
  });
  newFilterValue.value = "";
  await load({ refresh: false, autoRun: false });
}
const removeAdvancedFilter = workspaceCommand((filter: SearchFilter) =>
  searchWorkspace.removeSearchAdvancedFilter(filter.id),
);

async function resultAction(result: SearchResult, action: string) {
  await searchWorkspace.searchResultAction(result.key, action);
  if (action === "evidence" || action === "select") await load({ refresh: false, autoRun: false });
}
const toggleResultSelected = workspaceCommand((result: SearchResult, selected: boolean) =>
  searchWorkspace.setSearchResultSelected(result.key, selected),
);
const togglePageSelected = workspaceCommand((selected: boolean) =>
  searchWorkspace.setSearchPageSelected(resultKeys.value, selected),
);
async function selectionAction(action: string) {
  searchWorkspace.runSearchSelectionAction(action);
  if (action === "clear") searchWorkspace.clearSearchSelection();
  await load({ refresh: false, autoRun: false });
}
const clearSelection = workspaceCommand(() => searchWorkspace.clearSearchSelection());

function openColumns() {
  if (!snapshot.value) return;
  draftColumns.value = snapshot.value.columns.map((column) => column.key);
  columnsDialog.value?.open();
}
// The columns dialog closes itself when its choice is applied.
const saveColumns = workspaceCommand(() => searchWorkspace.setSearchColumns(draftColumns.value));
// Reset restores the default columns (an empty choice) and closes the dialog.
async function resetColumns() {
  searchWorkspace.setSearchColumns([]);
  columnsDialog.value?.close();
  await load({ refresh: false, autoRun: false });
}

const {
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
} = useSavedSearches({
  accountStorageKey,
  snapshot,
  query,
  hasFilters,
  restoreSavedView,
});

async function restoreSavedView(href: string) {
  searchTicket += 1;
  searchPhase.value = "idle";
  // A restored view describes a different search; its results are not yet known.
  shownQuery.value = null;
  await readSnapshot(() => Promise.resolve(searchWorkspace.restoreSearchViewFromHref(href)));
}

function onBrowserHistoryNavigation() {
  browserHistoryNavigation = true;
}

watch(
  () => route.fullPath,
  (next, prior) => {
    if (next === prior || !browserHistoryNavigation) return;
    browserHistoryNavigation = false;
    // Search commands already update their owned state before syncing the URL.
    // Re-reading on those router replace/push operations can race the command
    // itself and discard a still-pending database result. Same-view browser
    // history is different: runtimeLocationSync has just restored URL state,
    // so refresh the page model after that settled pop navigation.
    void load({ refresh: false, autoRun: true });
  },
);
watch(
  () => i18n.locale,
  () => {
    void load({ refresh: false, autoRun: false });
  },
);
watch(
  () => [corpusState.structureVersion, corpusState.contentVersion] as const,
  ([structureVersion, contentVersion], [priorStructureVersion, priorContentVersion]) => {
    if (structureVersion === priorStructureVersion && contentVersion === priorContentVersion) {
      return;
    }
    // Corpus imports/removals and Record edits can happen while Search remains
    // mounted without changing its route. Refresh the Search-owned projection
    // from the scoped corpus generations rather than coupling it back to every
    // route.fullPath update.
    void load({ refresh: false, autoRun: false });
  },
);
watch(accountIdentity, (identity, previousIdentity) => {
  if (identity === previousIdentity) return;
  // A route can remain mounted while authentication replaces one account with
  // another. Invalidate all in-flight Search reads and delayed recent-query
  // writes before loading the new account's local history. The workspace
  // invalidation also drops an in-flight database search whose response would
  // otherwise land in the new account's state.
  window.clearTimeout(localSearchTimer);
  window.clearTimeout(recentTimer);
  readRequest += 1;
  searchTicket += 1;
  searchWorkspace.invalidateSearchRequest();
  snapshot.value = null;
  shownQuery.value = null;
  query.value = "";
  phase.value = "pending";
  searchPhase.value = "idle";
  loadSavedState();
  void load({ refresh: true, autoRun: true });
});

watch(
  () => shell.snapshot.activeStore,
  () => {
    if (snapshot.value?.scope === "database") void load({ refresh: false, autoRun: false });
  },
);
const newer = useNewerData();
async function loadNewer() {
  // The notice clears when a read that actually fetched current data lands, not
  // before: a failed refresh must leave the notice (and its retry path)
  // standing. In database scope the displayed results come from the reader's
  // last search run, which the snapshot's store-list refresh does not repeat,
  // so the read re-runs that search inside its own window. Results that cannot
  // be re-run (an emptied query) are not acknowledged at all. Loaded scope has
  // no server read of the rows; the explicit request acknowledges the local
  // re-derivation (a documented limitation of the workspace-mode surfaces).
  const results = snapshot.value?.scope === "database" && Boolean(snapshot.value?.search_has_run);
  const rerunnable =
    results &&
    (String(snapshot.value?.query || "").trim() !== "" || snapshot.value?.method === "filter");
  await load({ refresh: true, acknowledge: !results || rerunnable, rerun: rerunnable });
}
onMounted(() => {
  window.addEventListener("popstate", onBrowserHistoryNavigation);
  loadSavedState();
  void load({ refresh: true, autoRun: true });
});
onBeforeUnmount(() => {
  window.removeEventListener("popstate", onBrowserHistoryNavigation);
  window.clearTimeout(localSearchTimer);
  window.clearTimeout(recentTimer);
  // Drop responses that are still in flight; the view they would have updated is gone.
  readRequest += 1;
  searchTicket += 1;
});
</script>

<template>
  <main
    class="vue-native-page search-native-page"
    :aria-busy="busy"
    aria-labelledby="search-page-title"
    @wheel="forwardVerticalWheelToDocument"
  >
    <NewerDataBanner :visible="newer.hasNewer.value" @load="loadNewer" />
    <template v-if="!snapshot">
      <SearchWorkspaceHeader
        :scope="null"
        :pending="phase === 'pending'"
        :unavailable="phase === 'error'"
        :can-use-loaded="false"
      />

      <div
        v-if="phase === 'error'"
        class="info error search-workspace-status search-page-error"
        role="alert"
      >
        <p>{{ error }}</p>
        <button type="button" class="btn" @click="load()">{{ i18n.t("ui.retry") }}</button>
      </div>

      <section
        class="search-command-surface search-command-placeholder"
        :aria-label="i18n.t('search.search_controls')"
      >
        <form class="search-command-row" @submit.prevent>
          <label class="search-command-input">
            <span class="sr-only">{{ i18n.t("search.query") }}</span>
            <AppIcon name="search" />
            <input
              type="search"
              disabled
              :placeholder="i18n.t('search.loading')"
              autocomplete="off"
            />
          </label>
          <button type="button" class="btn primary search-run-button" disabled>
            <AppIcon name="search" />{{ i18n.t("ui.search") }}
          </button>
        </form>
      </section>

      <section
        class="search-explorer-grid search-explorer-placeholder"
        :aria-label="i18n.t('search.results')"
        :aria-busy="phase === 'pending'"
        data-search-loading
      >
        <div class="search-placeholder-region">
          <UiLoadingState
            v-if="phase === 'pending'"
            :label="i18n.t('search.loading')"
            variant="skeleton"
            :skeleton-count="3"
          />
        </div>
        <section class="search-results-panel search-placeholder-region">
          <UiLoadingState
            v-if="phase === 'pending'"
            :label="i18n.t('search.loading')"
            variant="skeleton"
            :skeleton-count="4"
          />
        </section>
      </section>
    </template>
    <template v-else>
      <SearchWorkspaceHeader
        :scope="snapshot.scope"
        :researcher="snapshot.is_researcher"
        :total-loaded="snapshot.total_loaded_records"
        :database-count="snapshot.stores?.length || 0"
        :selected-evidence="snapshot.selected_evidence_count"
        :can-use-loaded="snapshot.has_loaded_records"
        @update:scope="changeScope"
        @save="openSaveView"
        @share="copyLink"
        @views="openSavedViews"
      />

      <div v-if="phase === 'stale'" class="info error search-workspace-status" role="alert">
        <p>{{ i18n.t("loading.stale") }} {{ error }}</p>
        <button type="button" class="btn" @click="load()">{{ i18n.t("ui.retry") }}</button>
      </div>
      <UiLoadingState
        v-else-if="phase === 'refreshing'"
        variant="inline"
        :label="i18n.t('loading.updating')"
      />

      <AccessibleEmptyState
        v-if="noDatabase"
        icon="database"
        :title="i18n.t('search.nothing_to_search_title')"
        :description="
          snapshot.capabilities.can_manage_database
            ? i18n.t('search.nothing_to_search_help')
            : i18n.t('search.empty_state_denied')
        "
        :action-label="
          snapshot.capabilities.can_manage_database ? i18n.t('search.empty_state_action') : ''
        "
        @action="openDatabaseCreationFromResearch()"
      />

      <template v-else>
        <section class="search-command-surface" :aria-label="i18n.t('search.search_controls')">
          <div v-if="databaseMode" class="search-database-context">
            <label
              ><span>{{ i18n.t("search.corpus_database") }}</span
              ><select
                class="control"
                :value="snapshot.active_store"
                @change="changeStore(($event.target as HTMLSelectElement).value)"
              >
                <option v-for="store in snapshot.stores" :key="store.name" :value="store.name">
                  {{ store.name }} · {{ store.count.toLocaleString(i18n.locale) }}
                  {{ i18n.t("dynamic.records") }}
                </option>
              </select></label
            >
            <span class="search-database-note">{{ i18n.t("search.database_context_help") }}</span>
          </div>
          <form
            class="search-command-row"
            @submit.prevent="databaseMode ? runSearch() : recordRecentSearch()"
          >
            <label class="search-command-input">
              <span class="sr-only">{{ i18n.t("search.query") }}</span>
              <AppIcon name="search" />
              <input
                :value="query"
                type="search"
                :disabled="databaseMode && snapshot.method === 'filter'"
                :placeholder="searchPlaceholder"
                autocomplete="off"
                @input="applyQuery(($event.target as HTMLInputElement).value)"
              />
              <button
                v-if="query"
                type="button"
                class="search-query-clear"
                :aria-label="i18n.t('search.clear_query')"
                v-text="'×'"
                @click="clearQuery"
              ></button>
            </label>
            <button
              v-if="databaseMode"
              type="submit"
              class="btn primary search-run-button"
              :disabled="
                searchPhase !== 'idle' ||
                !snapshot.has_database ||
                (snapshot.method !== 'filter' && !query.trim())
              "
            >
              <AppIcon name="search" />{{
                searchPhase === "idle" ? i18n.t("ui.search") : i18n.t("search.searching")
              }}
            </button>
          </form>
          <div
            v-if="activeFacetChips.length || snapshot.filters.length"
            class="search-active-filters"
            :aria-label="i18n.t('search.active_filters')"
          >
            <button
              v-for="chip in activeFacetChips"
              :key="`facet:${chip.field}:${chip.value}`"
              type="button"
              class="search-filter-chip"
              @click="removeFacet(chip.field, chip.value)"
            >
              <span>{{ chip.fieldLabel }}: {{ chip.label }}</span
              ><span aria-hidden="true">×</span
              ><span class="sr-only">{{ i18n.t("ui.remove") }}</span>
            </button>
            <button
              v-for="filter in snapshot.filters"
              :key="filter.id"
              type="button"
              class="search-filter-chip advanced"
              @click="removeAdvancedFilter(filter)"
            >
              <span>{{ filter.field_label }} {{ filter.op_label }} {{ filter.value }}</span
              ><span aria-hidden="true">×</span
              ><span class="sr-only">{{ i18n.t("ui.remove") }}</span>
            </button>
            <button type="button" class="search-clear-filters" @click="clearAll">
              {{ i18n.t("search.clear_all") }}
            </button>
          </div>
          <details
            class="search-options"
            :open="advancedOpen"
            @toggle="toggleAdvanced(($event.currentTarget as HTMLDetailsElement).open)"
          >
            <summary>
              <AppIcon name="gear" />{{ i18n.t("search.search_options")
              }}<span v-if="snapshot.filters.length" class="badge">{{
                snapshot.filters.length
              }}</span>
            </summary>
            <div class="search-options-body">
              <div v-if="databaseMode" class="search-method-grid">
                <fieldset class="search-method-picker">
                  <legend>{{ i18n.t("search.ranking_method") }}</legend>
                  <label
                    v-for="item in [
                      ['similarity', 'search.method_similarity', 'Similarity'],
                      ['mmr', 'search.method_mmr', 'MMR'],
                      ['filter', 'search.method_filter', 'Filters only'],
                    ] as const"
                    :key="item[0]"
                    :class="{ selected: snapshot.method === item[0] }"
                    ><input
                      type="radio"
                      name="searchMethod"
                      :value="item[0]"
                      :checked="snapshot.method === item[0]"
                      @change="changeMethod(item[0])"
                    /><span
                      ><b
                        >{{ i18n.t(item[1], item[2]) }}
                        <UiTooltip :text="searchMethodHelp(item[0])" /></b
                      ><small>{{
                        item[0] === "similarity"
                          ? i18n.t("search.method_similarity_short")
                          : item[0] === "mmr"
                            ? i18n.t("search.method_mmr_short")
                            : i18n.t("search.method_filter_short")
                      }}</small></span
                    ></label
                  >
                </fieldset>
                <div v-if="snapshot.method === 'mmr'" class="search-mmr-controls">
                  <label
                    ><span
                      >{{ i18n.t("research.fetch_k_label") }}
                      <UiTooltip :text="i18n.t('help.glossary.fetch_k.definition')" /></span
                    ><input
                      class="control"
                      type="number"
                      min="1"
                      max="1000"
                      :value="snapshot.fetch_k"
                      @change="
                        updateMmrOption(
                          'fetch_k',
                          Number(($event.target as HTMLInputElement).value),
                        )
                      " /></label
                  ><label
                    ><span
                      >{{ i18n.t("search.mmr_lambda") }}
                      <UiTooltip :text="i18n.t('help.glossary.mmr_lambda.definition')" /></span
                    ><input
                      class="control"
                      type="number"
                      min="0"
                      max="1"
                      step="0.05"
                      :value="snapshot.lambda_mult"
                      @change="
                        updateMmrOption(
                          'lambda_mult',
                          Number(($event.target as HTMLInputElement).value),
                        )
                      "
                  /></label>
                </div>
              </div>
              <SearchAdvancedFilters
                :filters="snapshot.filters"
                :fields="schemaFilterFields"
                :schemas="schemaSummaries"
                :schema-id="filterSchemaId"
                :associated-schema-id="associatedSchemaId"
                :field="newFilterField"
                :op="newFilterOp"
                :value="newFilterValue"
                :ops="filterOps(newFilterField)"
                :suggestions="suggestionsFor(newFilterField)"
                @update:field="newFilterField = $event"
                @update:op="newFilterOp = $event"
                @update:value="newFilterValue = $event"
                @schema="changeFilterSchema"
                @field-change="onFilterFieldChange"
                @add="addAdvancedFilter"
                @remove="removeAdvancedFilter"
              />
            </div>
          </details>
        </section>

        <SearchSelectionBar
          v-if="snapshot.selection_count"
          :count="snapshot.selection_count"
          :can-review="snapshot.capabilities.can_review"
          :can-bulk-edit="snapshot.capabilities.can_bulk_edit"
          @review="selectionAction('review')"
          @improve="selectionAction('improve')"
          @bulk="selectionAction('bulk')"
          @clear="clearSelection"
        />

        <section class="search-explorer-grid">
          <button
            type="button"
            class="btn search-mobile-filter-button"
            @click="facetDrawerOpen = true"
          >
            <AppIcon name="filter" />{{ i18n.t("search.filters")
            }}<span v-if="activeFacetChips.length" class="badge">{{
              activeFacetChips.length
            }}</span>
          </button>
          <div
            v-if="facetDrawerOpen"
            class="search-facet-scrim"
            @click="facetDrawerOpen = false"
          ></div>
          <div
            class="search-facet-shell"
            :class="{ open: facetDrawerOpen }"
            @keydown="handleFacetDrawerKeydown"
          >
            <button
              type="button"
              class="search-facet-close"
              :aria-label="i18n.t('ui.close')"
              v-text="'×'"
              @click="facetDrawerOpen = false"
            ></button
            ><SearchFacetPanel
              :facets="snapshot.facets"
              @toggle="toggleFacet"
              @clear="clearFacets"
            />
          </div>

          <SearchResultsPanel
            :snapshot="snapshot"
            :query="query"
            :shown-query="shownQuery"
            :search-phase="searchPhase"
            @sort="sortBy"
            @layout="changeLayout"
            @columns="openColumns"
            @page-size="changePageSize"
            @retry="runSearch"
            @toggle-selected="toggleResultSelected"
            @toggle-page-selected="togglePageSelected"
            @result-action="resultAction"
            @change-page="changePage"
          />
        </section>

        <UiTableColumnsDialog
          ref="columnsDialog"
          v-model="draftColumns"
          :available="snapshot.available_columns"
          :title="i18n.t('search.configure_columns')"
          :description="i18n.t('search.column_help')"
          @apply="saveColumns"
          @reset="resetColumns"
        />

        <dialog
          ref="saveDialog"
          class="search-config-dialog search-save-dialog"
          aria-labelledby="search-save-dialog-title"
          @cancel="onDialogCancel($event, saveDialog)"
        >
          <form @submit.prevent="saveCurrentView">
            <div class="dh">
              <div>
                <span class="section-label">{{ i18n.t("search.saved_views") }}</span>
                <h2 id="search-save-dialog-title">{{ i18n.t("search.save_view") }}</h2>
              </div>
              <button
                type="button"
                class="btn icon-only"
                :aria-label="i18n.t('ui.close')"
                v-text="'×'"
                @click="closeSaveView"
              ></button>
            </div>
            <div class="db">
              <label class="field"
                ><span>{{ i18n.t("search.view_name") }}</span
                ><input
                  v-model="saveViewName"
                  class="control"
                  required
                  maxlength="80"
                  :placeholder="i18n.t('search.view_name_placeholder')"
              /></label>
              <p class="note">{{ i18n.t("search.save_view_help") }}</p>
            </div>
            <div class="da">
              <button type="button" class="btn" @click="closeSaveView">
                {{ i18n.t("ui.cancel") }}</button
              ><button type="submit" class="btn primary" :disabled="!saveViewName.trim()">
                {{ i18n.t("search.save_view") }}
              </button>
            </div>
          </form>
        </dialog>

        <dialog
          ref="viewsDialog"
          class="search-config-dialog search-views-dialog"
          aria-labelledby="search-views-dialog-title"
          @cancel="onDialogCancel($event, viewsDialog)"
        >
          <div class="dh">
            <div>
              <span class="section-label">{{ i18n.t("search.exploration_history") }}</span>
              <h2 id="search-views-dialog-title">{{ i18n.t("search.saved_and_recent") }}</h2>
            </div>
            <button
              type="button"
              class="btn icon-only"
              :aria-label="i18n.t('ui.close')"
              v-text="'×'"
              @click="closeSavedViews"
            ></button>
          </div>
          <div class="db search-views-body">
            <section>
              <div class="search-options-heading">
                <div>
                  <h3>{{ i18n.t("search.saved_views") }}</h3>
                  <p>{{ i18n.t("search.saved_views_help") }}</p>
                </div>
                <button
                  type="button"
                  class="btn"
                  @click="
                    closeSavedViews();
                    openSaveView();
                  "
                >
                  {{ i18n.t("search.save_current") }}
                </button>
              </div>
              <div v-if="savedViews.length" class="search-view-list">
                <article v-for="view in savedViews" :key="view.id">
                  <button type="button" class="search-view-open" @click="openSavedView(view)">
                    <b>{{ view.name }}</b
                    ><small>{{
                      new Date(view.updated_at).toLocaleString(i18n.locale, {
                        timeZone: i18n.timeZone,
                      })
                    }}</small></button
                  ><button
                    type="button"
                    class="btn tiny danger"
                    :aria-label="i18n.tf('search.delete_saved_view', { name: view.name })"
                    @click="removeSavedView(view.id)"
                  >
                    ×
                  </button>
                </article>
              </div>
              <p v-else class="note">{{ i18n.t("search.no_saved_views") }}</p>
            </section>
            <section>
              <div class="search-options-heading">
                <div>
                  <h3>{{ i18n.t("search.recent_searches") }}</h3>
                  <p>{{ i18n.t("search.recent_searches_help") }}</p>
                </div>
              </div>
              <div v-if="recentSearches.length" class="search-view-list recent">
                <article v-for="item in recentSearches" :key="item.id">
                  <button type="button" class="search-view-open" @click="openSavedView(item)">
                    <b>{{ item.query }}</b
                    ><small
                      >{{
                        item.scope === "database"
                          ? i18n.t("search.corpus_database")
                          : i18n.t("search.loaded_records")
                      }}
                      ·
                      {{
                        new Date(item.created_at).toLocaleString(i18n.locale, {
                          timeZone: i18n.timeZone,
                        })
                      }}</small
                    >
                  </button>
                </article>
              </div>
              <p v-else class="note">{{ i18n.t("search.no_recent_searches") }}</p>
            </section>
          </div>
          <div class="da">
            <button type="button" class="btn" @click="closeSavedViews">
              {{ i18n.t("ui.close") }}
            </button>
          </div>
        </dialog>
      </template>
    </template>
  </main>
</template>

<style scoped>
.search-page-error {
  margin: 0;
}
.search-command-placeholder input:disabled,
.search-command-placeholder button:disabled {
  cursor: not-allowed;
}
.search-placeholder-region {
  min-height: 220px;
  border: 1px solid var(--line);
  border-radius: var(--radius-card);
  background: var(--card);
  padding: var(--space-4);
}
.search-results-panel.search-placeholder-region {
  min-height: 320px;
}
.search-workspace-status {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
}
.search-workspace-status p {
  margin: 0;
}
.search-database-note {
  padding-bottom: 8px;
  color: var(--muted);
  font-size: 0.8125rem;
}
.search-run-button {
  min-width: 118px;
  min-height: 54px;
  justify-content: center;
  border-radius: 12px;
  font-size: 0.8125rem;
  font-weight: 800;
}
.search-method-grid {
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(220px, 1fr);
  gap: 12px 18px;
  padding-top: 16px;
}
@media (max-width: 1050px) {
  .search-database-note {
    padding-bottom: 0;
  }
}
@media (max-width: 720px) {
  .search-run-button {
    width: 100%;
  }
}
@media (max-width: 720px) {
  .search-method-grid {
    grid-template-columns: 1fr;
  }
}
</style>
