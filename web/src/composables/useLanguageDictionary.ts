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

import { computed, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { systemApi, type LanguageDictionary } from "../api/system";
import { useI18nStore } from "../stores/i18n";
import { flagFor } from "../domain/languageWorkspace";
import { toast } from "./notifications";

/** The status tabs the string editor filters by; also a route query value. */
export type DictionaryStatusFilter = "all" | "localized" | "english" | "missing" | "review";

/** One string-editor row with the source text and key description resolved. */
export interface LanguageEditorRow {
  key: string;
  value: string;
  source: string;
  description: string;
  /** The translation only echoes the English source; the editor notes it as a fallback. */
  fallback: boolean;
}

/** Callbacks the dictionary workspace borrows from the view that owns it. */
export interface LanguageDictionaryDeps {
  /** Show a failure message in the view's error banner. */
  setError: (message: string) => void;
  /** Re-read the installed-locale list after a save changes names or flags. */
  refreshLanguages: () => Promise<void>;
  /** False once the owning view is gone; a completed save stops writing to it. */
  isActive: () => boolean;
}

/**
 * Own the dictionary editing workspace for one Languages view: the loaded
 * dictionary and its edit baseline, the status/category/key filters, the
 * derived rows and statistics, and the add/remove/export/import/save
 * operations.
 *
 * The view drives locale changes: its load pipeline reads a locale into
 * `current` and resets the filters for a new dictionary. Editing,
 * filtering, and saving stay inside the composable. The filter refs are
 * shared with the URL in both directions: the view syncs them into the
 * route, and this composable writes route changes back into them.
 */
export function useLanguageDictionary(deps: LanguageDictionaryDeps) {
  const i18n = useI18nStore();
  const route = useRoute();
  const current = ref<LanguageDictionary | null>(null);
  const referenceDictionary = ref<Record<string, string>>({});
  const saving = ref(false);
  const baseline = ref("");
  const keyQuery = ref(String(route.query.q || ""));
  const activeCategory = ref(String(route.query.category || "all"));
  const newKey = ref("");
  const newValue = ref("");
  const validStatusFilters = new Set(["all", "localized", "english", "missing", "review"]);
  const requestedStatusFilter = String(route.query.status || "all");
  const statusFilter = ref<DictionaryStatusFilter>(
    validStatusFilters.has(requestedStatusFilter)
      ? (requestedStatusFilter as DictionaryStatusFilter)
      : "all",
  );

  const isCanonical = computed(() => current.value?.code === "en-US");
  const allKeys = computed(() => {
    const keys = new Set<string>([
      ...Object.keys(referenceDictionary.value),
      ...Object.keys(current.value?.dictionary || {}),
    ]);
    return [...keys].sort((a, b) => a.localeCompare(b));
  });
  const categories = computed(() => {
    const counts = new Map<string, number>();
    for (const key of allKeys.value) {
      const category = key.includes(".") ? key.split(".")[0] : "other";
      counts.set(category, (counts.get(category) || 0) + 1);
    }
    return [
      { id: "all", count: allKeys.value.length },
      ...[...counts.entries()]
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([id, count]) => ({ id, count })),
    ];
  });
  const rows = computed(() =>
    allKeys.value.map((key) => [key, current.value?.dictionary?.[key] || ""] as const),
  );
  const trackedFallbackKeys = computed(
    () => new Set((current.value?.translation_report?.failed_keys || []).map(String)),
  );
  const trackedFallbackCount = computed(() => trackedFallbackKeys.value.size);
  const trackedFallbackFailures = computed(() =>
    (current.value?.translation_report?.failures || []).filter(
      (item) => item?.key && trackedFallbackKeys.value.has(String(item.key)),
    ),
  );
  const stats = computed(() => {
    const total = rows.value.length;
    let missing = 0;
    let matchesEnglish = 0;
    let localized = 0;
    for (const [key, value] of rows.value) {
      if (!value.trim()) missing += 1;
      else if (!isCanonical.value && value.trim() === sourceValue(key).trim()) matchesEnglish += 1;
      else localized += 1;
    }
    return {
      total,
      missing,
      matchesEnglish,
      localized,
      coverage: total ? Math.round(((total - missing) / total) * 100) : 0,
    };
  });
  const filteredRows = computed(() => {
    const needle = keyQuery.value.trim().toLocaleLowerCase(i18n.locale);
    return rows.value.filter(([key, value]) => {
      const category = key.includes(".") ? key.split(".")[0] : "other";
      if (activeCategory.value !== "all" && category !== activeCategory.value) return false;
      const source = sourceValue(key);
      const matchesSearch =
        !needle ||
        key.toLocaleLowerCase(i18n.locale).includes(needle) ||
        source.toLocaleLowerCase(i18n.locale).includes(needle) ||
        value.toLocaleLowerCase(i18n.locale).includes(needle);
      if (!matchesSearch) return false;
      if (statusFilter.value === "missing") return !value.trim();
      if (statusFilter.value === "review")
        return !isCanonical.value && trackedFallbackKeys.value.has(key);
      if (statusFilter.value === "english")
        return !isCanonical.value && Boolean(value.trim()) && value.trim() === source.trim();
      if (statusFilter.value === "localized")
        return isCanonical.value
          ? Boolean(value.trim())
          : Boolean(value.trim()) && value.trim() !== source.trim();
      return true;
    });
  });
  const editorRows = computed<LanguageEditorRow[]>(() =>
    filteredRows.value.map(([key, value]) => {
      const source = sourceValue(key);
      const trimmed = value.trim();
      return {
        key,
        value,
        source,
        description: describeKey(key),
        fallback: !isCanonical.value && trimmed === source.trim() && Boolean(trimmed),
      };
    }),
  );
  const dirty = computed(() => Boolean(current.value) && snapshotCurrent() !== baseline.value);

  function snapshotOf(dictionary: LanguageDictionary) {
    return JSON.stringify({
      name: dictionary.name,
      flag: dictionary.flag,
      dictionary: dictionary.dictionary,
    });
  }
  function snapshotCurrent() {
    if (!current.value) return "";
    return snapshotOf(current.value);
  }
  function describeKey(key: string) {
    const [prefix] = key.split(".");
    const kind: Record<string, string> = {
      nav: i18n.t("language.description_nav"),
      ui: i18n.t("language.description_ui"),
      users: i18n.t("language.description_users"),
      language: i18n.t("language.description_language"),
      research: i18n.t("language.description_research"),
      rag: i18n.t("language.description_rag"),
      record: i18n.t("language.description_record"),
      section: i18n.t("language.description_section"),
      role: i18n.t("language.description_role"),
      app: i18n.t("language.description_app"),
    };
    return kind[prefix] || i18n.t("language.description_generic");
  }
  function sourceValue(key: string) {
    return isCanonical.value
      ? current.value?.dictionary?.[key] || referenceDictionary.value[key] || ""
      : referenceDictionary.value[key] || "";
  }
  function updateValue(key: string, value: string) {
    if (!current.value) return;
    current.value = { ...current.value, dictionary: { ...current.value.dictionary, [key]: value } };
  }
  function exportDictionary() {
    if (!current.value) return;
    const keys =
      activeCategory.value === "all"
        ? allKeys.value
        : allKeys.value.filter(
            (key) => (key.includes(".") ? key.split(".")[0] : "other") === activeCategory.value,
          );
    const dictionary = Object.fromEntries(
      keys.map((key) => [key, current.value?.dictionary?.[key] || ""]),
    );
    const payload = {
      format: "derridai-language-dictionary-v1",
      code: current.value.code,
      name: current.value.name,
      flag: current.value.flag,
      scope: activeCategory.value === "all" ? "full" : "category",
      category: activeCategory.value === "all" ? undefined : activeCategory.value,
      dictionary,
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `${current.value.code}${activeCategory.value === "all" ? "" : `-${activeCategory.value}`}.json`;
    anchor.click();
    URL.revokeObjectURL(url);
  }
  async function importDictionary(file: File) {
    if (!current.value) return;
    try {
      const parsed = JSON.parse(await file.text()) as { code?: string; dictionary?: unknown };
      if (parsed.code && parsed.code !== current.value.code)
        throw new Error(i18n.t("language.import_locale_mismatch"));
      if (
        !parsed.dictionary ||
        typeof parsed.dictionary !== "object" ||
        Array.isArray(parsed.dictionary)
      )
        throw new Error(i18n.t("language.import_invalid"));
      const entries = Object.entries(parsed.dictionary as Record<string, unknown>).filter(
        (entry): entry is [string, string] =>
          Boolean(entry[0].trim()) && typeof entry[1] === "string",
      );
      if (!entries.length) throw new Error(i18n.t("language.import_empty"));
      current.value = {
        ...current.value,
        dictionary: { ...current.value.dictionary, ...Object.fromEntries(entries) },
      };
      toast(i18n.tf("language.imported", { count: entries.length }), {
        tone: "success",
      });
    } catch (exc) {
      deps.setError(exc instanceof Error ? exc.message : String(exc));
    }
  }
  function addDictionaryEntry() {
    if (!current.value || !isCanonical.value) return;
    const key = newKey.value.trim();
    if (!key) return;
    current.value = {
      ...current.value,
      dictionary: { ...current.value.dictionary, [key]: newValue.value },
    };
    newKey.value = "";
    newValue.value = "";
  }
  function removeDictionaryEntry(key: string) {
    if (!current.value || !isCanonical.value) return;
    const next = { ...current.value.dictionary };
    delete next[key];
    current.value = { ...current.value, dictionary: next };
  }
  async function save() {
    if (!current.value || saving.value) return false;
    // The request carries a snapshot of the dictionary as it stands when the
    // save starts. What happens to the editor while the request is in flight
    // decides how the response may be applied.
    const anchor = current.value;
    const anchorCode = anchor.code;
    // A content snapshot, not just the object reference: v-model edits to the
    // name and flag mutate the loaded object in place and keep its reference,
    // so identity alone cannot tell whether the editor moved on while the
    // request ran. The serialized snapshot is an immutable value taken now.
    const anchorSnapshot = snapshotOf(anchor);
    const payload = {
      name: anchor.name,
      flag: flagFor(anchorCode, anchor.flag),
      // Every current edit path replaces the dictionary object; the copy
      // keeps the snapshot independent even if a future one mutates in place.
      dictionary: { ...anchor.dictionary },
    };
    saving.value = true;
    deps.setError("");
    try {
      const result = await systemApi.updateLanguage(anchorCode, payload);
      // The server stored the snapshot. Global surfaces (the i18n store's
      // installed-language list) hear about it even if this view is gone.
      window.dispatchEvent(
        new CustomEvent("derridai:languages-changed", {
          detail: { source: "language-save", code: anchorCode },
        }),
      );
      if (!deps.isActive()) return true;
      if (result.code === "en-US") referenceDictionary.value = { ...result.dictionary };
      if (snapshotCurrent() === anchorSnapshot) {
        // The editor still holds exactly what the save started from: adopt
        // the server's state, including any normalization, and mark it clean.
        current.value = result;
        baseline.value = snapshotCurrent();
      } else if (current.value?.code === anchorCode) {
        // The editor kept this dictionary but moved on while the save ran.
        // The newer edits stay; the baseline moves to what the server stored
        // so the dirty flag keeps comparing against the truth.
        baseline.value = snapshotOf(result);
      }
      // Otherwise the editor moved to a different dictionary (or was torn
      // down) while the save ran; that state owns itself.
      await deps.refreshLanguages();
      toast(i18n.t("language.saved"), {
        tone: "success",
      });
      return true;
    } catch (exc) {
      if (deps.isActive()) deps.setError(exc instanceof Error ? exc.message : String(exc));
      return false;
    } finally {
      saving.value = false;
    }
  }

  // URL → filter refs; the view syncs filter refs → URL.
  watch(
    () => [route.query.q, route.query.category, route.query.status],
    ([q, category, status]) => {
      const nextQuery = String(q || "");
      const nextCategory = String(category || "all");
      const nextStatus = String(status || "all");
      if (keyQuery.value !== nextQuery) keyQuery.value = nextQuery;
      if (activeCategory.value !== nextCategory) activeCategory.value = nextCategory;
      if (validStatusFilters.has(nextStatus) && statusFilter.value !== nextStatus)
        statusFilter.value = nextStatus as DictionaryStatusFilter;
    },
  );

  return {
    current,
    referenceDictionary,
    baseline,
    saving,
    keyQuery,
    activeCategory,
    statusFilter,
    newKey,
    newValue,
    isCanonical,
    categories,
    rows,
    trackedFallbackCount,
    trackedFallbackFailures,
    stats,
    editorRows,
    dirty,
    snapshotCurrent,
    updateValue,
    addDictionaryEntry,
    removeDictionaryEntry,
    exportDictionary,
    importDictionary,
    save,
  };
}
