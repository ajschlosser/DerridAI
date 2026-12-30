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

import type { Meta, StoryObj } from "@storybook/vue3-vite";
import SearchResultsPanel from "./SearchResultsPanel.vue";
import type { SearchWorkspaceSnapshot, SearchResult } from "../../types/search";

function result(overrides: Partial<SearchResult> = {}): SearchResult {
  return {
    key: "workspace:R-1",
    kind: "workspace",
    record_id: "R-1",
    work: "Of Grammatology",
    page_span: "12",
    text: "Deconstruction begins where the tradition locates its first undecidable: the gesture of signing, the trace that writing preserves and speech cannot.",
    record: { record_id: "R-1", work: "Of Grammatology", needs_review: false },
    selected: false,
    evidence_selected: false,
    evidence_available: false,
    distance: null,
    similarity: null,
    mmr_score: null,
    match_reasons: [],
    ...overrides,
  };
}

function snapshot(overrides: Partial<SearchWorkspaceSnapshot> = {}): SearchWorkspaceSnapshot {
  return {
    ready: true,
    is_researcher: false,
    scope: "loaded",
    query: "",
    method: "similarity",
    fetch_k: 100,
    lambda_mult: 0.7,
    advanced_open: false,
    stores: [{ name: "corpus", count: 240, filter_fields: [], schema_id: "" }],
    active_store: "corpus",
    has_database: true,
    has_loaded_records: true,
    total_loaded_records: 240,
    results: [
      result(),
      result({
        key: "workspace:R-2",
        record_id: "R-2",
        work: "Gift of Death",
        page_span: "34",
        text: "The gift that appears as gift cancels itself in the circle of reciprocity.",
      }),
    ],
    total: 240,
    page: 1,
    page_size: 25,
    pages: 10,
    layout: "compact",
    sort: { key: "work", dir: 1 },
    columns: [
      { key: "work", label: "Work" },
      { key: "page_start", label: "Page" },
      { key: "text", label: "Text" },
    ],
    available_columns: [
      { key: "work", label: "Work" },
      { key: "page_start", label: "Page" },
      { key: "text", label: "Text" },
      { key: "record_id", label: "Record" },
    ],
    facets: [],
    filters: [],
    filter_fields: [{ key: "work", label: "Work" }],
    filter_suggestions: {},
    selection_count: 0,
    selected_evidence_count: 0,
    loading: false,
    search_has_run: true,
    search_error: "",
    capabilities: {
      can_select: true,
      can_review: false,
      can_bulk_edit: false,
      can_manage_database: true,
      can_select_evidence: false,
    },
    ...overrides,
  };
}

const meta: Meta<typeof SearchResultsPanel> = {
  title: "Search/Results Panel",
  component: SearchResultsPanel,
  args: { snapshot: snapshot(), query: "", shownQuery: null, searchPhase: "idle" },
};
export default meta;
type Story = StoryObj<typeof SearchResultsPanel>;

/** Loaded records in the default table layout, with the toolbar and pagination. */
export const Default: Story = {};

/** The same results rendered as cards, each with its expandable text and actions. */
export const CardsLayout: Story = {
  args: { snapshot: snapshot({ layout: "cards" }) },
};

/**
 * A corpus-database search: relevance badges, database status, match
 * reasons, and the resizable columns that database mode offers.
 */
export const DatabaseSearch: Story = {
  args: {
    snapshot: snapshot({
      scope: "database",
      search_has_run: true,
      sort: { key: "similarity", dir: -1 },
      columns: [
        { key: "work", label: "Work" },
        { key: "__db_status", label: "Database" },
        { key: "text", label: "Text" },
      ],
      results: [
        result({
          key: "database:1",
          kind: "database",
          record_id: "R-7",
          similarity: 0.92,
          match_reasons: ["vector similarity", "title match"],
          db_status: { kind: "exists", label: "In database" },
        }),
        result({
          key: "database:2",
          kind: "database",
          record_id: "R-19",
          work: "Limited Inc",
          page_span: "88",
          similarity: 0.71,
          match_reasons: ["vector similarity"],
          db_status: { kind: "exists", label: "In database" },
        }),
      ],
    }),
    query: "différance",
    shownQuery: "différance",
  },
};

/** A failed database search: the error replaces the count, and retry is offered. */
export const SearchFailed: Story = {
  args: {
    snapshot: snapshot({
      scope: "database",
      search_error: "the corpus database is unreachable",
      results: [],
      total: 0,
    }),
    query: "différance",
    shownQuery: "différance",
  },
};

/** Results that answer an earlier submitted query than the current draft. */
export const PreviousQuery: Story = {
  args: {
    snapshot: snapshot({ scope: "database" }),
    query: "a newer draft",
    shownQuery: "the submitted query",
  },
};

/** No matches for the current query. */
export const EmptyResults: Story = {
  args: { snapshot: snapshot({ results: [], total: 0 }), query: "nothing here" },
};

/** An explicit database search in flight: the panel announces itself busy. */
export const PendingSearch: Story = {
  args: { searchPhase: "pending", query: "différance" },
};

/** Selectable rows with one selected, on a middle page of the result set. */
export const SelectionAndPaging: Story = {
  args: {
    snapshot: snapshot({
      page: 2,
      results: [
        result({ selected: true, evidence_available: true }),
        result({ key: "workspace:R-2", record_id: "R-2", work: "Gift of Death", page_span: "34" }),
      ],
      selection_count: 1,
    }),
  },
};
