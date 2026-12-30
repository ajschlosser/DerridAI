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

import { computed, ref, type ComputedRef, type Ref } from "vue";
import {
  metadataSchemasApi,
  type MetadataSchema,
  type SchemaSummary,
} from "../api/metadataSchemas";
import { label as compatibilityFieldLabel } from "../domain/sharedRecordHelpers";
import {
  chosenFilterSchemaId,
  defaultFilterSchemaId,
  filterOpsForKind,
  filterValueSuggestions,
  resolveSearchFilterFields,
  saveFilterSchemaOverride,
  type SearchFilterFieldOption,
} from "../domain/searchFilterSchema";
import type { SearchWorkspaceSnapshot } from "../types/search";

/** Borrowed state the filter-schema workspace reads from the view that owns it. */
export interface SearchFilterSchemaDeps {
  /** The applied workspace snapshot; null before the first read lands. */
  snapshot: Ref<SearchWorkspaceSnapshot | null>;
  /** True when the visible results come from the corpus database. */
  databaseMode: ComputedRef<boolean>;
}

/**
 * Own the advanced-filter schema workspace for one Search view: the schema
 * catalog and its load cache, the chosen filter schema, the resolved field
 * options, and the field/operator/value drafts the filter composer edits.
 *
 * The view drives synchronization: its read pipeline calls
 * `syncFilterSchema` after each snapshot lands, then re-checks the request
 * identity before adopting the field draft. Choosing a schema, composing a
 * filter, and resolving operators/suggestions stay inside the composable.
 * The schema refs are returned so the view's read pipeline can keep the
 * draft-fixup guard in the same order as before.
 */
export function useSearchFilterSchema(deps: SearchFilterSchemaDeps) {
  const schemaSummaries = ref<SchemaSummary[]>([]);
  const schemaCache = ref<Record<string, MetadataSchema>>({});
  const filterSchemaId = ref(defaultFilterSchemaId());
  const newFilterField = ref("work");
  const newFilterOp = ref("eq");
  const newFilterValue = ref("");

  const associatedSchemaId = computed(
    () =>
      deps.snapshot.value?.stores.find((item) => item.name === deps.snapshot.value?.active_store)
        ?.schema_id || defaultFilterSchemaId(),
  );
  const schemaFilterFields = computed<SearchFilterFieldOption[]>(() => {
    const store = deps.snapshot.value?.stores.find(
      (item) => item.name === deps.snapshot.value?.active_store,
    );
    const schema = schemaCache.value[filterSchemaId.value] || null;
    return resolveSearchFilterFields({
      schema,
      collectionFields: store?.filter_fields || [],
      availableFields: deps.snapshot.value?.filter_fields.map((field) => field.key) || [],
      labels: (key) =>
        deps.snapshot.value?.filter_fields.find((field) => field.key === key)?.label ||
        compatibilityFieldLabel(key),
      database: deps.databaseMode.value,
    });
  });

  async function loadSchema(id: string) {
    if (!id || schemaCache.value[id]) return schemaCache.value[id] || null;
    try {
      const schema = await metadataSchemasApi.get(id);
      schemaCache.value = { ...schemaCache.value, [id]: schema };
      return schema;
    } catch {
      return null;
    }
  }

  async function syncFilterSchema(next: SearchWorkspaceSnapshot) {
    try {
      if (!schemaSummaries.value.length)
        schemaSummaries.value = (await metadataSchemasApi.list()).items || [];
    } catch {
      schemaSummaries.value = [];
    }
    const store = next.stores.find((item) => item.name === next.active_store);
    filterSchemaId.value = chosenFilterSchemaId({
      store: next.active_store || "loaded",
      associatedId: store?.schema_id,
    });
    await loadSchema(filterSchemaId.value);
  }

  async function changeFilterSchema(id: string) {
    filterSchemaId.value = id || defaultFilterSchemaId();
    saveFilterSchemaOverride(
      deps.snapshot.value?.active_store || "loaded",
      filterSchemaId.value === defaultFilterSchemaId() ? "" : filterSchemaId.value,
    );
    await loadSchema(filterSchemaId.value);
    if (!schemaFilterFields.value.some((field) => field.key === newFilterField.value))
      newFilterField.value = schemaFilterFields.value[0]?.key || "";
  }

  function filterOps(field: string) {
    const kind = schemaFilterFields.value.find((item) => item.key === field)?.kind || "text";
    return filterOpsForKind(kind, {
      database: deps.databaseMode.value,
      method: deps.snapshot.value?.method,
    });
  }

  function onFilterFieldChange() {
    const ops = filterOps(newFilterField.value);
    if (!ops.some(([value]) => value === newFilterOp.value))
      newFilterOp.value = ops[0]?.[0] || "eq";
    newFilterValue.value = "";
  }

  function suggestionsFor(field: string) {
    const descriptor = schemaFilterFields.value.find((item) => item.key === field);
    return filterValueSuggestions(descriptor, deps.snapshot.value?.filter_suggestions[field] || []);
  }

  return {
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
  };
}
