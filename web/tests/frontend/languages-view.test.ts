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

// Extraction safety net for the Languages workspace view. `language-policy-card.test.ts`
// pins the policy card and the dictionary-read lifecycle; this file pins the surfaces that
// decomposition moves into components: the locale rail, the translation toolbar and filters,
// dictionary export, the unsaved-switch and remove confirmations, the install dialog with its
// model-risk gate, policy-term editing, and the locale preferences card. Assertions favor
// structure and wiring over exact copy so refactors that keep behavior green stay green.

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { defineComponent, h } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  system: {
    languages: vi.fn(),
    language: vi.fn(),
    updateLanguage: vi.fn(),
    deleteLanguage: vi.fn(),
    languageContentPolicy: vi.fn(),
    updateLanguageContentPolicy: vi.fn(),
    generateLanguageContentPolicy: vi.fn(),
    researcherProviderStatus: vi.fn(),
    installLanguage: vi.fn(),
  },
  jobs: { list: vi.fn(), get: vi.fn(), cancel: vi.fn() },
  profiles: {
    getProviderProfilesForUi: vi.fn((): Array<Record<string, unknown>> => []),
    getDefaultProviderProfileId: vi.fn(() => ""),
  },
  jobsActions: { registerExternalJob: vi.fn() },
  follow: { followResource: vi.fn(() => () => {}) },
}));

vi.mock("../../src/api/system", () => ({ systemApi: api.system }));
vi.mock("../../src/api/jobs", () => ({ jobsApi: api.jobs }));
vi.mock("../../src/domain/sharedProviderProfiles", () => ({
  getProviderProfilesForUi: api.profiles.getProviderProfilesForUi,
  getDefaultProviderProfileId: api.profiles.getDefaultProviderProfileId,
}));
vi.mock("../../src/domain/jobsActions", () => ({
  registerExternalJob: api.jobsActions.registerExternalJob,
}));
vi.mock("../../src/realtime/follow", () => ({ followResource: api.follow.followResource }));

const router = vi.hoisted(() => ({
  route: { query: {} as Record<string, string> },
  replace: vi.fn(),
}));

vi.mock("vue-router", () => ({
  useRoute: () => router.route,
  useRouter: () => ({ replace: router.replace }),
}));

// Pass-through spy: the real toast keeps its module-state behavior, and tests
// can count calls without rendering the notification surface.
vi.mock("../../src/composables/notifications", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../src/composables/notifications")>();
  return { ...actual, toast: vi.fn(actual.toast) };
});

import LanguagesView from "../../src/views/LanguagesView.vue";
import { toast } from "../../src/composables/notifications";
import { useLanguageDictionary } from "../../src/composables/useLanguageDictionary";
import type { LanguageInfo } from "../../src/api/system";

const EN_DICTIONARY: Record<string, string> = {
  "app.name": "DerridAI",
  "nav.home": "Home",
  "nav.about": "About us",
  "settings.title": "Settings",
  "ui.save": "",
};
const DE_DICTIONARY: Record<string, string> = {
  "app.name": "DerridAI",
  "nav.home": "Startseite",
};
const FR_DICTIONARY: Record<string, string> = { "app.name": "DerridAI" };

let installed: LanguageInfo[] = [];

function dictionaryFor(code: string) {
  if (code === "de-DE") return { code, name: "German", flag: "🇩🇪", dictionary: DE_DICTIONARY };
  if (code === "fr-CA") return { code, name: "Français", flag: "🇨🇦", dictionary: FR_DICTIONARY };
  return { code: "en-US", name: "English", flag: "🇺🇸", dictionary: EN_DICTIONARY };
}

async function mountView() {
  setActivePinia(createPinia());
  const wrapper = mount(LanguagesView);
  await flushPromises();
  return wrapper;
}

type Wrapper = Awaited<ReturnType<typeof mountView>>;

/** Teleported dialogs live outside the wrapper element; query the document instead. */
function dialogById(id: string) {
  const title = document.getElementById(id);
  return title ? title.closest<HTMLElement>(".native-confirm-card, section") : null;
}

/** Accepts a raw element or a Vue Test Utils DOMWrapper around one. */
type ElementLike = Element | { element: Element };
function asElement(target: ElementLike): Element {
  return "element" in target ? target.element : target;
}

