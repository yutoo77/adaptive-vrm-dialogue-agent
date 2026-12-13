import {
  acceptsPeriod, changed, checkDraft, displayValue, draftOf, editable, isDate, isPeriod,
  keys, kinds, labels, localTime, payload, rebase,
  type DateField, type Entry, type PageDraft,
} from "./memoryDates";
import { icon } from "./icons";
import "./memoryDates.css";

const caption = (key: keyof PageDraft) => key === "horizon" ? "種類" : key === "content" ? "内容" : labels[key];
function line(key: keyof PageDraft, draft: PageDraft) {
  return key === "horizon" ? kinds[draft.horizon] : key === "content" ? draft.content : displayValue(key, draft[key]) || "なし";
}
function node<K extends keyof HTMLElementTagNameMap>(tag: K, text = "", name = "") {
  const n = document.createElement(tag);
  n.className = name;
  n.textContent = text;
  return n;
}
function button(label: string, onClick: () => void, name = "") {
  const b = node("button", label, name);
  b.type = "button";
  b.addEventListener("click", onClick);
  return b;
}

// The draft is scoped to one open paper. Server revisions never follow a
// selection implicitly: the user must compare a changed record before saving.
export class MemoryDatePaper {
  private readonly dialog: HTMLDialogElement;
  private items: readonly Entry[] = [];
  private row?: Entry | undefined;
  private original = draftOf();
  private draft = draftOf();
  private readonly picker = node("div", "", "date-picker");
  private readonly edit = node("div", "", "date-edit");
  private readonly current = node("div", "", "date-current");
  private readonly sentence = node("textarea");
  private readonly fields = node("div", "", "date-conditions");
  private readonly impact = node("p", "", "date-impact");
  private readonly notice = node("p", "", "date-status");
  private readonly save = button("記憶を保存", () => void this.submit(), "paper-primary");
  private readonly discard = node("div", "", "date-confirm");
  private readonly select = node("select");
  private readonly refresh = button("現在の記憶を確認", () => this.reload(), "date-again");
  private direct = false;
  private saving = false;
  private busy = false;
  private pending = false;
  private comparing = false;
  private lost = false;
  private composing = false;
  private waiting = false;
  private activeInput: HTMLInputElement | null = null;
  private resume: HTMLElement | null = null;

  constructor(
    private readonly page: HTMLDetailsElement,
    private readonly write: (body: ReturnType<typeof payload>, row?: Entry) => Promise<{ item: Entry; created: boolean }>,
    private readonly reloadList: () => void, signal: AbortSignal,
  ) {
    this.dialog = page.closest("dialog")!;
    this.sentence.setAttribute("aria-label", "内容");
    this.sentence.maxLength = 500;
    this.sentence.rows = 2;
    this.sentence.placeholder = "覚えておく一文";
    this.sentence.addEventListener("input", () => {
      this.draft.content = this.sentence.value;
      if (!this.pending) this.notice.textContent = "";
      this.sync();
    });
    this.select.setAttribute("aria-label", "種類");
    for (const [value, label] of Object.entries(kinds)) this.select.add(new Option(label, value));
    this.select.addEventListener("change", () => {
      if (this.activeInput && !this.activeInput.reportValidity()) {
        this.select.value = this.draft.horizon;
        return;
      }
      this.draft.horizon = this.select.value as PageDraft["horizon"];
      if (!this.pending) this.notice.textContent = "";
      this.options();
    });
    const kind = node("label","種類","date-kind");
    kind.append(this.select);
    const foot = node("div", "", "date-foot");
    this.save.dataset["timelineSave"] = "";
    foot.append(this.save);
    this.notice.setAttribute("role", "status");
    this.edit.append(this.current, this.sentence, kind, this.fields, this.impact, foot);
    page.append(this.picker, this.notice, this.refresh, this.edit, this.discard);
    page.addEventListener("compositionstart", () => { this.composing = true; });
    page.addEventListener("compositionend", () => { this.composing = false; });
    page.addEventListener("dates-open", event => {
      const id = (event as CustomEvent<string>).detail;
      this.direct = Boolean(id);
      const row = id && this.items.find(item => item.id === id);
      if (row && editable(row)) this.start(row);
      else this.showList();
    });
    const leave = (e: Event) => {
      if (!page.hasAttribute("data-paper-active") || !this.dialog.open) return;
      const exit = e.type === "cancel" || e.target === this.dialog || (e.target instanceof Element && e.target.closest("#settings-close"));
      const back = e.target instanceof Element && e.target.closest("#settings-back");
      if (!exit && !back) return;
      if (e.type === "click" && e.target === this.dialog) {
        const {left,right,top,bottom} = this.dialog.getBoundingClientRect();
        const {clientX:x,clientY:y} = e as MouseEvent;
        if (x >= left && x <= right && y >= top && y <= bottom) return;
      }
      if (this.edit.hidden && this.discard.hidden) return;
      if (!this.composing && !this.saving && this.discard.hidden && !this.dirty() && (exit || this.direct)) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      if (this.composing || this.saving) return;
      if (!this.discard.hidden) this.resumeEdit();
      else if (!this.dirty()) {
        const id = this.row?.id;
        this.showList();
        const previous = Array.from(this.picker.querySelectorAll("button")).find(b => b.dataset["record"] === id);
        (previous ?? this.picker.querySelector("button"))?.focus();
      }
      else this.confirmDiscard(Boolean(exit));
    };
    this.dialog.addEventListener("cancel", leave, {capture:true,signal});
    this.dialog.addEventListener("click", leave, {capture:true,signal});
    this.dialog.addEventListener("close", () => this.showList(), {signal});
    this.showList();
  }

