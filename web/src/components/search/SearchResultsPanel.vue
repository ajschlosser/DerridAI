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
/**
 * The Search results panel: the results toolbar (count, sort, layout,
 * columns, page size), the loading/error/empty states, the card and
 * resizable-table result layouts, and the pagination row.
 *
 * The panel owns its purely local presentation state — expanded result
 * text and database column widths (persisted globally, like the rest of
 * the browser storage in Search it is a convenience) — and derives the
 * database-mode flag from the snapshot it is given. Everything that
 * changes workspace state is emitted as an intent for the owning view:
 * sorting, layout, paging, selection, and the per-result actions.
 */
import { computed, reactive } from "vue";
import { useI18nStore } from "../../stores/i18n";
import AppIcon from "../AppIcon.vue";
import AccessibleEmptyState from "../AccessibleEmptyState.vue";
import UiLoadingState from "../ui/UiLoadingState.vue";
import CitationMenu from "../CitationMenu.vue";
import SearchResultLayoutSwitcher from "../SearchResultLayoutSwitcher.vue";
import HighlightedText from "./HighlightedText.vue";
import UiMenu from "../ui/UiMenu.vue";
import UiTooltip from "../ui/UiTooltip.vue";
import type { SearchLayout, SearchResult, SearchWorkspaceSnapshot } from "../../types/search";

const props = defineProps<{
  /** The applied workspace snapshot. The panel renders only once one exists. */
  snapshot: SearchWorkspaceSnapshot;
  /** The live query draft, used to highlight matching text within results. */
  query: string;
  /**
   * The submitted corpus-database query the visible results belong to, or
   * `null` when no search has run. Compared against the draft to flag
   * results that answer an earlier query.
   */
  shownQuery: string | null;
  /** Local state of an explicit corpus-database search, independent of the workspace read. */
  searchPhase: "idle" | "pending" | "refreshing";
}>();
const emit = defineEmits<{
  sort: [key: string];
  layout: [value: SearchLayout];
  columns: [];
  pageSize: [value: number];
  retry: [];
  toggleSelected: [result: SearchResult, selected: boolean];
  togglePageSelected: [selected: boolean];
  resultAction: [result: SearchResult, action: string];
  changePage: [page: number];
}>();
const i18n = useI18nStore();

function loadColumnWidths() {
  try {
    return JSON.parse(localStorage.getItem("derridai.search.columnWidths.v1") || "{}") || {};
  } catch {
    return {};
  }
}
const columnWidths = reactive<Record<string, number>>(loadColumnWidths());
const expandedText = reactive(new Set<string>());

/**
 * Derived from the applied snapshot's scope rather than passed in, so the
 * panel can never render with a stale scope.
 */
const databaseMode = computed(() => props.snapshot.scope === "database");
const resultKeys = computed(() =>
  props.snapshot.results
    .filter((result) => result.kind === "workspace")
    .map((result) => result.key),
);
const pageAllSelected = computed(
  () =>
    Boolean(resultKeys.value.length) &&
    props.snapshot.results
      .filter((result) => result.kind === "workspace")
      .every((result) => result.selected),
);
/** Set only when the corpus-database search itself failed; its zero results are not a count. */
const searchErrorMessage = computed(() =>
  databaseMode.value ? props.snapshot.search_error || "" : "",
);
const resultsArePrevious = computed(
  () => databaseMode.value && props.shownQuery !== null && props.shownQuery !== props.query.trim(),
);
const resultSummary = computed(() => {
  if (searchErrorMessage.value) return i18n.t("search.result_count_unavailable");
  const total = props.snapshot.total || 0;
  return total === 1
    ? i18n.tf("search.result_count_one", { count: total.toLocaleString(i18n.locale) })
    : i18n.tf("search.result_count_many", { count: total.toLocaleString(i18n.locale) });
});
const sortOptions = computed(() => {
  const base = [
    { key: "work", label: i18n.t("field.work") },
    { key: "page_start", label: i18n.t("field.page_start") },
    { key: "record_id", label: i18n.t("field.record_id") },
  ];
  if (databaseMode.value) base.unshift({ key: "similarity", label: i18n.t("search.relevance") });
  return base;
});
const sortMenuItems = computed(() =>
  sortOptions.value.map((item) => ({
    id: item.key,
    label: item.label,
    checked: props.snapshot.sort.key === item.key,
  })),
);
const activeSortLabel = computed(
  () =>
    sortOptions.value.find((item) => item.key === props.snapshot.sort.key)?.label ||
    i18n.t("search.sort"),
);
function sortState(key: string) {
  if (props.snapshot.sort.key !== key) return "none";
  return props.snapshot.sort.dir > 0 ? "ascending" : "descending";
}

