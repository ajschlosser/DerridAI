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
// applied, the unit rule that shaped the derived units — including the rule's
// actual parameters (group size, window size, segmentation language), because
// "every sentence" and "every five sentences in French" are different rules.
const props = defineProps<{
  /** The source asset this row was derived from. */
  originId: string;
  /** The unit rule that produced this row's units, when one was applied. */
  policy?: SourceUnitPolicy | null;
}>();

const i18n = useI18nStore();

// The parameters below mirror the bounds the server's policy validator accepts
// (api/app/unit_policy.py). Stored metadata can predate the validator or be
// hand-edited, so a value outside the accepted range falls back to the
// mode-level name rather than inventing a rule the server never accepted.
const GROUP_MIN = 2;
const GROUP_MAX = 50;
const CHARS_MIN = 60;
const CHARS_MAX = 20000;
const AUTO_MAX = CHARS_MAX * 5;

function usableSize(value: unknown, min: number, max: number): number | null {
  return typeof value === "number" && Number.isInteger(value) && value >= min && value <= max
    ? value
    : null;
}

// The segmentation language is a BCP 47 tag from source metadata. Display it
// in the reader's language when the platform knows the code; otherwise show
// the stored code itself, which is still the truth about what was applied.
const languageName = computed(() => {
  const code = typeof props.policy?.language === "string" ? props.policy.language.trim() : "";
  if (!code) return "";
  try {
    return new Intl.DisplayNames([i18n.locale], { type: "language" }).of(code) || code;
  } catch {
    return code;
  }
});

const ruleLabel = computed(() => {
  const policy = props.policy;
  const mode = policy?.mode;
  if (!mode || mode === "default") return "";
  let rule = "";
  if (mode === "paragraph" || mode === "sentence") {
    const per = usableSize(policy.per, GROUP_MIN, GROUP_MAX);
    rule =
      per !== null
        ? i18n.tf(
            mode === "paragraph"
              ? "sources.table.derived_rule_grouped_paragraphs"
              : "sources.table.derived_rule_grouped_sentences",
            { count: per },
          )
        : i18n.t(`pdf_corpus.units_mode_${mode}`);
  } else if (mode === "line") {
    rule = i18n.t("pdf_corpus.units_mode_line");
  } else if (mode === "chars") {
    const size = usableSize(policy.chars, CHARS_MIN, CHARS_MAX);
    rule =
      size !== null
        ? i18n.tf("sources.table.derived_rule_chars", { size })
        : i18n.t("pdf_corpus.units_mode_chars");
  } else if (mode === "auto") {
    const size = usableSize(policy.max_chars, CHARS_MIN, AUTO_MAX);
    rule =
      size !== null
        ? i18n.tf("sources.table.derived_rule_auto", { size })
        : i18n.t("sources.table.derived_rule_auto_generic");
  } else {
    // A mode outside the current vocabulary (legacy or corrupt metadata):
    // show the stored token rather than a fabricated rule or a broken key.
    rule = String(mode);
  }
  // The segmentation language shapes sentence division; name it for the modes
  // that consult it. Naming it for a rule that never looked at it — paragraph
  // grouping, lines, character windows — would misdescribe the rule.
  if ((mode === "sentence" || mode === "auto") && languageName.value) {
    rule = `${rule} ${i18n.tf("sources.table.derived_rule_language", {
      language: languageName.value,
    })}`;
  }
  return rule;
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
