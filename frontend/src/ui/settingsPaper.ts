import { bindMemoryMode } from "./MemoryMode";
import { bindPermissions } from "./permissionPaper";

interface Place {
  page: string;
  deferVoices?: boolean;
  leaf?: HTMLElement;
  from?: HTMLElement;
  scroll: number;
  book?: boolean;
}

const sections = [
  "#settings-character .advanced-content > details", "#settings-connection > details",
  "#memory-organize", "#longitudinal-memory > details",
  "#policy-learning", "#personalization-manual", "#experience-reflection-panel",
  "#manual-behavior-panel", "#behavior-reflection-panel", "#voice-tools", "#voice-tuning",
].join(",");

// Routes own visibility and focus, never the value of a preference. We retain
// the mounted fieldsets, controller subscriptions, selection and form drafts.
export function bindSettingsPaper(root: HTMLElement, signal: AbortSignal, loadVoices: () => void, dismissRemoval: () => void) {
  const get = <T extends HTMLElement = HTMLElement>(selector: string) => root.querySelector<T>(selector)!;
  const dialog = get<HTMLDialogElement>("#settings-dialog");
  const body = get(".settings-body");
  const layout = get(".settings-layout");
  const header = get("#paper-title");
  const back = get("#settings-back");
  const tabs = [...dialog.querySelectorAll<HTMLButtonElement>("[data-settings-tab]")];
  const notebook = () => dialog.hasAttribute("data-notebook");
  const refresh = bindPermissions(root, signal);
  bindMemoryMode(root, signal);
  const trail: Place[] = [];
  let place: Place = { page: "home", scroll: 0 };
  let lastTab = "voice";
  const well = () => place.page === "home" ? layout : body;

  const display = (next: Place, returning = false) => {
    const { page, leaf } = next;
    const previous = place;
    place = next;
    if (previous.page === "memory" && (page !== "memory" || previous.leaf !== leaf)) dismissRemoval();
    if (next.book) dialog.setAttribute("data-notebook", "");
    else if (page !== "memory" && page !== "personalization") dialog.removeAttribute("data-notebook");
    if (notebook()) dialog.removeAttribute("aria-labelledby");
    else dialog.setAttribute("aria-labelledby", "settings-title");
    dialog.setAttribute("aria-label", notebook() ? "記憶と接し方" : "設定");
    dialog.dataset["settingsView"] = page;
    dialog.toggleAttribute("data-tuning", leaf?.id === "voice-tuning");
    back.hidden = page === "home" || notebook();
    back.setAttribute("aria-label", !trail.length || trail.at(-1)?.page === "home" ? "設定一覧に戻る" : "戻る");
    const current = tabs.find(tab => tab.dataset["settingsTab"] === page);
    if (current) lastTab = page;
    for (const tab of tabs) {
      const selected = tab === current;
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected || page === "home" && tab.dataset["settingsTab"] === lastTab ? 0 : -1;
      get("#" + tab.getAttribute("aria-controls")).hidden = !selected;
    }
    get("#settings-privacy").hidden = page !== "privacy";
    for (const node of body.querySelectorAll<HTMLElement>("[data-paper-view]")) node.hidden = node !== leaf;
    for (const node of body.querySelectorAll("[data-paper-path],[data-paper-active]")) {
      node.removeAttribute("data-paper-path");
      node.removeAttribute("data-paper-active");
    }
    for (const details of body.querySelectorAll<HTMLDetailsElement>(sections)) {
      const open = !!leaf && details.contains(leaf);
      if (details.open !== open) details.open = open;
    }
    if (leaf) {
      leaf.setAttribute("data-paper-active", "");
      for (let p = leaf.parentElement; p && p !== body; p = p.parentElement) p.setAttribute("data-paper-path", "");
    }
    const summary = leaf?.querySelector("summary");
    header.textContent = leaf?.dataset["heading"] ?? summary?.firstChild?.textContent?.trim()
      ?? (page === "privacy" ? "外部送信" : current?.getAttribute("aria-label") ?? "");
    // Opening input diagnostics must never probe the unrelated playback engine.
    if (page === "voice" && !leaf && (!returning || next.deferVoices)) {
      delete next.deferVoices;
      loadVoices();
    }
    refresh();
    well().scrollTop = next.scroll;
    if (returning && next.book) {
      const target = dialog.querySelector<HTMLElement>("[data-dates-for]") ?? dialog.querySelector<HTMLElement>(".memory-cap button");
      target?.focus({preventScroll:true});
    } else if (returning && next.from?.getClientRects().length) {
      next.from.focus({ preventScroll: true });
      next.from.scrollIntoView({ block: "nearest" });
    } else if (dialog.open && !notebook()) {
      (leaf ? header : page === "home" ? get("#settings-close") : get("#settings-" + page)).focus({ preventScroll: true });
    }
  };

  const reset = (page: string) => {
    trail.length = 0;
    if (page === "voice-input") {
      trail.push({ page: "voice", scroll: 0, from: get("#voice-tools > summary"), deferVoices: true });
      display({ page: "voice", leaf: get("#voice-tools"), scroll: 0 });
    } else display({ page, scroll: 0 });
  };
  const push = (from: HTMLElement, page: string, leaf?: HTMLElement) => {
    const previous = trail.findIndex(entry => entry.page === page && entry.leaf === leaf);
    if (previous >= 0) {
      const [existing] = trail.splice(previous);
      display(existing!, true);
      return;
    }
    trail.push({ ...place, scroll: well().scrollTop, from });
    display(leaf ? { page, leaf, scroll: 0 } : { page, scroll: 0 });
  };
  dialog.addEventListener("edit-dates", event => {
    if (!(event instanceof CustomEvent) || !notebook() || place.page !== "memory") return;
    trail.push({ ...place, book:true, scroll:body.scrollTop });
    dialog.removeAttribute("data-notebook");
    const leaf = get("#memory-dates");
    display({page:"memory",leaf,scroll:0});
    leaf.dispatchEvent(new CustomEvent("dates-open", {detail:event.detail}));
  }, {signal});
  back.addEventListener("pointerleave", () => back.removeAttribute("data-returned"), { signal });
  back.addEventListener("click", () => {
    back.toggleAttribute("data-returned", back.matches(":hover"));
    display(trail.pop() ?? { page: "home", scroll: 0, from: get("#settings-tab-" + lastTab) }, true);
  }, { signal });
  dialog.addEventListener("click", event => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    const button = target.closest<HTMLElement>("[data-paper-go]");
    const go = button?.dataset["paperGo"];
    if (button && go) {
      const leaf = body.querySelector<HTMLElement>(`[data-paper-view="${go}"]`);
      if (leaf) push(button, leaf.closest("#settings-memory") ? "memory" : "purpose", leaf);
      else if (go === "reflection-options") push(button, "personalization", get("#experience-reflection-panel"));
      else push(button, go);
      return;
    }
    const summary = target.closest("summary");
    const details = summary?.parentElement;
    if (summary && details?.matches(sections) && !notebook()) {
      event.preventDefault();
      if (summary.getAttribute("aria-disabled") === "true") return;
      push(summary, place.page, details);
      if (details.id === "memory-dates") details.dispatchEvent(new Event("dates-open"));
    }
  }, { signal });
  dialog.addEventListener("paper-evidence", () => {
    if (!dialog.open || place.page !== "personalization" || place.leaf?.id !== "manual-behavior-panel") return;
    const from = document.activeElement instanceof HTMLElement ? document.activeElement : header;
    push(from, "personalization", get("#behavior-reflection-panel"));
  }, { signal });
  const transfers = get("#settings-transfers");
  transfers.addEventListener("click", () => push(transfers, "privacy"), { signal });
  for (const tab of tabs) {
    const summary = tab.querySelector("small[id]");
    if (summary) tab.setAttribute("aria-describedby", summary.id);
    tab.addEventListener("click", () => {
      const name = tab.dataset["settingsTab"]!;
      if (notebook()) reset(name);
      else push(tab, name);
    }, { signal });
    tab.addEventListener("keydown", event => {
      const available = tabs.filter(item => item.getClientRects().length);
      const index = available.indexOf(tab);
      const count = available.length;
      const next = event.key === "ArrowRight" || event.key === "ArrowDown" ? (index + 1) % count
        : event.key === "ArrowLeft" || event.key === "ArrowUp" ? (index + count - 1) % count
        : event.key === "Home" ? 0 : event.key === "End" ? count - 1 : null;
      if (next === null || index < 0) return;
      event.preventDefault();
      const row = available[next]!;
      if (notebook()) reset(row.dataset["settingsTab"]!);
      else for (const item of tabs) item.tabIndex = item === row ? 0 : -1;
      row.focus();
    }, { signal });
  }
  dialog.addEventListener("change", refresh, { signal });
  return reset;
}