function persistColumnWidths() {
  try {
    localStorage.setItem("derridai.search.columnWidths.v1", JSON.stringify(columnWidths));
  } catch {
    // Browser storage is a convenience only; quota/privacy failures must not block Search.
  }
}

function displayValue(value: unknown) {
  if (value == null || value === "") return "—";
  if (Array.isArray(value)) return value.join(", ");
  if (typeof value === "object") return JSON.stringify(value);
  if (typeof value === "boolean") return value ? i18n.t("runtime.yes") : i18n.t("runtime.no");
  return String(value);
}
function columnValue(result: SearchResult, key: string) {
  if (key === "__file") return result.file_name || "—";
  if (key === "page_start") return result.page_span || "—";
  if (key === "text") return result.text;
  if (key === "__db_status") return result.db_status?.label || i18n.t("search.db_in_database");
  return result.record[key];
}
function columnStyle(key: string) {
  if (!databaseMode.value) return undefined;
  const width = columnWidths[key];
  return width
    ? {
        width: `${width}px`,
        minWidth: `${width}px`,
        maxWidth: key === "text" ? `${Math.max(width, 260)}px` : undefined,
      }
    : undefined;
}
function clampColumnWidth(key: string, width: number) {
  return Math.max(key === "text" ? 260 : 96, Math.min(900, width));
}
function startResize(event: PointerEvent, key: string) {
  event.preventDefault();
  event.stopPropagation();
  const th = (event.currentTarget as HTMLElement).closest("th") as HTMLElement | null;
  if (!th) return;
  const startX = event.clientX,
    startWidth = th.getBoundingClientRect().width;
  const move = (moveEvent: PointerEvent) => {
    columnWidths[key] = clampColumnWidth(key, startWidth + (moveEvent.clientX - startX));
  };
  const stop = () => {
    window.removeEventListener("pointermove", move);
    persistColumnWidths();
  };
  window.addEventListener("pointermove", move);
  window.addEventListener("pointerup", stop, { once: true });
}
function resizeColumnFromKeyboard(event: KeyboardEvent, key: string) {
  if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
  const th = (event.currentTarget as HTMLElement).closest("th") as HTMLElement | null;
  if (!th) return;
  event.preventDefault();
  event.stopPropagation();
  const currentWidth = columnWidths[key] ?? th.getBoundingClientRect().width;
  const step = event.shiftKey ? 40 : 12;
  columnWidths[key] = clampColumnWidth(
    key,
    currentWidth + (event.key === "ArrowRight" ? step : -step),
  );
  persistColumnWidths();
}
function toggleText(key: string) {
  expandedText.has(key) ? expandedText.delete(key) : expandedText.add(key);
}
function similarityPercent(result: SearchResult) {
  return result.similarity == null ? null : Math.round(result.similarity * 100);
}
</script>

