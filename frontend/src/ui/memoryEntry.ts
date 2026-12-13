import type { MemoryFacet, PersistentMemoryItem } from "../dialogue/types";
import { icon } from "./icons";
import { wishPresentation } from "./notebookPresentation";

type Item = PersistentMemoryItem;
type Field = { key: string; label: string; value: string };

const labels = new Map([
  ["選んだもの", "選択"], ["本人が確認した理由", "理由"],
  ["比較した候補", "候補"], ["本人が確認した条件", "条件"],
]);

// Only decompose the lossless format produced by shared_decision_content.
// Older and free-form edits remain plain text, including any unfamiliar fields.
export function decisionFields(memory: Item): Field[] | null {
  const timeline = memory.timeline;
  if (timeline?.attribute !== "shared_decision" || !timeline.topic || timeline.horizon !== "episode") return null;
  const [title, ...fields] = memory.content.split("。 ");
  if (title !== "一緒に決めたこと：" + timeline.topic || !fields[0]?.startsWith("選んだもの：")) return null;
  const parts: Field[] = [];
  for (const text of fields) {
    const split = text.indexOf("：");
    const key = text.slice(0, split);
    const value = text.slice(split + 1);
    const label = labels.get(key);
    if (!label || !value.trim() || parts.some(part => part.key === key)) return null;
    parts.push({ key, label, value });
  }
  return parts;
}


function el<K extends keyof HTMLElementTagNameMap>(tag: K, text = "", className = ""): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function action(name: string, click: () => void, glyph?: Parameters<typeof icon>[0]): HTMLButtonElement {
  const button = el("button", "", glyph ? "paper-tool" : "");
  button.type = "button";
  if (glyph) {
    button.innerHTML = icon(glyph);
    button.dataset["roomHint"] = "below";
    button.setAttribute("aria-label", name);
  } else button.textContent = name;
  button.addEventListener("click", click);
  return button;
}

function link(name: string, click: () => void, glyph: Parameters<typeof icon>[0], text?: string): HTMLButtonElement {
  const button = action(name, click);
  button.className = "paper-link";
  button.innerHTML = icon(glyph);
  const body = el("span", name);
  if (text) body.append(el("span", text, "decision-detail"));
  button.append(body);
  return button;
}

function dateOf(item: Item): string {
  return item.timeline?.occurred_at ?? item.created_at;
}

function dateText(value: string, short = false): string {
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "";
  if (short) return [date.getMonth() + 1, date.getDate()].map(n => String(n).padStart(2, "0")).join(".");
  return date.toLocaleDateString("ja-JP", {
    ...(date.getFullYear() !== new Date().getFullYear() ? { year: "numeric" } as const : {}),
    month: "long", day: "numeric",
  });
}

function heading(item: Item, fields: Field[] | null): string {
  if (fields) return item.timeline?.topic + "　" + fields[0]?.value;
  if (item.automatic_evidence?.origin === "owner_hypothesis") return item.content.replace(/^未確認の傾向：/u, "");
  if (item.automatic_evidence?.origin === "owner_adaptation") {
    const wish = wishPresentation(item.content.replace(/^接し方：/u, ""));
    return wish.when + "　" + wish.text;
  }
  return item.content;
}

function annotation(item: Item): string {
  return [
    item.automatic_evidence?.origin === "owner_hypothesis" && "未確認の仮説",
    item.automatic_evidence?.origin === "owner_adaptation" && "接し方の希望",
    item.enabled === false && "利用停止中",
  ].filter(Boolean).join(" · ");
}

type View = "list" | "find" | "item" | "options" | "remove" | "source" | "edit" | "why" | "add";
interface Actions {
  add: (text: string, category: MemoryFacet) => boolean;
  update: (item: Item, text: string, enabled?: boolean) => boolean;
  remove: (item: Item) => boolean;
  refresh: () => boolean;
  references: () => void;
}
type FocusTarget = { key: string; scroll: number };
type DraftField = {
  key: string; label: string; value: string;
  selection: [number, number, "forward" | "backward" | "none"] | null;
};

function changedFields(book: HTMLElement, active: HTMLTextAreaElement | null): DraftField[] {
  return Array.from(book.querySelectorAll("textarea"))
    .filter(area => area.value !== area.defaultValue)
    .map(area => ({
      key: area.dataset["field"] ?? "",
      label: area.getAttribute("aria-label") ?? "",
      value: area.value,
      selection: area === active ? [area.selectionStart, area.selectionEnd, area.selectionDirection] : null,
    }));
}