function buttonIn(root: ElementLike | null, text: string) {
  const button = [...(root ? asElement(root).querySelectorAll("button") : [])].find((item) =>
    item.textContent?.includes(text),
  );
  if (!button) throw new Error(`No button containing ${JSON.stringify(text)} found`);
  return button as HTMLButtonElement;
}

function buttonByText(wrapper: Wrapper, text: string) {
  const button = wrapper.findAll("button").find((item) => item.text().includes(text));
  if (!button) throw new Error(`No button containing ${JSON.stringify(text)} found`);
  return button;
}

function setNativeValue(target: ElementLike, value: string, eventName = "input") {
  const element = asElement(target);
  (element as HTMLInputElement).value = value;
  element.dispatchEvent(new Event(eventName, { bubbles: true }));
}

let activeWrapper: Wrapper | null = null;

async function mountAndTrack() {
  activeWrapper = await mountView();
  return activeWrapper;
}

beforeEach(() => {
  vi.clearAllMocks();
  router.route.query = {};
  router.replace.mockReset();
  installed = [
    { code: "en-US", name: "English", flag: "🇺🇸", content_policy_ready: true },
    { code: "fr-CA", name: "Français", flag: "🇨🇦", content_policy_ready: true },
    { code: "de-DE", name: "German", flag: "🇩🇪", content_policy_ready: false },
  ];
  api.system.languages.mockImplementation(async () => ({ languages: installed }));
  api.system.language.mockImplementation(async (code: string) => dictionaryFor(code));
  api.system.updateLanguage.mockImplementation(
    async (_code: string, payload: Record<string, unknown>) => ({
      code: "en-US",
      name: "English",
      flag: "🇺🇸",
      ...payload,
    }),
  );
  api.system.deleteLanguage.mockImplementation(async (code: string) => {
    installed = installed.filter((item) => item.code !== code);
    return { ok: true };
  });
  api.system.languageContentPolicy.mockResolvedValue({
    status: "ready",
    blocked_terms: [],
    contextual_terms: [],
  });
  api.system.updateLanguageContentPolicy.mockImplementation(
    async (_code: string, payload: Record<string, unknown>) => ({
      status: "ready",
      ...payload,
    }),
  );
  api.system.generateLanguageContentPolicy.mockReset();
  api.system.researcherProviderStatus.mockResolvedValue({ available: true, error: "" });
  api.system.installLanguage.mockResolvedValue({ id: "job-1", status: "queued" });
  api.jobs.list.mockResolvedValue({ jobs: [] });
  api.profiles.getProviderProfilesForUi.mockReset();
  api.profiles.getProviderProfilesForUi.mockReturnValue([]);
  api.profiles.getDefaultProviderProfileId.mockReset();
  api.profiles.getDefaultProviderProfileId.mockReturnValue("");
  api.follow.followResource.mockReturnValue(() => {});
});

afterEach(() => {
  activeWrapper?.unmount();
  activeWrapper = null;
  vi.restoreAllMocks();
});