<template>
  <section
    class="search-results-panel"
    aria-labelledby="search-results-title"
    :aria-busy="searchPhase !== 'idle'"
  >
    <div class="search-results-toolbar">
      <div class="search-results-count">
        <span class="section-label">{{ i18n.t("search.results") }}</span>
        <h2 id="search-results-title">{{ resultSummary }}</h2>
        <p v-if="databaseMode && snapshot.search_has_run">
          {{ i18n.t("search.database_result_note") }}
        </p>
      </div>
      <div class="search-results-controls">
        <UiMenu
          class="search-sort-menu"
          :label="`${i18n.t('search.sort')}: ${activeSortLabel}`"
          :items="sortMenuItems"
          align="end"
          :menu-label="i18n.t('search.sort')"
          @select="emit('sort', $event)"
        />
        <SearchResultLayoutSwitcher
          :model-value="snapshot.layout"
          @update:model-value="emit('layout', $event)"
        />
        <button type="button" class="btn" @click="emit('columns')">
          <AppIcon name="list" />{{ i18n.t("records.columns") }}
        </button>
        <label class="search-page-size"
          ><span class="sr-only">{{ i18n.t("search.results_per_page") }}</span
          ><select
            class="control"
            :value="snapshot.page_size"
            @change="emit('pageSize', Number(($event.target as HTMLSelectElement).value))"
          >
            <option v-for="size in [25, 50, 100, 250]" :key="size" :value="size">
              {{ size }} / {{ i18n.t("search.page") }}
            </option>
          </select></label
        >
      </div>
    </div>

    <div v-if="searchPhase === 'pending'" class="search-results-loading">
      <UiLoadingState :label="i18n.t('search.searching')" />
    </div>
    <template v-else>
      <UiLoadingState
        v-if="searchPhase === 'refreshing'"
        variant="inline"
        :label="i18n.t('search.searching')"
      />
      <div v-if="searchErrorMessage" class="info error search-results-status" role="alert">
        <p>{{ i18n.tf("search.search_failed", { message: searchErrorMessage }) }}</p>
        <button type="button" class="btn" @click="emit('retry')">
          {{ i18n.t("ui.retry") }}
        </button>
      </div>
      <p v-else-if="resultsArePrevious" class="note search-results-identity">
        {{ i18n.tf("search.results_previous_query", { query: shownQuery || "" }) }}
      </p>
      <template v-if="!searchErrorMessage">
        <AccessibleEmptyState
          v-if="databaseMode && !snapshot.has_database"
          icon="database"
          icon-tone="neutral"
          :title="i18n.t('search.no_database_title')"
          :description="i18n.t('search.no_database_help')"
        /><AccessibleEmptyState
          v-else-if="!snapshot.results.length && databaseMode && !snapshot.search_has_run"
          icon="search"
          icon-tone="neutral"
          :title="i18n.t('search.ready_title')"
          :description="i18n.t('search.ready_help')"
        />
        <AccessibleEmptyState
          v-else-if="!snapshot.results.length"
          icon="search"
          icon-tone="neutral"
          :title="i18n.t('search.no_results')"
          :description="i18n.t('search.no_results_help')"
        />

        <div v-else-if="snapshot.layout === 'cards'" class="search-result-cards">
          <article
            v-for="result in snapshot.results"
            :key="result.key"
            class="search-result-card"
            :class="{ selected: result.selected }"
          >
            <header>
              <div>
                <span class="section-label">{{ result.record_id }}</span>
                <h3>{{ result.work || i18n.t("works.untitled") }}</h3>
              </div>
              <UiTooltip
                v-if="databaseMode && similarityPercent(result) != null"
                :text="i18n.t('search.similarity_explanation')"
                trigger-mode="content"
                placement="bottom"
              >
                <span class="search-relevance-badge"
                  >{{ i18n.t("search.relevance") }} {{ similarityPercent(result) }}</span
                >
              </UiTooltip>
            </header>
            <div class="search-result-meta">
              <span v-if="result.page_span">{{ i18n.t("record.page") }} {{ result.page_span }}</span
              ><span v-if="result.record.document_author">{{
                displayValue(result.record.document_author)
              }}</span
              ><span v-if="result.db_status" :class="['db-status', result.db_status.kind]"
                ><i></i>{{ result.db_status.label }}</span
              >
            </div>
            <p class="search-card-text" :class="{ expanded: expandedText.has(result.key) }">
              <HighlightedText :text="result.text" :query="query" />
            </p>
            <button
              v-if="result.text.length > 520"
              type="button"
              class="search-expand-text"
              @click="toggleText(result.key)"
            >
              {{
                expandedText.has(result.key)
                  ? i18n.t("search.show_less")
                  : i18n.t("search.show_more")
              }}
            </button>
            <div v-if="result.match_reasons.length" class="search-why-result">
              <span>{{ i18n.t("search.why_result") }}</span
              ><span
                v-for="reason in result.match_reasons"
                :key="reason"
                class="metadata-result-pill"
                >{{ reason }}</span
              >
            </div>
            <footer>
              <label
                v-if="result.kind === 'workspace' && snapshot.capabilities.can_select"
                class="search-card-select"
                ><input
                  type="checkbox"
                  :checked="result.selected"
                  @change="
                    emit('toggleSelected', result, ($event.target as HTMLInputElement).checked)
                  "
                /><span>{{ i18n.t("search.select_record") }}</span></label
              >
              <div class="search-record-actions">
                <button type="button" class="btn" @click="emit('resultAction', result, 'open')">
                  {{
                    result.kind === "database" && !snapshot.is_researcher
                      ? i18n.t("ui.edit")
                      : i18n.t("record.open")
                  }}</button
                ><button
                  v-if="result.evidence_available"
                  type="button"
                  class="btn"
                  :class="{ soft: result.evidence_selected }"
                  @click="emit('resultAction', result, 'evidence')"
                >
                  <AppIcon :name="result.evidence_selected ? 'check' : 'plus'" />{{
                    result.evidence_selected ? i18n.t("ui.selected") : i18n.t("ui.add_evidence")
                  }}</button
                ><CitationMenu
                  @inline="emit('resultAction', result, 'citation-inline')"
                  @full="emit('resultAction', result, 'citation-full')"
                />
              </div>
            </footer>
          </article>
        </div>

        <div
          v-else
          class="search-table-scroll ui-table-scroll"
          tabindex="0"
          role="region"
          :aria-label="i18n.t('search.results_table_scroll')"
        >
          <table
            class="search-results-table ui-table"
            :class="[
              snapshot.layout === 'roomy' ? 'roomy' : 'compact',
              {
                'can-select': snapshot.capabilities.can_select,
                'database-search-table': databaseMode,
              },
            ]"
          >
            <caption class="sr-only">
              {{
                resultSummary
              }}
            </caption>
            <thead>
              <tr>
                <th
                  v-if="snapshot.capabilities.can_select"
                  class="search-select-column ui-table-sticky-start"
                  scope="col"
                >
                  <input
                    type="checkbox"
                    :checked="pageAllSelected"
                    :aria-label="i18n.t('search.select_page')"
                    @change="
                      emit('togglePageSelected', ($event.target as HTMLInputElement).checked)
                    "
                  />
                </th>
                <th
                  v-for="column in snapshot.columns"
                  :key="column.key"
                  scope="col"
                  :aria-sort="column.key !== '__db_status' ? sortState(column.key) : undefined"
                  :class="[
                    `search-col-${column.key.replaceAll('_', '-')}`,
                    { 'sticky-status ui-table-sticky-start': column.key === '__db_status' },
                  ]"
                  :style="columnStyle(column.key)"
                >
                  <button
                    v-if="column.key !== '__db_status'"
                    type="button"
                    class="search-sort-header"
                    @click="emit('sort', column.key)"
                  >
                    {{ column.label
                    }}<span v-if="snapshot.sort.key === column.key" aria-hidden="true">{{
                      snapshot.sort.dir > 0 ? "↑" : "↓"
                    }}</span></button
                  ><span v-else>{{ column.label }}</span
                  ><button
                    v-if="databaseMode"
                    type="button"
                    class="search-column-resizer"
                    :aria-label="i18n.tf('search.resize_column', { column: column.label })"
                    aria-keyshortcuts="ArrowLeft ArrowRight"
                    @pointerdown="startResize($event, column.key)"
                    @keydown="resizeColumnFromKeyboard($event, column.key)"
                  ></button>
                </th>
                <th class="search-actions-column ui-table-sticky-end" scope="col">
                  {{ i18n.t("ui.actions") }}
                </th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="result in snapshot.results"
                :key="result.key"
                :class="{ selected: result.selected }"
              >
                <td
                  v-if="snapshot.capabilities.can_select"
                  class="search-select-column ui-table-sticky-start"
                >
                  <input
                    type="checkbox"
                    :checked="result.selected"
                    :aria-label="
                      i18n.tf('search.select_record_named', { record: result.record_id })
                    "
                    @change="
                      emit('toggleSelected', result, ($event.target as HTMLInputElement).checked)
                    "
                  />
                </td>
                <td
                  v-for="column in snapshot.columns"
                  :key="column.key"
                  :class="[
                    `search-col-${column.key.replaceAll('_', '-')}`,
                    {
                      'sticky-status ui-table-sticky-start': column.key === '__db_status',
                      'search-text-cell': column.key === 'text',
                    },
                  ]"
                  :style="columnStyle(column.key)"
                >
                  <template v-if="column.key === '__db_status'"
                    ><span
                      :class="['db-status', result.db_status?.kind || 'exists']"
                      :title="result.db_status?.title"
                      ><i></i>{{ result.db_status?.label || i18n.t("search.db_in_database") }}</span
                    ></template
                  ><template v-else-if="column.key === 'needs_review'"
                    ><span v-if="result.record.needs_review" class="review">{{
                      i18n.t("record.needs_review")
                    }}</span
                    ><span v-else>—</span></template
                  ><template v-else-if="column.key === 'text'"
                    ><div
                      class="search-table-text"
                      :class="{ expanded: expandedText.has(result.key) }"
                    >
                      <HighlightedText :text="result.text" :query="query" />
                    </div>
                    <button
                      v-if="result.text.length > 320"
                      type="button"
                      class="search-expand-text"
                      @click="toggleText(result.key)"
                    >
                      {{
                        expandedText.has(result.key)
                          ? i18n.t("search.show_less")
                          : i18n.t("search.show_more")
                      }}
                    </button>
                    <div
                      v-if="
                        databaseMode &&
                        (similarityPercent(result) != null || result.match_reasons.length)
                      "
                      class="search-inline-explanation"
                    >
                      <UiTooltip
                        v-if="similarityPercent(result) != null"
                        :text="i18n.t('search.similarity_explanation')"
                        trigger-mode="content"
                        placement="bottom"
                      >
                        <span class="search-relevance-mini"
                          >{{ i18n.t("search.relevance") }} {{ similarityPercent(result) }}</span
                        > </UiTooltip
                      ><span v-for="reason in result.match_reasons" :key="reason">{{
                        reason
                      }}</span>
                    </div></template
                  ><template v-else>{{ displayValue(columnValue(result, column.key)) }}</template>
                </td>
                <td class="search-actions-column ui-table-sticky-end">
                  <div class="search-record-actions">
                    <button
                      type="button"
                      class="btn tiny"
                      @click="emit('resultAction', result, 'open')"
                    >
                      {{
                        result.kind === "database" && !snapshot.is_researcher
                          ? i18n.t("ui.edit")
                          : i18n.t("research.open")
                      }}</button
                    ><button
                      v-if="result.evidence_available"
                      type="button"
                      class="btn tiny"
                      :class="{ soft: result.evidence_selected }"
                      @click="emit('resultAction', result, 'evidence')"
                    >
                      {{ result.evidence_selected ? "✓ " : ""
                      }}{{ i18n.t("ui.add_evidence") }}</button
                    ><CitationMenu
                      compact
                      @inline="emit('resultAction', result, 'citation-inline')"
                      @full="emit('resultAction', result, 'citation-full')"
                    />
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </template>
    </template>

    <nav
      v-if="snapshot.pages > 1"
      class="search-pagination"
      :aria-label="i18n.t('search.pagination')"
    >
      <button
        type="button"
        class="btn"
        :disabled="snapshot.page <= 1"
        @click="emit('changePage', snapshot.page - 1)"
      >
        ← {{ i18n.t("ui.previous") }}</button
      ><span>{{ i18n.tf("search.page_of", { page: snapshot.page, pages: snapshot.pages }) }}</span
      ><button
        type="button"
        class="btn"
        :disabled="snapshot.page >= snapshot.pages"
        @click="emit('changePage', snapshot.page + 1)"
      >
        {{ i18n.t("ui.next") }} →
      </button>
    </nav>
  </section>