function editNotice(message: string): string {
  if (message.startsWith("記憶が変更されています")) return "記憶が変更されています。";
  if (message.startsWith("Backendへ接続できませんでした")) return "接続できません。";
  if (message.startsWith("指定された長期記憶は見つかりません")) return "記憶が見つかりません。";
  if (message.startsWith("保存済みの記憶一覧を更新できませんでした")) return "保存後の内容を確認できません。";
  return message;
}

// A draft can cross a revision only inside the comparison editor. Its controls
// bind to the new revision and never write until an explicit confirmation.
export class MemoryPaper {
  private readonly panel: HTMLElement;
  private readonly book: HTMLElement;
  private readonly body: HTMLElement;
  private readonly dialog: HTMLDialogElement;
  private readonly cap = el("header", "", "memory-cap");
  private readonly retry: HTMLButtonElement;
  private items: readonly Item[] = [];
  private selected: Item | undefined;
  private view: View = "list";
  private query = "";
  private searching = false;
  private disabled = true;
  private composing = false;
  private lastEdited: HTMLTextAreaElement | null = null;
  private saving: { text: string; focus: HTMLElement | null } | null = null;
  private awaitingComparison = false;
  private undoCopy: DraftField[] | null = null;
  private discarded: (() => void) | null = null;
  private readonly positions = new Map<View, FocusTarget>();
  private returnToSettings: (() => void) | null = null;

  constructor(root: HTMLElement, private readonly actions: Actions, signal: AbortSignal) {
    this.dialog = root.querySelector<HTMLDialogElement>("#settings-dialog")!;
    this.body = this.dialog.querySelector<HTMLElement>(".settings-body")!;
    this.panel = this.body.querySelector<HTMLElement>("#settings-memory")!;
    this.book = this.panel.querySelector<HTMLElement>("#persistent-memory-list")!;
    this.retry = this.panel.querySelector<HTMLButtonElement>("#memory-retry")!;
    this.body.before(this.cap);
    this.panel.dataset["view"] = this.view;
    this.retry.addEventListener("click", () => {
      if (!this.composing && !this.discarded) this.actions.refresh();
    }, { signal });
    this.dialog.addEventListener("cancel", event => {
      if (!this.active() || (this.view === "list" && !this.returnToSettings)) return;
      event.preventDefault();
      if (!this.composing) this.exit(false);
    }, { capture: true, signal });
    this.dialog.addEventListener("click", event => {
      if (!this.active() || !(event.target instanceof Element)) return;
      const bounds = this.dialog.getBoundingClientRect();
      const outside = event.target === this.dialog && (event.clientX < bounds.left || event.clientX > bounds.right
        || event.clientY < bounds.top || event.clientY > bounds.bottom);
      if (!outside && !event.target.closest("#settings-close")) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      this.exit(true);
    }, { capture: true, signal });
    this.dialog.addEventListener("close", () => {
      this.returnToSettings = null;
      if (!this.saving) this.reset();
    }, { signal });
    this.book.addEventListener("compositionstart", () => { this.composing = true; }, { signal });
    this.book.addEventListener("compositionend", () => { this.composing = false; }, { signal });
    this.book.addEventListener("focusin", event => {
      if (event.target instanceof HTMLTextAreaElement) this.lastEdited = event.target;
    }, { signal });
    // A success note belongs to the action just completed. Never carry it
    // onto the next page, especially a destructive confirmation.
    this.dialog.addEventListener("click", () => {
      if (!this.active()) return;
      const notice = this.dialog.querySelector<HTMLElement>('#toast[data-type="notice"]');
      if (notice) notice.hidden = true;
    }, { capture: true, signal });
  }

  private active(): boolean {
    return this.dialog.open && this.dialog.hasAttribute("data-notebook") && !this.panel.hidden;
  }

  private reset(): void {
    this.positions.clear();
    this.selected = undefined;
    this.query = "";
    this.searching = false;
    this.discarded = null;
    this.render("list");
  }

  public fromSettings(restore: () => void): void {
    this.returnToSettings = restore;
    this.reset();
  }