  update(items: readonly Entry[]) {
    this.items = items;
    if (!this.picker.hidden) this.rows();
    if (this.saving || this.lost || !this.row || (!this.discard.hidden && !this.waiting)) return;
    const next = items.find(item => item.id === this.row!.id);
    if (this.waiting) {
      this.waiting = false;
      if (!next || !editable(next)) {
        this.lost = true;
        this.current.replaceChildren(node("p", "元の記憶は削除されたか、編集できなくなりました。下書きは保存されません。"));
        this.notice.textContent = "";
        this.sync();
      } else this.compare(next);
    } else if (next?.revision !== this.row.revision) {
      this.requireReview("別の操作で記憶が変わりました。下書きは残っています。");
    }
  }

  setBusy(busy: boolean) {
    this.busy = busy;
    if (!busy && this.waiting) {
      this.waiting = false;
      this.notice.textContent = "確認できません。接続後にもう一度お試しください。";
    }
    this.sync();
  }

  private showList() {
    this.row = undefined;
    this.pending = this.comparing = this.lost = this.waiting = this.composing = false;
    this.activeInput = null;
    this.edit.hidden = this.discard.hidden = this.refresh.hidden = true;
    this.notice.textContent = "";
    this.notice.hidden = false;
    this.picker.hidden = false;
    this.current.replaceChildren();
    this.fields.replaceChildren();
    this.sentence.value = "";
    this.draft = this.original = draftOf();
    this.rows();
  }

  private rows() {
    const list = this.items.filter(editable);
    this.picker.replaceChildren();
    if (!list.length) this.picker.append(node("p", this.items.length ? "日付を直せる記憶はありません。" : "まだ記憶がありません。"));
    for (const item of list) {
      const row = button("", () => this.start(item), "date-record");
      const text = node("span", item.content);
      row.dataset["record"] = item.id;
      row.append(text);
      if (item.enabled === false) text.append(node("small", "利用停止中"));
      row.insertAdjacentHTML("beforeend", icon("next"));
      this.picker.append(row);
    }
    const add = button("新しく覚える", () => this.start(), "date-new");
    add.insertAdjacentHTML("afterbegin", icon("plus"));
    this.picker.prepend(add);
  }

  private start(item?: Entry) {
    this.row = item;
    this.original = draftOf(item);
    this.draft = { ...this.original };
    this.picker.hidden = this.discard.hidden = true;
    this.edit.hidden = false;
    this.notice.textContent = "";
    this.pending = this.comparing = this.lost = this.waiting = false;
    this.current.replaceChildren();
    this.sentence.value = this.draft.content;
    this.select.value = this.draft.horizon;
    this.options();
    this.dialog.querySelector(".settings-body")!.scrollTop = 0;
    if (!item) this.sentence.focus();
    else this.dialog.querySelector<HTMLElement>("#paper-title")!.focus({preventScroll:true});
  }

  private dirty() {
    return !!changed(this.original, this.draft).length || (this.activeInput && !this.activeInput.validity.valid);
  }