describe("Languages workspace", () => {
  it("lists installed locales with kind badges, a pending-policy banner, and working search", async () => {
    const wrapper = await mountAndTrack();
    const cards = wrapper.findAll(".language-locale-card");
    expect(cards).toHaveLength(3);
    expect(cards[0].classes()).toContain("active");
    expect(cards[0].attributes("aria-current")).toBe("page");
    // de-DE has no content policy yet; en-US and fr-CA are built in.
    expect(cards[2].get(".locale-kind").classes()).toContain("policy-needed");
    expect(cards[1].get(".locale-kind").classes()).not.toContain("policy-needed");
    expect(wrapper.find(".language-policy-banner").exists()).toBe(true);

    setNativeValue(wrapper.get(".language-search-field input"), "de");
    await flushPromises();
    expect(wrapper.findAll(".language-locale-card")).toHaveLength(1);
    expect(wrapper.find(".language-empty-list").exists()).toBe(false);

    setNativeValue(wrapper.get(".language-search-field input"), "zzz");
    await flushPromises();
    expect(wrapper.find(".language-empty-list").exists()).toBe(true);
    wrapper.unmount();
    activeWrapper = null;
  });

  it("loads the selected locale's dictionary and syncs the route query", async () => {
    const wrapper = await mountAndTrack();
    await wrapper.findAll(".language-locale-card")[2].trigger("click");
    await flushPromises();
    expect(api.system.language).toHaveBeenLastCalledWith("de-DE");
    expect(wrapper.get(".language-editor-hero").text()).toContain("German");
    expect(router.replace).toHaveBeenLastCalledWith(
      expect.objectContaining({ query: expect.objectContaining({ locale: "de-DE" }) }),
    );
  });

  it("guards a dirty dictionary behind the unsaved dialog, then discards and switches", async () => {
    const wrapper = await mountAndTrack();
    setNativeValue(wrapper.get(".language-target-cell textarea"), "Changed value");
    await flushPromises();
    expect(wrapper.find(".unsaved-dot").exists()).toBe(true);

    await wrapper.findAll(".language-locale-card")[1].trigger("click");
    await flushPromises();
    expect(dialogById("unsaved-language-title")).not.toBeNull();
    expect(api.system.language).not.toHaveBeenCalledWith("fr-CA");

    buttonIn(dialogById("unsaved-language-title"), "Discard & switch").click();
    await flushPromises();
    expect(api.system.language).toHaveBeenCalledWith("fr-CA");
    expect(dialogById("unsaved-language-title")).toBeNull();
  });

  it("saves the dictionary before switching locales from the unsaved dialog", async () => {
    const wrapper = await mountAndTrack();
    setNativeValue(wrapper.get(".language-target-cell textarea"), "Changed value");
    await flushPromises();
    await wrapper.findAll(".language-locale-card")[1].trigger("click");
    await flushPromises();

    buttonIn(dialogById("unsaved-language-title"), "Save & switch").click();
    await flushPromises();
    expect(api.system.updateLanguage).toHaveBeenCalledWith(
      "en-US",
      expect.objectContaining({
        name: "English",
        dictionary: expect.objectContaining({ "app.name": "Changed value" }),
      }),
    );
    expect(api.system.language).toHaveBeenCalledWith("fr-CA");
  });

  it("offers removal only for custom locales and deletes after confirmation", async () => {
    const wrapper = await mountAndTrack();
    expect(wrapper.find(".language-remove-action").exists()).toBe(false);

    await wrapper.findAll(".language-locale-card")[2].trigger("click");
    await flushPromises();
    buttonIn(wrapper.get(".language-identity-card"), "Remove language").click();
    await flushPromises();
    expect(dialogById("remove-language-title")).not.toBeNull();

    buttonIn(dialogById("remove-language-title"), "Remove language").click();
    await flushPromises();
    expect(api.system.deleteLanguage).toHaveBeenCalledWith("de-DE");
    expect(dialogById("remove-language-title")).toBeNull();
    expect(installed.some((item) => item.code === "de-DE")).toBe(false);
  });

  it("filters the string editor by status tab, category, and key search", async () => {
    const wrapper = await mountAndTrack();
    const tabs = wrapper.findAll(".language-filter-tabs button");
    // Canonical dictionary: All, localized, and Missing tabs (review/english are translation-only).
    expect(tabs).toHaveLength(3);
    expect(wrapper.findAll(".language-string-row")).toHaveLength(5);

    tabs[2].trigger("click");
    await flushPromises();
    expect(tabs[2].attributes("aria-pressed")).toBe("true");
    const missingRows = wrapper.findAll(".language-string-row");
    expect(missingRows).toHaveLength(1);
    expect(missingRows[0].get(".language-key-cell code").text()).toBe("ui.save");

    tabs[0].trigger("click");
    await flushPromises();
    setNativeValue(wrapper.get(".language-category-select select"), "nav", "change");
    await flushPromises();
    expect(wrapper.findAll(".language-string-row")).toHaveLength(2);

    setNativeValue(wrapper.get(".language-category-select select"), "all", "change");
    await flushPromises();
    setNativeValue(wrapper.get(".language-key-search input"), "derridai");
    await flushPromises();
    const searched = wrapper.findAll(".language-string-row");
    expect(searched).toHaveLength(1);
    expect(searched[0].get(".language-key-cell code").text()).toBe("app.name");
  });

  it("exports only the selected category with the versioned payload shape", async () => {
    let captured: Blob | null = null;
    Object.defineProperty(URL, "createObjectURL", {
      configurable: true,
      value: vi.fn((blob: Blob) => {
        captured = blob;
        return "blob:export";
      }),
    });
    Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: vi.fn() });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);

    const wrapper = await mountAndTrack();
    setNativeValue(wrapper.get(".language-category-select select"), "nav", "change");
    await flushPromises();
    buttonIn(wrapper.get(".language-translation-toolbar"), "Export dictionary").click();
    await flushPromises();

    expect(captured).not.toBeNull();
    const payload = JSON.parse(await (captured as unknown as Blob).text());
    expect(payload).toMatchObject({
      format: "derridai-language-dictionary-v1",
      code: "en-US",
      scope: "category",
      category: "nav",
    });
    expect(Object.keys(payload.dictionary).sort()).toEqual(["nav.about", "nav.home"]);
  });

  it("suggests the display name for a typed locale code and gates risky translation models", async () => {
    api.profiles.getProviderProfilesForUi.mockReturnValue([
      { id: "p1", name: "Small", type: "ollama", model: "phi-3-mini", base_url: "" },
    ]);
    api.profiles.getDefaultProviderProfileId.mockReturnValue("p1");
    const wrapper = await mountAndTrack();

    buttonByText(wrapper, "Install language").trigger("click");
    await flushPromises();
    const dialog = document.querySelector<HTMLElement>(".language-install-dialog");
    expect(dialog).not.toBeNull();

    const codeInput = dialog!.querySelector<HTMLInputElement>('input[placeholder="de-DE"]')!;
    // it-IT is deliberately not in the installed fixture: an already-installed code
    // would keep the submit button disabled via the duplicate-code gate.
    setNativeValue(codeInput, "it-IT");
    await flushPromises();
    const nameInput = dialog!.querySelector<HTMLInputElement>(
      'input[placeholder="Deutsch (Deutschland)"]',
    )!;
    // Intl.DisplayNames qualifies the region for it-IT; the same API drives the app's suggestion.
    expect(nameInput.value).toBe("Italian (Italy)");

    // phi-3-mini is a small general-purpose model: translation quality risk must be acknowledged.
    const warning = dialog!.querySelector(".language-model-warning");
    expect(warning).not.toBeNull();
    const submit = buttonIn(dialog!.querySelector(".workflow-actions"), "Translate");
    expect(submit.disabled).toBe(true);
    const acknowledge = warning!.querySelector<HTMLInputElement>('input[type="checkbox"]')!;
    acknowledge.checked = true;
    acknowledge.dispatchEvent(new Event("change", { bubbles: true }));
    await flushPromises();
    expect(submit.disabled).toBe(false);
  });

  it("installs the drafted locale through the provider and tracks the job", async () => {
    api.profiles.getProviderProfilesForUi.mockReturnValue([
      { id: "p1", name: "Local", type: "ollama", model: "llama3.1:8b", base_url: "" },
    ]);
    api.profiles.getDefaultProviderProfileId.mockReturnValue("p1");
    const wrapper = await mountAndTrack();

    buttonByText(wrapper, "Install language").trigger("click");
    await flushPromises();
    const dialog = document.querySelector<HTMLElement>(".language-install-dialog")!;
    setNativeValue(dialog.querySelector<HTMLInputElement>('input[placeholder="de-DE"]')!, "it-IT");
    await flushPromises();

    buttonIn(dialog.querySelector(".workflow-actions"), "Translate").click();
    await flushPromises();
    expect(api.system.researcherProviderStatus).toHaveBeenCalled();
    expect(api.system.installLanguage).toHaveBeenCalledWith(
      expect.objectContaining({
        code: "it-IT",
        name: "Italian (Italy)",
        provider: "ollama",
        model: "llama3.1:8b",
      }),
    );
    expect(api.jobsActions.registerExternalJob).toHaveBeenCalled();
    expect(api.follow.followResource).toHaveBeenCalled();
    // The dialog closed and the running job shows the progress card.
    expect(document.querySelector(".language-install-dialog")).toBeNull();
    expect(wrapper.find(".translation-progress-card").exists()).toBe(true);
  });

  it("confirms before discarding a dirty install draft", async () => {
    const wrapper = await mountAndTrack();
    wrapper.get(".language-workspace-header button.btn.primary").trigger("click");
    await flushPromises();
    const dialog = document.querySelector<HTMLElement>(".language-install-dialog")!;
    setNativeValue(dialog.querySelector<HTMLInputElement>('input[placeholder="de-DE"]')!, "de-DE");
    await flushPromises();

    buttonIn(dialog.querySelector(".workflow-actions"), "Cancel").click();
    await flushPromises();
    expect(dialogById("discard-install-title")).not.toBeNull();
    expect(document.querySelector(".language-install-dialog")).not.toBeNull();

    buttonIn(dialogById("discard-install-title"), "Discard").click();
    await flushPromises();
    expect(document.querySelector(".language-install-dialog")).toBeNull();
    expect(api.system.installLanguage).not.toHaveBeenCalled();
  });

  it("edits blocked terms locally and persists them with the policy save", async () => {
    // policyReady requires at least one term, so the terms editor renders from the start.
    api.system.languageContentPolicy.mockResolvedValue({
      status: "ready",
      blocked_terms: ["existing"],
      contextual_terms: [],
    });
    const wrapper = await mountAndTrack();
    const addForm = wrapper.get(".language-policy-add");
    setNativeValue(addForm.get("input"), "spam");
    await flushPromises();
    addForm.trigger("submit");
    await flushPromises();
    expect(
      wrapper
        .get(".language-policy-terms")
        .findAll("code")
        .map((code) => code.text()),
    ).toEqual(["existing", "spam"]);

    buttonIn(addForm.element, "Save policy").click();
    await flushPromises();
    expect(api.system.updateLanguageContentPolicy).toHaveBeenCalledWith("en-US", {
      blocked_terms: ["existing", "spam"],
      contextual_terms: [],
    });
  });

  it("renders the locale preferences card with the live time preview", async () => {
    const wrapper = await mountAndTrack();
    const card = wrapper.get(".locale-preferences-card");
    expect(card.findAll(".locale-preference-field select")).toHaveLength(2);
    expect(card.get(".locale-time-preview strong").text()).not.toBe("");
    const zones = card.findAll(".locale-preference-field select")[1].findAll("option");
    expect(zones[0].attributes("value")).toBe("auto");
  });
});