  public edit(id: string): boolean {
    const item = this.items.find(value => value.id === id);
    if (!item) return false;
    this.selected = item;
    this.render(item.lineage?.length ? "item" : "edit");
    return true;
  }

  public setDisabled(disabled: boolean): void {
    this.disabled = disabled;
    this.retry.disabled = disabled || !!this.discarded;
    // "残す" cannot undo a DELETE that has already left the browser.
    for (const button of this.book.querySelectorAll("button")) {
      button.disabled = this.saving !== null || button.hasAttribute("data-write") &&
        (disabled || this.awaitingComparison || (button.type === "submit" && !this.dirty()));
    }
    this.book.querySelectorAll<HTMLTextAreaElement>("textarea").forEach(textarea => {
      textarea.readOnly = this.saving !== null;
    });
    const category = this.book.querySelector<HTMLSelectElement>("select");
    if (category) category.disabled = this.saving !== null;
  }

  private write(text: string, request: () => boolean): void {
    if (this.saving || this.disabled || this.composing || this.awaitingComparison) return;
    this.saving = { text, focus: this.lastEdited ?? this.book.querySelector("button:focus") };
    if (!request()) {
      this.saving = null;
      this.error("まだ保存できません。少し待ってからお試しください。");
    }
  }

  public done(): void {
    const focus = this.saving?.focus;
    this.saving = null;
    this.setDisabled(this.disabled);
    if (focus?.isConnected && this.active()) queueMicrotask(() => {
      if (focus.isConnected && this.active()) focus.focus({ preventScroll: this.awaitingComparison });
    });
  }

  private compareRequired(required: boolean): void {
    this.awaitingComparison = required;
    this.retry.textContent = required ? "変更を見比べる" : "記憶を再読込";
    this.retry.toggleAttribute("data-compare", required);
    if (required) {
      const previous = this.book.querySelector<HTMLElement>(".paper-current");
      if (previous) previous.hidden = true;
      const copy = this.book.querySelector<HTMLButtonElement>(".paper-copy");
      if (copy) copy.hidden = true;
    }
  }

  public error(message: string | null): void {
    // A failed save may be a stale revision or an interrupted acknowledgement.
    // Never re-submit either draft until the server snapshot is known.
    if (message && this.selected && this.dirty()) this.compareRequired(true);
    this.retry.hidden = !message && !this.awaitingComparison;
    if (message && this.active()) {
      this.body.scrollTop = 0;
      const error = this.panel.querySelector<HTMLElement>("#memory-operation-error")!;
      error.textContent = this.awaitingComparison ? editNotice(message) + "下書きは残っています。" : message;
      if (this.awaitingComparison && !message.startsWith("記憶が変更されています")) {
        this.retry.textContent = "現在の記憶を確認";
      }
      error.hidden = false;
    }
  }

  public update(items: readonly Item[]): void {
    this.items = items;
    const comparing = this.awaitingComparison;
    if (comparing) {
      this.compareRequired(false);
      this.retry.hidden = true;
      this.panel.querySelector<HTMLElement>("#memory-operation-error")!.hidden = true;
    }
    const current = this.selected;
    if (this.view === "add") {
      if (this.saving) {
        const added = items.find(item => item.content === this.saving?.text);
        if (added) {
          this.saving = null;
          this.reset();
          this.focusRow(added.id);
        }
      }
      return;
    }
    if (this.view === "list" || this.view === "find") {
      const focusId = this.book.querySelector<HTMLElement>("[data-memory-id]:focus")?.dataset["memoryId"];
      if (this.view === "find") this.rows();
      else this.render("list");
      if (focusId) this.focusRow(focusId);
      return;
    }
    if (!current) return;
    const next = items.find(item => item.id === current.id);
    if (!comparing && next && next.revision === current.revision && next.content === current.content
      && next.enabled === current.enabled) return;

    // Snapshot and version belong together, including while confirming deletion.
    const draft = this.undoCopy ?? changedFields(this.book, this.lastEdited);
    const accepted = next && this.saving?.text === next.content;
    this.saving = null;
    this.discarded = null;
    this.selected = next;
    if (draft.length && !accepted && next && !next.lineage?.length && next.revision !== undefined
      && (this.view === "edit" || this.view === "why")) {
      // Rebase only the fields the owner actually changed. Never silently
      // overwrite another editor's choice / conditions, or remap by position.
      const fields = decisionFields(next);
      const keys = fields?.map(field => field.key) ?? [""];
      if (draft.every(field => keys.includes(field.key)) && current.timeline?.topic === next.timeline?.topic) {
        this.render(this.view, undefined, draft);
        return;
      }
    }
    if (next) {
      const origin = this.view === "why" ? "why" : this.view === "edit" ? "edit" : "options";
      this.render("item", origin);
    } else {
      this.render(this.searching ? "find" : "list");
      if (this.active() && !this.searching) this.cap.querySelector<HTMLButtonElement>("button[data-key='add']")?.focus();
    }
    if (draft.length && !accepted) {
      // Deleted memory or incompatible shape: allow copying out, never saving.
      const recovery = el("details", "", "memory-draft-recovery");
      recovery.open = true;
      recovery.append(el("summary", next ? "下書き（未保存）" : "削除済みの記憶の下書き"));
      for (const { label, value: content } of draft) {
        if (label && label !== "記憶の内容") recovery.append(el("span", label, "paper-note"));
        recovery.append(el("p", content || "（空欄）", "memory-prose"));
      }
      if (next) this.book.append(recovery);
      else this.book.prepend(recovery);
      recovery.querySelector("summary")?.focus();
    }
  }