  private confirmDiscard(exit: boolean) {
    this.resume = this.page.querySelector<HTMLElement>(":focus");
    this.edit.hidden = this.notice.hidden = this.refresh.hidden = true;
    const keep = button("編集を続ける", () => this.resumeEdit());
    this.discard.replaceChildren(node("p", "下書きを破棄しますか？"), keep, button("破棄", () => {
      this.notice.hidden = false;
      this.showList();
      if (exit) this.dialog.close();
      else if (this.direct) this.dialog.querySelector<HTMLButtonElement>("#settings-back")!.click();
      else this.picker.querySelector("button")?.focus();
    }, "date-remove"));
    this.discard.hidden = false;
    keep.focus();
  }

  private resumeEdit() {
    this.discard.hidden = true;
    this.edit.hidden = this.notice.hidden = false;
    this.update(this.items);
    this.sync();
    (this.resume ?? this.sentence).focus();
  }

  private options(open?: DateField) {
    this.activeInput = null;
    this.fields.replaceChildren();
    const d = this.draft;
    const choices = keys.filter(k => !isPeriod(k) || acceptsPeriod(d.horizon) || !!d[k]);
    const present = choices.filter(k => k === open || d[k] || k === "expires_at" && d.horizon === "temporary"
      || k === "topic" && d.attribute);
    for (const k of present) {
      if (k === open) { this.field(k); continue; }
      const row = button(labels[k], () => {
        if (!this.activeInput || this.activeInput.reportValidity()) this.options(k);
      }, "date-value");
      row.dataset["key"] = k;
      row.append(node("span", displayValue(k, d[k]) || "必須"));
      row.insertAdjacentHTML("beforeend", icon("next"));
      this.fields.append(row);
    }
    const more = choices.filter(k => !present.includes(k));
    if (more.length && !open) {
      const list = node("div", "", "date-add-list");
      list.hidden = true;
      const add = button("日付や条件を追加", () => {
        list.hidden = !list.hidden;
        add.setAttribute("aria-expanded", String(!list.hidden));
        if (!list.hidden) list.scrollIntoView({block:"nearest"});
      }, "date-add");
      add.insertAdjacentHTML("afterbegin", icon("plus"));
      add.setAttribute("aria-expanded", "false");
      for (const key of more) list.append(button(labels[key], () => this.options(key)));
      this.fields.append(add, list);
    }
    this.sync();
  }

  private field(key: DateField) {
    const editor = node("div", "", "date-inline");
    const label = node("label", labels[key]);
    const input = node("input");
    this.activeInput = input;
    input.type = isDate(key) ? "datetime-local" : "text";
    input.setAttribute("aria-label", labels[key]);
    if (isDate(key)) input.step = localTime(this.draft[key]).length > 16 ? "1" : "60";
    else input.maxLength = key === "scope" ? 120 : 64;
    input.value = isDate(key) ? localTime(this.draft[key]) : this.draft[key];
    input.addEventListener("input", () => {
      input.setCustomValidity("");
      if (!input.validity.badInput) {
        const value = input.value.trim();
        if (value && isDate(key)) {
          const instant = new Date(value);
          if (Number.isNaN(instant.valueOf()) || instant.getUTCFullYear() > 9999 ||
            instant.getUTCFullYear() < 1 || localTime(instant.toISOString()) !== value) {
            input.setCustomValidity("この端末で扱える日時にしてください。");
          } else this.draft[key] = instant.toISOString();
        } else this.draft[key] = value;
      }
      if (!this.pending) this.notice.textContent = "";
      this.sync();
    });
    label.append(input);
    const actions = node("div", "", "date-inline-actions");
    const fold = () => {
      if (!input.reportValidity()) return;
      this.options();
      this.fields.querySelector<HTMLElement>('[data-key="' + key + '"]')?.focus();
      if (!this.fields.contains(document.activeElement)) this.fields.querySelector<HTMLElement>(".date-add")?.focus();
    };
    input.addEventListener("keydown", e => {
      if (e.key === "Enter" && !e.isComposing && !this.composing) { e.preventDefault(); fold(); }
    });
    const hint = key === "valid_until" ? "終了後も、過去のこととして振り返れます。"
      : key === "expires_at" ? "この日時以降、会話には使いません。"
      : key === "attribute" ? "同じ話題で変わったこと（例：配色）" : "";
    if (hint) label.append(node("small", hint));
    actions.append(button("解除", () => { this.draft[key] = ""; input.value = ""; input.setCustomValidity(""); fold(); }, "date-remove"),
      button("折りたたむ", fold));
    editor.append(label, actions);
    this.fields.append(editor);
    queueMicrotask(() => {
      if (input.isConnected && !input.disabled) {
        input.focus({preventScroll:true});
        editor.scrollIntoView({ block:"nearest" });
      }
    });
  }

