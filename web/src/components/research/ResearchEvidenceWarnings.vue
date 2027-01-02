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
import { useI18nStore } from "../../stores/i18n";
import type { ResearchEvidenceWarnings } from "../../types/research";

// Flag-only evidence warnings (§15 item 4, rules decided 2026-10-16). The
// payload is computed by the backend when the answer is generated and stored
// with the run; nothing here recomputes or interprets it beyond the flags.
//
// Absence is meaningful: an answer saved before the contract exists carries
// no payload, and this component renders nothing for it — no flag and no
// claim that the answer was checked. A payload whose flags are all false
// also renders nothing: the flags are the signal, not a "checked" badge.
const props = defineProps<{
  warnings?: ResearchEvidenceWarnings | null;
}>();
const i18n = useI18nStore();

const flags = computed(() => {
  const warnings = props.warnings;
  if (!warnings || typeof warnings !== "object") return [];
  const lines: string[] = [];
  const narrow = warnings.narrow_evidence;
  if (narrow?.flagged) {
    const count = Number(narrow.citation_count ?? 0);
    if (narrow.reason === "concentration") {
      lines.push(
        i18n.tf("research.evidence_warnings_narrow_concentration", {
          dominant: Number(narrow.dominant_citations ?? 0),
          count,
        }),
      );
    } else {
      lines.push(i18n.tf("research.evidence_warnings_narrow_single", { count }));
    }
  }
  const works = warnings.named_works;
  if (works?.flagged && works.unmatched?.length) {
    lines.push(
      i18n.tf("research.evidence_warnings_unmatched_works", {
        names: works.unmatched.join(", "),
      }),
    );
  }
  const authors = warnings.named_authors;
  if (authors?.flagged && authors.unmatched?.length) {
    lines.push(
      i18n.tf("research.evidence_warnings_unmatched_authors", {
        names: authors.unmatched.join(", "),
      }),
    );
  }
  return lines;
});
</script>

<template>
  <div v-if="flags.length" class="research-evidence-warnings">
    <p class="research-evidence-warnings-title">
      {{ i18n.t("research.evidence_warnings_title") }}
    </p>
    <p v-for="(line, index) in flags" :key="index">{{ line }}</p>
    <p class="research-evidence-warnings-note">
      {{ i18n.t("research.evidence_warnings_note") }}
    </p>
  </div>
</template>

<style scoped>
.research-evidence-warnings {
  min-width: 0;
  padding: 10px 14px;
  border: 1px solid var(--tone-warn-border);
  border-radius: var(--radius-card);
  background: var(--tone-warn-bg);
  color: var(--tone-warn-fg);
}
.research-evidence-warnings p {
  margin-block: 0 6px;
  font-size: 0.875rem;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.research-evidence-warnings-title {
  font-weight: 700;
}
.research-evidence-warnings-note {
  margin-block-end: 0;
}
</style>