  private dirty(): boolean {
    return Array.from(this.book.querySelectorAll("textarea")).some(area => area.value !== area.defaultValue);
  }

  private exit(close: boolean): void {
    if (this.saving || this.composing) return;
    if (this.discarded) {
      this.discarded();
      return;
    }
    if (this.dirty() || this.undoCopy) {
      this.askDiscard(close);
      return;
    }
    if (close) this.dialog.close();
    else this.back();
  }

  private askDiscard(close: boolean): void {
    const old = this.book.firstElementChild as HTMLElement;
    const input = this.lastEdited ?? old.querySelector("textarea");
    const header = Array.from(this.cap.childNodes);
    const scroll = this.body.scrollTop;
    old.hidden = true;
    this.panel.dataset["view"] = "discard";
    this.cap.replaceChildren(el("h3", "変更を破棄しますか？"));
    const panel = el("section");
    const buttons = el("div", "", "paper-actions");
    this.discarded = () => {
      this.discarded = null;
      panel.remove();
      old.hidden = false;
      this.panel.dataset["view"] = this.view;
      this.cap.replaceChildren(...header);
      this.setDisabled(this.disabled);
      this.body.scrollTop = scroll;
      if (input instanceof HTMLElement) input.focus({ preventScroll: true });
    };
    const resume = action("編集を続ける", this.discarded);
    const drop = action("破棄", () => {
      this.discarded = null;
      if (close) this.dialog.close();
      else this.back();
    });
    drop.className = "paper-danger";
    buttons.append(resume, drop);
    const changes = this.undoCopy ?? changedFields(old, input);
    for (const area of changes) panel.append(el("p", area.value || "（空欄）", "paper-lead"));
    panel.append(buttons);
    this.book.append(panel);
    this.retry.disabled = true;
    resume.focus();
  }

  private back(): void {
    switch (this.view) {
      case "list": this.returnToSettings?.(); return;
      case "find":
        this.searching = false;
        this.query = "";
        this.render("list", "find");
        return;
      case "remove": this.render("options", "remove"); return;
      case "item":
      case "add": {
        const key = this.view === "add" ? "add" : this.selected?.id;
        this.selected = undefined;
        this.render(this.searching ? "find" : "list", key);
        return;
      }
      default: this.render("item", this.view);
    }
  }

  private focusRow(key: string): void {
    const target = [this.cap, this.book].flatMap(host => Array.from(
      host.querySelectorAll<HTMLElement>("[data-key], [data-memory-id]"),
    )).find(node => node.dataset["key"] === key || node.dataset["memoryId"] === key);
    if (this.active() && target) target.focus();
  }