  private requireReview(note: string) {
    this.pending = true;
    this.current.replaceChildren();
    this.notice.textContent = note;
    this.sync();
  }

  private reload() {
    this.waiting = true;
    this.notice.textContent = "確認しています…";
    this.sync();
    this.reloadList();
  }

  private compare(next: Entry) {
    const latest = draftOf(next);
    const changes = changed(this.original, latest);
    const merged = rebase(this.original, latest, this.draft);
    this.draft = merged;
    this.original = latest;
    this.row = next;
    this.pending = false;
    this.comparing = true;
    this.notice.textContent = "";
    this.current.replaceChildren(node("h4", next.enabled === false ? "現在の記憶　·　利用停止中" : "現在の記憶"));
    this.current.append(node("p", latest.content, "date-lead"));
    const diffs = new Set([...changes, ...changed(latest, merged)]);
    for (const key of diffs) {
      if (key !== "content") this.current.append(node("p", caption(key) + "　" + line(key, latest)));
    }
    this.current.append(node("h4", "下書き"));
    if (!changed(latest, merged).length) this.notice.textContent = "現在の記憶と同じです。";
    if (this.sentence.value !== merged.content) this.sentence.value = merged.content;
    this.select.value = merged.horizon;
    this.options();
    this.dialog.querySelector(".settings-body")!.scrollTop = 0;
    this.current.tabIndex = -1;
    this.current.focus({preventScroll:true});
  }

  private sync() {
    const d = this.draft;
    const touched = changed(this.original,d);
    const evidence = this.row?.automatic_evidence;
    const warnings: string[] = [];
    if (this.row?.enabled === false) warnings.push("利用停止中");
    if (this.row && touched.length) {
      if (evidence?.origin === "owner_hypothesis") warnings.push("保存すると推測ではなく、本人の記憶になります。");
      if (evidence?.origin === "owner_adaptation" && touched.includes("content")) warnings.push("書き換えると通常の記憶になります。");
      if (evidence?.signals.length) warnings.push("元の発言はこの記憶から外れます。");
      if (this.original.expires_at && !d.expires_at) warnings.push("会話で使う期限を解除します。");
      if (this.original.valid_until && !d.valid_until) warnings.push("状態の終了を解除します。");
    }
    if ((d.valid_from || d.valid_until) && !acceptsPeriod(d.horizon)) warnings.push(checkDraft(d));
    this.impact.textContent = warnings.join(" ");
    const lock = this.saving || this.waiting || this.lost;
    this.sentence.readOnly = lock;
    this.select.disabled = lock;
    for (const control of this.fields.querySelectorAll<HTMLInputElement | HTMLButtonElement>("input,button"))
      control.disabled = lock;
    this.save.disabled = lock || this.busy || this.pending || !touched.length;
    this.save.hidden = this.lost || this.pending;
    this.save.textContent = this.saving ? "保存中…" : this.row?.enabled === false ? "停止したまま保存"
      : this.comparing ? "この内容で保存" : this.row ? "変更を保存" : "記憶を保存";
    this.refresh.hidden = this.edit.hidden || !this.pending || this.lost;
    this.refresh.disabled = this.busy || this.waiting;
  }

  private async submit() {
    if (this.composing || this.save.disabled || this.activeInput && !this.activeInput.reportValidity()) return;
    const message = checkDraft(this.draft);
    if (message) {
      this.notice.textContent = message;
      this.notice.scrollIntoView({ block: "nearest" });
      return;
    }
    this.saving = true;
    this.sync();
    const existing = this.row;
    try {
      const result = await this.write(payload(this.draft,existing), existing);
      if (!this.dialog.open) return;
      if (!existing && !result.created) {
        this.notice.textContent = "同じ内容の記憶があります。";
      } else {
        this.start(result.item);
        this.notice.textContent = "記憶を保存しました。";
      }
      this.reloadList();
    } catch (error) {
      const status = error instanceof Error ? error.message : "";
      if (existing && status !== "duplicate_memory" && status !== "HTTP 422") {
        this.requireReview(status === "HTTP 409" || status === "HTTP 404"
          ? "元の記憶が変わりました。下書きは残っています。" : "保存を確認できません。下書きは残っています。");
      } else {
        this.notice.textContent = status === "duplicate_memory" ? "同じ内容の記憶があるか、直接変更できない記憶です。"
          : "保存できませんでした。日時や接続を確認してください。";
      }
    } finally {
      this.saving = false;
      this.sync();
      if (this.notice.textContent) this.notice.scrollIntoView({ block:"nearest" });
    }
  }
}
