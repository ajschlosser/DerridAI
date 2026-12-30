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
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import * as pdfjsLib from "pdfjs-dist/legacy/build/pdf.mjs";
import { ensurePdfWorker, guardWorkerFailure, whenPdfWorkerFails } from "../domain/pdfWorkerSetup";
import { useI18nStore } from "../stores/i18n";
import type { SourceBlock } from "../api/pdfCorpus";
import UiLoadingState from "./ui/UiLoadingState.vue";

const props = withDefaults(
  defineProps<{
    pdfUrl: string;
    page: number;
    pageWidth?: number;
    pageHeight?: number;
    blocks?: SourceBlock[];
    evidenceBlockIds?: string[];
    zoomable?: boolean;
    maxWidth?: number;
    showSourceBoxes?: boolean;
  }>(),
  {
    pageWidth: 0,
    pageHeight: 0,
    blocks: () => [],
    evidenceBlockIds: () => [],
    zoomable: false,
    maxWidth: 720,
    showSourceBoxes: true,
  },
);
const i18n = useI18nStore();
const canvas = ref<HTMLCanvasElement | null>(null);
const shell = ref<HTMLElement | null>(null);
const loading = ref(false);
const error = ref("");
let loadingTask: pdfjsLib.PDFDocumentLoadingTask | null = null;
// The worker-death signal captured alongside loadingTask: a task whose worker
// died never settles (and its destroy hangs waiting for a "Terminate" reply
// that never arrives), so both awaits race this signal.
let loadingFailure: Promise<Error> | null = null;
let pdfDocument: pdfjsLib.PDFDocumentProxy | null = null;
let renderTask: pdfjsLib.RenderTask | null = null;
let documentGeneration = 0;
let renderGeneration = 0;
let resizeObserver: ResizeObserver | null = null;
let lastRenderedPage = 0;
let lastRenderedWidth = 0;
const zoom = ref(1);
/**
 * The page number that the canvas actually represents. This intentionally
 * differs from props.page while a new page is requested: retained pixels
 * must never be announced or overlaid as the new page before rendering commits.
 */