  private rows(): void {
    const container = this.book.querySelector<HTMLElement>(".paper-list")!;
    const terms = this.query.normalize("NFKC").trim().toLocaleLowerCase().split(/\s+/u);
    const matches = this.items.filter(item => {
      const date = dateOf(item);
      const text = [item.content, dateText(date, true), dateText(date), date.slice(0, 10), annotation(item)]
        .join(" ").normalize("NFKC").toLocaleLowerCase();
      return terms.every(term => text.includes(term));
    });
    container.replaceChildren();
    if (!matches.length) {
      container.append(el("p", this.items.length ? "該当する記憶はありません。" : "まだ覚えていることはありません。", "paper-note"));
    }
    let lastDay = "";
    for (const item of matches) {
      const button = action("", () => {
        this.positions.set(this.view, { key: item.id, scroll: this.body.scrollTop });
        this.selected = item;
        this.render("item");
      });
      button.className = "paper-record";
      button.dataset["memoryId"] = item.id;
      const date = dateOf(item);
      const time = el("time", dateText(date, true));
      time.dateTime = date;
      const day = dateText(date);
      time.setAttribute("aria-label", day);
      if (day && day === lastDay) time.className = "paper-repeat";
      lastDay = day;
      const lead = el("span");
      const note = annotation(item);
      if (note) lead.append(el("small", note));
      lead.append(el("span", heading(item, decisionFields(item))));
      button.append(time, lead);
      container.append(button);
    }
  }