</template>

<style scoped>
/* These rules travel with the panel markup. The layout itself lives in the
   global feature stylesheet (styles/features/search.css); the scoped rules
   here are the panel-specific additions, split from the ones that used to
   share selectors with the view's own status styling. */
.search-results-status {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
}
.search-results-status p {
  margin: 0;
}
.search-results-identity {
  margin: 0;
  padding-inline: var(--space-4);
}
.search-results-loading {
  min-height: 280px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 9px;
  color: var(--muted);
  font-size: 0.8125rem;
}
.search-column-resizer {
  position: absolute;
  right: -12px;
  top: 0;
  width: 24px;
  height: 100%;
  border: 0;
  background: transparent;
  cursor: col-resize;
  touch-action: none;
}
.search-column-resizer::after {
  content: "";
  position: absolute;
  right: 11px;
  top: 9px;
  bottom: 9px;
  width: 2px;
  background: transparent;
}
.search-column-resizer:hover::after,
.search-column-resizer:focus-visible::after {
  background: var(--accent);
}
.search-expand-text {
  min-height: 27px;
  margin-top: 5px;
  border: 0;
  padding: 2px 0;
  background: transparent;
  color: var(--accent-fg);
  font-size: 0.8125rem;
  font-weight: 760;
}
.search-inline-explanation {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
  margin-top: 7px;
  color: var(--muted);
  font-size: 0.8125rem;
}
.search-inline-explanation > span {
  padding: 2px 5px;
  border-radius: 999px;
  background: var(--soft);
}
.search-relevance-mini {
  background: var(--blue-soft) !important;
  color: var(--text-2) !important;
  font-weight: 780;
}
.search-results-toolbar {
  position: relative;
  z-index: 80;
  overflow: visible;
}
.search-sort-menu {
  position: relative;
  z-index: 81;
}
.search-pagination {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 12px;
  padding: 13px 14px;
  color: var(--muted);
  font-size: 0.8125rem;
}
.search-relevance-badge {
  flex: 0 0 auto;
  padding: 5px 8px;
  border-radius: 999px;
  background: var(--blue-soft);
  color: var(--text-2);
  font-size: 0.8125rem;
  font-weight: 820;
}
.search-why-result {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
  padding-top: 8px;
  border-top: 1px solid var(--line);
  color: var(--muted);
  font-size: 0.8125rem;
}
.search-why-result > span:first-child {
  font-weight: 780;
  color: var(--text-2);
}
@media (max-width: 720px) {
  .search-pagination {
    justify-content: space-between;
  }
}
@media (max-width: 720px) {
  .search-pagination span {
    font-size: 0.8125rem;
  }
}
</style>