const displayedPage = ref(0);
const pageBlocks = computed(() =>
  displayedPage.value
    ? props.blocks.filter((block) => Number(block.page) === Number(displayedPage.value))
    : [],
);
const evidenceSet = computed(() => new Set(props.evidenceBlockIds.map(String)));
function boxStyle(block: SourceBlock) {
  const [x0 = 0, y0 = 0, x1 = 0, y1 = 0] = block.bbox || [];
  const width = Number(props.pageWidth || 0),
    height = Number(props.pageHeight || 0);
  if (!width || !height) return { display: "none" };
  const left = Math.max(0, Math.min(width, Math.min(Number(x0), Number(x1))));
  const right = Math.max(left, Math.min(width, Math.max(Number(x0), Number(x1))));
  const top = Math.max(0, Math.min(height, Math.min(Number(y0), Number(y1))));
  const bottom = Math.max(top, Math.min(height, Math.max(Number(y0), Number(y1))));
  return {
    insetInlineStart: `${(left / width) * 100}%`,
    top: `${(top / height) * 100}%`,
    width: `${((right - left) / width) * 100}%`,
    height: `${((bottom - top) / height) * 100}%`,
  };
}
async function cancelRender() {
  const active = renderTask;
  renderTask = null;
  if (active) {
    try {
      active.cancel?.();
      await active.promise;
    } catch (exc: unknown) {
      if (!(exc instanceof Error && exc.name === "RenderingCancelledException")) throw exc;
    }
  }
}
async function destroyDocument() {
  // Superseding and unmounting bump documentGeneration at the call site, so a
  // resumed operation can tell it was superseded before starting any load.
  renderGeneration += 1;
  lastRenderedPage = 0;
  lastRenderedWidth = 0;
  displayedPage.value = 0;
  // Teardown always ends the document session: leaving the spinner or an old
  // error on screen after a close/unmount would misreport the viewer state.
  loading.value = false;
  error.value = "";
  const node = canvas.value;
  if (node) {
    node.width = 0;
    node.height = 0;
  }
  await cancelRender().catch(() => {});
  const task = loadingTask;
  const doc = pdfDocument;
  const failure = loadingFailure;
  loadingTask = null;
  pdfDocument = null;
  loadingFailure = null;
  if (task) {
    try {
      // A dead worker makes this destroy hang on its "Terminate" round-trip;
      // the captured signal belongs to the task's own worker generation, so
      // racing it unblocks teardown without waiting on a newer generation.
      await guardWorkerFailure(task.destroy?.() ?? Promise.resolve(), failure);
    } catch {
      // The worker death is already surfaced by the operation that owned the
      // task; teardown only needs to move on.
    }
  } else if (doc) {
    try {
      await doc.destroy?.();
    } catch (exc) {
      void exc;
    }
  }
}
async function loadDocument() {
  // The operation token and the requested URL are captured synchronously, so
  // "the latest call wins" holds regardless of the order operations resume in
  // after the await boundaries below.
  const token = ++documentGeneration;
  const requestedUrl = props.pdfUrl;
  await destroyDocument();
  if (token !== documentGeneration) return;
  if (!requestedUrl) return;
  error.value = "";
  loading.value = true;
  try {
    await ensurePdfWorker();
    // The worker initialization may have been slow enough for a newer call (or
    // an unmount) to supersede this one, or for the URL to change without a
    // newer call having started yet. Only the current operation for the
    // current URL may initiate a document load.
    if (token !== documentGeneration || requestedUrl !== props.pdfUrl) return;
    const task = pdfjsLib.getDocument({ url: requestedUrl, withCredentials: true });
    loadingTask = task;
    // Captured in the same synchronous block as getDocument: pdf.js never
    // settles a loading task whose worker died mid-load.
    loadingFailure = whenPdfWorkerFails();
    const doc = await guardWorkerFailure(task.promise, loadingFailure);
    if (token !== documentGeneration) {
      await doc.destroy?.();
      return;
    }
    pdfDocument = doc;
    await nextTick();
    await renderPage();
  } catch (exc: unknown) {
    if (token === documentGeneration)
      error.value = exc instanceof Error ? exc.message : String(exc);
  } finally {
    if (token === documentGeneration) loading.value = false;
  }
}
async function renderPage() {
  const token = ++renderGeneration;
  error.value = "";
  if (!pdfDocument || !canvas.value) return;
  loading.value = true;
  try {
    await cancelRender();
    const safePage = Math.min(Math.max(1, Number(props.page) || 1), pdfDocument.numPages);
    const page = await pdfDocument.getPage(safePage);
    if (token !== renderGeneration) return;
    const available =
      Math.max(160, Math.min(Number(props.maxWidth) || 720, shell.value?.clientWidth || 700)) *
      zoom.value;
    if (safePage === lastRenderedPage && Math.abs(available - lastRenderedWidth) < 3) return;
    const base = page.getViewport({ scale: 1 });
    const viewport = page.getViewport({ scale: available / base.width });
    const outputScale = Math.min(2, window.devicePixelRatio || 1);
    const node = canvas.value;
    if (!node) return;
    if (safePage !== displayedPage.value) displayedPage.value = 0;
    node.width = Math.floor(viewport.width * outputScale);
    node.height = Math.floor(viewport.height * outputScale);
    node.style.width = `${Math.floor(viewport.width)}px`;
    node.style.height = `${Math.floor(viewport.height)}px`;
    const context = node.getContext("2d");
    if (!context) throw new Error("Canvas 2D context is unavailable.");
    const active = page.render({
      canvasContext: context,
      viewport,
      transform: outputScale === 1 ? undefined : [outputScale, 0, 0, outputScale, 0, 0],
    });
    renderTask = active;
    await active.promise;
    if (renderTask === active) {
      renderTask = null;
      lastRenderedPage = safePage;
      lastRenderedWidth = available;
      displayedPage.value = safePage;
    }
  } catch (exc: unknown) {
    if (
      !(exc instanceof Error && exc.name === "RenderingCancelledException") &&
      token === renderGeneration
    )
      error.value = exc instanceof Error ? exc.message : String(exc);
  } finally {
    if (token === renderGeneration) loading.value = false;
  }
}
function setZoom(value: number) {
  if (!props.zoomable) return;
  zoom.value = Math.max(1, Math.min(2.5, Number(value.toFixed(2))));
  void nextTick(renderPage);
}
watch(
  () => props.pdfUrl,
  () => void loadDocument(),
  { immediate: true },
);
watch(
  () => [props.page, zoom.value],
  () => void nextTick(renderPage),
);
onMounted(() => {
  if (typeof ResizeObserver !== "undefined" && shell.value) {
    let timer: number | undefined;
    resizeObserver = new ResizeObserver(() => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => void renderPage(), 80);
    });
    resizeObserver.observe(shell.value);
  }
});
onBeforeUnmount(async () => {
  resizeObserver?.disconnect();
  resizeObserver = null;
  // Supersede any in-flight load so a resumed operation cannot start a
  // document load for a component that no longer exists.
  documentGeneration += 1;
  await destroyDocument();
});
</script>