  private render(view: View, focusKey?: string, draft?: DraftField[]): void {
    if (this.awaitingComparison && view !== this.view) {
      this.compareRequired(false);
      this.panel.querySelector<HTMLElement>("#memory-operation-error")!.hidden = true;
      this.retry.hidden = true;
    }
    this.view = view;
    this.panel.dataset["view"] = view;
    this.composing = false;
    this.lastEdited = null;
    this.cap.replaceChildren();
    this.book.replaceChildren();
    const item = this.selected;
    this.undoCopy = null;
    const fields = item && decisionFields(item);
    const reason = fields?.find(field => field.key === "本人が確認した理由");
    const title = {
      item: "記憶", source: "覚えたきっかけ", edit: "記憶", why: "選んだ理由", options: "記憶",
      list: "記憶", find: "記憶を探す", add: "記憶を追加", remove: "この記憶を削除しますか？",
    }[view];
    if (view !== "remove" && (view !== "list" || this.returnToSettings)) {
      this.cap.append(action("戻る", () => this.exit(false), "back"));
    }
    if (view !== "list") this.cap.append(el("h3", title));
    const tool = (next: View, label: string, glyph: Parameters<typeof icon>[0]): void => {
      const button = action(label, () => this.render(next), glyph);
      button.dataset["key"] = next;
      this.cap.append(button);
    };
    if (view === "list" || view === "find") {
      const list = el("div", "", "paper-list");
      if (view === "find") {
        this.searching = true;
        const input = el("input");
        input.type = "search";
        input.value = this.query;
        input.placeholder = "キーワード・日付";
        input.setAttribute("aria-label", "記憶を検索");
        input.addEventListener("input", () => {
          this.query = input.value;
          this.rows();
        });
        this.book.append(input);
      } else if (this.items.length) tool("find", "記憶を探す", "search");
      tool("add", "記憶を追加", "plus");
      this.book.append(list);
      this.rows();
    } else if (view === "add") {
      const template = this.panel.querySelector<HTMLTemplateElement>("#memory-add-template")!;
      this.book.append(template.content.cloneNode(true));
      const form = this.book.querySelector("form")!;
      this.bindEditor(form, () => {
        const text = form.querySelector("textarea")!.value.trim();
        const category = form.querySelector("select")!.value as MemoryFacet;
        if (!text) return "内容を入力してください。";
        this.write(text, () => this.actions.add(text, category));
        return "";
      });
    } else if (item) {
      const sheet = el("article");
      this.book.append(sheet);
      sheet.dataset["memoryId"] = item.id;
      const subject = (): HTMLElement => el("p", heading(item, fields ?? null), "paper-lead");
      const evidence = item.automatic_evidence;
      sheet.toggleAttribute("data-receipt", Boolean(evidence?.signals.length));
      const detail = (title: string, name: View, glyph: Parameters<typeof icon>[0], value?: string): HTMLButtonElement => {
        const button = link(title, () => this.render(name), glyph, value);
        button.dataset["key"] = name;
        sheet.append(button);
        return button;
      };
      if (view === "source") {
        for (const signal of evidence?.signals ?? []) {
          sheet.append(el("time", dateText(signal.recorded_at)), el("blockquote", signal.quote, "paper-lead"));
        }
      } else if (view === "remove") {
        const buttons = el("div", "", "paper-actions");
        const remove = action("削除する", () => this.write("", () => this.actions.remove(item)));
        remove.dataset["write"] = "";
        remove.className = "paper-danger";
        buttons.append(action("残す", () => this.render("item", "options")), remove);
        sheet.append(subject(), el("p", "削除すると元に戻せません。", "paper-note"), buttons);
      } else if (view === "options") {
        sheet.append(subject());
        if (item.enabled !== undefined && item.revision !== undefined) {
          const toggle = link(item.enabled ? "利用停止" : "利用を再開", () => {
            this.write(item.content, () => this.actions.update(item, item.content, !item.enabled));
          }, item.enabled ? "pause" : "play");
          toggle.dataset["write"] = "";
          sheet.append(toggle);
        }
        detail("この記憶を削除", "remove", "trash").classList.add("paper-delete");
      } else {
        const label = [dateText(dateOf(item)), fields && item.timeline?.occurred_at && "一緒に選んだ日", annotation(item)]
          .filter(Boolean).join("　");
        if (!draft) sheet.append(el("time", label));
        if (view === "edit" || view === "why") {
          const form = el("form", "", "paper-editor");
          sheet.append(form);
          if (view === "why" && !draft) form.append(el("p", heading(item, fields ?? null), "paper-note"));
          const editors = fields ?? [{ key: "", label: "記憶の内容", value: item.content }];
          const inputs = editors.map(field => {
            if (view === "why" && field !== reason) return null;
            const area = el("textarea");
            area.value = area.defaultValue = field.value;
            area.rows = 2;
            area.required = true;
            area.dataset["field"] = field.key;
            area.maxLength = 500;
            area.setAttribute("aria-label", field.label);
            if (fields && view !== "why") {
              const label = el("label", "", "paper-field");
              label.append(el("span", field.label, "paper-note"), area);
              form.append(label);
            } else form.append(area);
            return area;
          });
          if (draft) this.compare(sheet, form, item, fields ?? null, draft);
          if (evidence?.origin === "owner_adaptation") {
            form.append(el("p", "変更すると通常の記憶になります。接し方を変えるには、会話で希望を伝えてください。", "paper-note"));
          } else if (evidence?.origin === "owner_hypothesis") {
            form.append(el("p", "変更すると、推測ではなくあなたが入力した記憶になります。", "paper-note"));
          }
          if (evidence?.signals.length) {
            form.append(el("p", "訂正すると、元の発言はこの記憶から外れます。", "paper-note"));
          }
          this.bindEditor(form, () => {
            const values = editors.map((field, index) => inputs[index]?.value.trim() ?? field.value);
            const invalid = values.findIndex(value => !value || fields && value.includes("。 "));
            if (invalid >= 0) {
              inputs[invalid]?.focus();
              return "空欄や句点の直後の半角スペースを確認してください。";
            }
            const text = fields ? ["一緒に決めたこと：" + item.timeline?.topic,
              ...editors.map((field, index) => field.key + "：" + values[index])].join("。 ") : values[0]!;
            if (text.length > 500) return "記憶全体を500文字以内にしてください。";
            if (text === item.content) this.back();
            else this.write(text, () => this.actions.update(item, text));
            return "";
          }, draft ? item.enabled === false ? "停止したまま保存" : "この文で保存" : "保存");
        } else {
          sheet.append(subject());
          if (!item.lineage?.length) tool("edit", "編集", "edit");
          else sheet.append(el("p", "内容を直すには、元の記憶からまとめ直してください。", "paper-note"));
          tool("options", "その他の操作", "more");
          if (!item.lineage?.length && item.revision !== undefined) {
            const dates = link("日付と条件", () => {
              this.dialog.dispatchEvent(new CustomEvent("edit-dates", {detail: item.id}));
            }, "history");
            dates.dataset["datesFor"] = item.id;
            sheet.append(dates);
          }
          if (reason && !item.lineage?.length) detail("選んだ理由", "why", "edit", reason.value);
          for (const field of fields?.slice(1) ?? []) {
            if (field !== reason || item.lineage?.length) sheet.append(el("p", field.label + "：" + field.value, "paper-note"));
          }
          if (evidence?.signals.length) detail("覚えたきっかけ", "source", "history");
          const reference = el("p", "", "paper-note");
          reference.dataset["memoryReference"] = item.id;
          reference.hidden = true;
          sheet.append(reference);
          this.actions.references();
        }
      }
    }
    this.setDisabled(this.disabled);
    if (!this.active()) return;
    const previous = this.positions.get(view);
    this.body.scrollTop = focusKey && previous?.key === focusKey ? previous.scroll : 0;
    if (focusKey) {
      this.focusRow(focusKey);
      if (this.book.contains(document.activeElement) || this.cap.contains(document.activeElement)) return;
    }
    if (view === "list") {
      if (focusKey) this.cap.querySelector("button")?.focus();
      return;
    }
    const focus = this.lastEdited ?? this.book.querySelector<HTMLElement>("input, textarea")
      ?? (view === "remove" ? this.book.querySelector("button") : this.cap.querySelector("h3"));
    if (focus) {
      if (focus.tagName === "H3") focus.tabIndex = -1;
      focus.focus({ preventScroll: true });
    }
  }