describe("dictionary save races", () => {
  /** A save request the test controls: it stays pending until resolve() runs. */
  function deferredSave() {
    let resolve!: (value: unknown) => void;
    const pending = new Promise((res) => {
      resolve = res;
    });
    api.system.updateLanguage.mockImplementationOnce(() => pending);
    return { resolve };
  }

  function firstEditorValue(wrapper: Wrapper) {
    const row = wrapper.get(".language-target-cell textarea");
    return (row.element as HTMLTextAreaElement).value;
  }

  it("keeps edits made while a save is in flight and stays dirty against the stored state", async () => {
    const wrapper = await mountAndTrack();
    const save = deferredSave();
    setNativeValue(wrapper.get(".language-target-cell textarea"), "First edit");
    await flushPromises();
    const saveButton = buttonByText(wrapper, "Save dictionary");
    await saveButton.trigger("click");
    await flushPromises();
    // While the request is pending the save control is disabled...
    expect((saveButton.element as HTMLButtonElement).disabled).toBe(true);

    // ...but the editor stays usable, and those later edits must survive.
    setNativeValue(wrapper.get(".language-target-cell textarea"), "Second edit");
    await flushPromises();

    save.resolve({
      code: "en-US",
      name: "English",
      flag: "🇺🇸",
      dictionary: { ...EN_DICTIONARY, "app.name": "First edit" },
    });
    await flushPromises();

    // The request carried the snapshot taken when the save started.
    expect(api.system.updateLanguage).toHaveBeenCalledWith(
      "en-US",
      expect.objectContaining({
        dictionary: expect.objectContaining({ "app.name": "First edit" }),
      }),
    );
    // The response must not clobber the newer edit, and the dictionary stays
    // dirty because the newer edit is not what the server stored.
    expect(firstEditorValue(wrapper)).toBe("Second edit");
    expect(wrapper.find(".unsaved-dot").exists()).toBe(true);
  });

  it("keeps a name edit made in place while a save is in flight", async () => {
    const wrapper = await mountAndTrack();
    const deferred = deferredSave();
    setNativeValue(wrapper.get(".language-target-cell textarea"), "Stored value");
    await flushPromises();
    await buttonByText(wrapper, "Save dictionary").trigger("click");
    await flushPromises();

    // Rename in place while the save is pending: v-model mutates the loaded
    // object without replacing it, so object identity cannot see the edit.
    await wrapper.get(".language-identity-card input").setValue("Renamed language");
    await flushPromises();

    deferred.resolve({
      code: "en-US",
      name: "English",
      flag: "🇺🇸",
      dictionary: { ...EN_DICTIONARY, "app.name": "Stored value" },
    });
    await flushPromises();

    // The request carried the name as it stood when the save started; the
    // later rename survives the response instead of being reverted and
    // marked saved.
    expect(api.system.updateLanguage).toHaveBeenCalledWith(
      "en-US",
      expect.objectContaining({ name: "English" }),
    );
    expect((wrapper.get(".language-identity-card input").element as HTMLInputElement).value).toBe(
      "Renamed language",
    );
    expect(wrapper.find(".unsaved-dot").exists()).toBe(true);
  });

  it("keeps the newly selected locale when an in-flight save resolves after a discard-switch", async () => {
    const wrapper = await mountAndTrack();
    const save = deferredSave();
    setNativeValue(wrapper.get(".language-target-cell textarea"), "Unsaved edit");
    await flushPromises();
    await buttonByText(wrapper, "Save dictionary").trigger("click");
    await flushPromises();

    // Switching while dirty opens the confirmation; discarding loads the other
    // locale while the first save is still pending.
    await wrapper.findAll(".language-locale-card")[1].trigger("click");
    await flushPromises();
    buttonIn(dialogById("unsaved-language-title"), "Discard & switch").click();
    await flushPromises();
    expect(wrapper.get(".language-editor-hero").text()).toContain("Français");

    save.resolve({
      code: "en-US",
      name: "English",
      flag: "🇺🇸",
      dictionary: { ...EN_DICTIONARY, "app.name": "Unsaved edit" },
    });
    await flushPromises();

    // The stale response belongs to the dictionary the view has left.
    expect(wrapper.get(".language-editor-hero").text()).toContain("Français");
    expect(firstEditorValue(wrapper)).toBe("DerridAI");
  });

  it("surfaces a failed save and keeps the edits and the dirty indicator", async () => {
    const wrapper = await mountAndTrack();
    api.system.updateLanguage.mockRejectedValueOnce(new Error("Backend unavailable"));
    setNativeValue(wrapper.get(".language-target-cell textarea"), "Unsaved edit");
    await flushPromises();
    await buttonByText(wrapper, "Save dictionary").trigger("click");
    await flushPromises();

    expect(wrapper.get(".language-alert.error").text()).toContain("Backend unavailable");
    expect(wrapper.find(".unsaved-dot").exists()).toBe(true);
    expect(firstEditorValue(wrapper)).toBe("Unsaved edit");
    // The save control is usable again.
    expect((buttonByText(wrapper, "Save dictionary").element as HTMLButtonElement).disabled).toBe(
      false,
    );
  });

  it("does not toast a disposed view but still notifies global listeners", async () => {
    const wrapper = await mountAndTrack();
    const seen: CustomEvent[] = [];
    const listener = (event: Event) => {
      seen.push(event as CustomEvent);
    };
    window.addEventListener("derridai:languages-changed", listener);
    const save = deferredSave();
    setNativeValue(wrapper.get(".language-target-cell textarea"), "Unsaved edit");
    await flushPromises();
    await buttonByText(wrapper, "Save dictionary").trigger("click");
    await flushPromises();
    const toastsBefore = vi.mocked(toast).mock.calls.length;

    wrapper.unmount();
    activeWrapper = null;
    save.resolve({ code: "en-US", name: "English", flag: "🇺🇸", dictionary: EN_DICTIONARY });
    await flushPromises();
    window.removeEventListener("derridai:languages-changed", listener);

    // The save succeeded server-side, so global surfaces still hear about it...
    expect(seen.filter((event) => event.detail?.source === "language-save")).toHaveLength(1);
    // ...but the dead view gets no success toast.
    expect(vi.mocked(toast).mock.calls.length).toBe(toastsBefore);
  });

  it("skips the locale refresh when the owning view is gone", async () => {
    setActivePinia(createPinia());
    const deferred = deferredSave();
    const refreshLanguages = vi.fn(async () => {});
    let workspace!: ReturnType<typeof useLanguageDictionary>;
    mount(
      defineComponent({
        setup() {
          workspace = useLanguageDictionary({
            setError: vi.fn(),
            refreshLanguages,
            isActive: () => false,
          });
          return () => h("div");
        },
      }),
    );
    workspace.current.value = {
      code: "en-US",
      name: "English",
      flag: "🇺🇸",
      dictionary: EN_DICTIONARY,
    };

    const pending = workspace.save();
    deferred.resolve({
      code: "en-US",
      name: "English",
      flag: "🇺🇸",
      dictionary: EN_DICTIONARY,
    });
    await pending;

    // The composable's own deps spy is the only honest observation point:
    // a disposed view's refs are unobservable, but its refresh must not run.
    expect(refreshLanguages).not.toHaveBeenCalled();
  });
});
