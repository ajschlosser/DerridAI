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
import { computed } from "vue";
import type { SourceUnitPolicy } from "../../api/corpus";
import { useI18nStore } from "../../stores/i18n";

// A source row can be a derived unit asset: the same bytes as the original
// document, re-segmented under a unit rule. Without this label the two rows
// read as duplicates. The label names the origin asset and, when one was
// applied, the unit rule that shaped the derived units.
const props = defineProps<{
  /** The source asset this row was derived from. */
  originId: string;
  /** The unit rule that produced this row's units, when one was applied. */
  policy?: SourceUnitPolicy | null;
}>();

const i18n = useI18nStore();
const ruleLabel = computed(() => {
  const mode = props.policy?.mode;
  if (!mode || mode === "default") return "";
  return i18n.t(`pdf_corpus.units_mode_${mode}`);
});
</script>

<template>
  <small v-if="originId" class="st-derived">
    <strong>{{ i18n.t("sources.table.derived") }}</strong>
    <template v-if="ruleLabel">
      · {{ i18n.tf("sources.table.derived_policy", { rule: ruleLabel }) }}</template
    >
    · {{ i18n.tf("sources.table.derived_from", { asset: originId }) }}
  </small>
</template>

<style scoped>
.st-derived {
  display: block;
  color: var(--text-secondary);
  font-size: var(--fs-xs);
  overflow-wrap: anywhere;
}
.st-derived strong {
  display: inline;
  font-weight: var(--fw-semibold);
}
</style>