  private compare(
    sheet: HTMLElement, form: HTMLFormElement, item: Item, fields: Field[] | null, draft: DraftField[],
  ): void {
    // The dialog fits its content. Don't recenter both texts when playback
    // finishes or is stopped halfway through a comparison.
    const stops = this.book.closest("dialog")?.querySelector<HTMLElement>(".panel-stops");
    if (stops) {
      stops.style.removeProperty("--comparison-controls");
      stops.style.setProperty("--comparison-controls", stops.offsetHeight + "px");
    }
    const current = el("section", "", "paper-current");
    current.append(el("h4", item.enabled === false ? "現在の記憶　·　利用停止中" : "現在の記憶"));
    current.append(el("p", fields ? heading(item, fields) : item.content, "paper-lead"));
    for (const field of fields?.slice(1) ?? []) {
      current.append(el("p", field.label + "：" + field.value, "paper-note"));
    }
    sheet.prepend(current);

    const areas = Array.from(form.querySelectorAll("textarea"));
    const restore = (values: DraftField[]): void => {
      for (const area of areas) {
        const saved = values.find(field => field.key === area.dataset["field"]);
        area.value = saved?.value ?? area.defaultValue;
        if (saved?.selection) {
          this.lastEdited = area;
          area.setSelectionRange(...saved.selection);
        }
      }
    };
    restore(draft);
    const line = el("div", "", "paper-draft-head");
    const title = el("h4", "下書き");
    title.id = "draft-title";
    for (const area of areas) area.setAttribute("aria-describedby", title.id);
    const same = el("span", "現在の文と同じです", "paper-note");
    const copy = action("現在の文を使う", () => {
      if (this.composing || this.saving || this.awaitingComparison) return;
      if (this.undoCopy) {
        restore(this.undoCopy);
        this.undoCopy = null;
      } else {
        this.undoCopy = changedFields(form, this.lastEdited);
        restore([]);
      }
      const input = this.lastEdited ?? areas[0];
      input?.focus();
      if (this.undoCopy) input?.select();
      sync();
      this.setDisabled(this.disabled);
      form.querySelector(".paper-invalid")!.textContent = "";
    });
    const sync = (): void => {
      copy.textContent = this.undoCopy ? "下書きに戻す" : "現在の文を使う";
      copy.hidden = this.awaitingComparison || !(this.undoCopy || this.dirty());
      same.hidden = this.awaitingComparison || !copy.hidden;
    };
    copy.className = "paper-copy";
    form.addEventListener("input", () => {
      this.undoCopy = null;
      sync();
    });
    line.append(title, copy, same);
    form.prepend(line);
    sync();
  }

  private bindEditor(form: HTMLFormElement, submit: () => string, saveLabel = "保存"): void {
    const buttons = el("div", "", "paper-actions");
    const save = form.querySelector<HTMLButtonElement>('button[type="submit"]') ?? el("button", saveLabel);
    save.type = "submit";
    save.dataset["write"] = "";
    save.className = "paper-primary";
    buttons.append(action("やめる", () => this.exit(false)), save);
    const error = el("p", "", "paper-invalid");
    error.setAttribute("role", "alert");
    form.append(error, buttons);
    form.addEventListener("input", () => {
      error.textContent = "";
      this.setDisabled(this.disabled);
    });
    form.addEventListener("submit", event => {
      event.preventDefault();
      if (!this.composing && !this.disabled && !this.saving && this.dirty()) error.textContent = submit();
    });
  }
}
