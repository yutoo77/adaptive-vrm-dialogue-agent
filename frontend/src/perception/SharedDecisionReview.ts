import type { SharedDecisionDraft } from "../dialogue/types";
import { DECISION_LIMITS, decisionPrefill, decisionQuote } from "./sharedDecision";

export class SharedDecisionReview {
  private readonly panel: HTMLElement;
  private readonly toggle: HTMLButtonElement;
  private readonly form: HTMLFormElement;
  private readonly quote: HTMLQuoteElement;
  private readonly fields: { readonly [K in keyof SharedDecisionDraft]: HTMLInputElement | HTMLTextAreaElement };
  private readonly status: HTMLElement;
  private readonly save: HTMLButtonElement;
  private readonly cancel: HTMLButtonElement;
  private ready = false;
  private source: string | null = null;
  private saving = false;
  private generation = 0;

  public constructor(
    root: HTMLElement, signal: AbortSignal,
    private readonly remember: (draft: SharedDecisionDraft) => Promise<boolean | null>,
  ) {
    const get = <T extends HTMLElement>(id: string): T => {
      const element = root.querySelector<T>(`#vision-decision-${id}`);
      if (!element) throw new Error(`Missing shared decision field: ${id}`);
      return element;
    };
    this.panel = get("review");
    this.toggle = get("toggle");
    this.form = get("form");
    this.quote = get("quote");
    this.status = get("status");
    this.save = get("save");
    this.cancel = get("cancel");
    this.fields = { topic: get("topic"), choice: get("choice"), reason: get("reason") };
    for (const key of Object.keys(this.fields) as Array<keyof SharedDecisionDraft>) this.fields[key].maxLength = DECISION_LIMITS[key];
    this.toggle.addEventListener("click", () => {
      if (this.form.hidden) this.open();
      else this.close();
    }, { signal });
    this.cancel.addEventListener("click", () => {
      this.close();
      if (!this.panel.hidden) this.toggle.focus();
    }, { signal });
    this.form.addEventListener("submit", (event) => {
      event.preventDefault();
      void this.submit();
    }, { signal });
  }

  public setReady(ready: boolean): void {
    if (this.ready === ready) return;
    this.ready = ready;
    if (!ready) this.clear();
    else this.render();
  }

  public offer(userMessage: string): void {
    if (!this.ready) return;
    this.close();
    this.source = decisionQuote(userMessage);
    this.render();
  }

  public close(): void {
    this.generation++;
    this.form.reset();
    this.form.hidden = true;
    this.quote.textContent = "";
    this.status.textContent = "";
    this.render();
  }

  public clear(): void {
    this.source = null;
    this.close();
  }

  private open(): void {
    if (!this.ready || this.source === null || this.saving) return;
    const { choice, reason } = decisionPrefill(this.source);
    this.fields.choice.value = choice ?? "";
    this.fields.reason.value = reason ?? "";
    this.quote.hidden = this.source === "";
    this.quote.textContent = this.source;
    this.status.textContent = "";
    this.form.hidden = false;
    this.render();
    this.fields.topic.focus();
  }

  private async submit(): Promise<void> {
    if (!this.ready || this.source === null || this.form.hidden || this.saving) return;
    const topic = this.fields.topic.value.trim();
    const choice = this.fields.choice.value.trim();
    const reason = this.fields.reason.value.trim();
    if (Array.from(topic).length < 2) {
      this.status.textContent = "話題は2文字以上で入力してください。";
      this.fields.topic.focus();
      return;
    }
    if (!choice || !reason || topic.length > DECISION_LIMITS.topic || choice.length > DECISION_LIMITS.choice
      || reason.length > DECISION_LIMITS.reason) {
      this.status.textContent = "話題・選んだもの・理由を入力してください。";
      return;
    }
    const generation = this.generation;
    this.saving = true;
    this.status.textContent = "保存中…";
    this.render();
    let created: boolean | null = null;
    try {
      created = await this.remember({ topic, choice, reason });
    } catch {
      // A lost confirmation does not prove the write failed; the memory list is authoritative.
    } finally {
      this.saving = false;
    }
    if (generation === this.generation) {
      if (created === null) this.status.textContent = "保存を確認できませんでした。設定 → 記憶で確認できます。";
      else {
        this.clear();
        this.status.textContent = created ? "選んだ理由を記憶しました。" : "同じ選択と理由がすでに保存されています。";
        this.render();
        this.status.focus();
      }
    }
    this.render();
  }

  private render(): void {
    this.panel.hidden = !this.ready || (this.source === null && !this.status.textContent);
    this.toggle.hidden = this.source === null;
    this.toggle.setAttribute("aria-expanded", String(!this.form.hidden));
    this.toggle.disabled = this.saving;
    this.save.disabled = this.saving;
    this.cancel.disabled = this.saving;
    for (const field of Object.values(this.fields)) field.disabled = this.saving;
  }
}