<template>
  <section ref="shell" class="pdf-evidence-viewer" :aria-label="i18n.t('pdf_corpus.source_pdf')">
    <div
      v-if="zoomable"
      class="viewer-controls"
      role="group"
      :aria-label="i18n.t('pdf_corpus.pdf_zoom_controls')"
    >
      <button type="button" class="btn small" :disabled="zoom <= 1" @click="setZoom(zoom - 0.25)">
        {{ i18n.t("pdf_corpus.zoom_out") }}
      </button>
      <span aria-live="polite">{{ Math.round(zoom * 100) }}%</span>
      <button type="button" class="btn small" :disabled="zoom >= 2.5" @click="setZoom(zoom + 0.25)">
        {{ i18n.t("pdf_corpus.zoom_in") }}
      </button>
      <button type="button" class="btn small" :disabled="zoom === 1" @click="setZoom(1)">
        {{ i18n.t("pdf_corpus.zoom_reset") }}
      </button>
    </div>
    <UiLoadingState v-if="loading" :label="i18n.t('pdf_corpus.pdf_loading')" />
    <div v-if="error" class="viewer-state error" role="alert">
      {{
        i18n.tf("pdf_corpus.pdf_render_error", {
          error,
        })
      }}
    </div>
    <div
      class="page-stage"
      :class="{ zoomed: zoom > 1 }"
      :aria-busy="loading ? 'true' : 'false'"
      :style="{ maxWidth: `${props.maxWidth}px` }"
    >
      <canvas
        ref="canvas"
        :aria-label="
          displayedPage
            ? i18n.tf('pdf_corpus.pdf_page_canvas', { page: displayedPage })
            : i18n.t('pdf_corpus.pdf_loading')
        "
      ></canvas>
      <div v-if="showSourceBoxes" class="block-overlay" aria-hidden="true">
        <span
          v-for="block in pageBlocks"
          :key="block.block_id"
          class="source-box"
          :class="{ evidence: evidenceSet.has(block.block_id) }"
          :style="boxStyle(block)"
        ></span>
      </div>
      <slot name="overlay"></slot>
    </div>
    <p v-if="displayedPage" class="viewer-caption">
      {{ i18n.tf("pdf_corpus.pdf_highlight_help", { page: displayedPage }) }}
    </p>
  </section>
</template>

<style scoped>
.pdf-evidence-viewer {
  display: grid;
  gap: 8px;
  padding: 10px;
  overflow: auto;
  background: var(--soft);
  border-bottom: 1px solid var(--line);
}
.viewer-controls {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}
.page-stage {
  position: relative;
  justify-self: center;
  max-width: none;
  line-height: 0;
  background: var(--card);
  box-shadow: 0 1px 8px rgb(0 0 0 / 0.12);
}
canvas {
  display: block;
  max-width: none;
  height: auto;
}
.block-overlay {
  position: absolute;
  inset: 0;
  pointer-events: none;
}
.source-box {
  position: absolute;
  border: 1px solid color-mix(in srgb, var(--accent) 38%, transparent);
  background: color-mix(in srgb, var(--accent) 7%, transparent);
  border-radius: 2px;
}
.source-box.evidence {
  border: 2px solid var(--accent);
  background: color-mix(in srgb, var(--accent) 20%, transparent);
  box-shadow: 0 0 0 1px color-mix(in srgb, var(--card) 80%, transparent);
}
.viewer-state {
  padding: 7px 9px;
  border: 1px solid var(--line);
  border-radius: 7px;
  background: var(--card);
  font-size: 0.8125rem;
}
.viewer-state.error {
  border-color: var(--tone-danger-border);
  color: var(--tone-danger-fg);
}
.viewer-caption {
  margin: 0;
  font-size: 0.8125rem;
  color: var(--muted);
  line-height: 1.4;
}
.viewer-controls :is(button):focus-visible {
  outline: 3px solid var(--accent);
  outline-offset: 2px;
}
@media (prefers-reduced-motion: reduce) {
  .source-box {
    transition: none;
  }
}
</style>
