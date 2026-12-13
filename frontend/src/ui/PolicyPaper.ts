/** One reading surface shared by explicit wishes and adjustments. No policy data is cached here. */
export class PolicyPaper {
  private readonly dialog: HTMLDialogElement;
  private readonly body: HTMLElement;
  private readonly cap: HTMLElement;
  private readonly heading: HTMLElement;
  private readonly observer: MutationObserver;
  private origin: { key: string; top: number } | null = null;
  private retryTitle = "";
  private evidenceTop = 0;

  constructor(private readonly page: HTMLElement, signal: AbortSignal) {
    this.dialog = page.closest("dialog")!;
    this.body = page.closest(".settings-body")!;
    this.cap = page.querySelector<HTMLElement>(".policy-cap")!;
    this.heading = this.cap.querySelector("h3")!;
    this.body.before(this.cap);
    this.cap.querySelector("button")!.addEventListener("click", () => this.back(), { signal });
    this.dialog.addEventListener("cancel", event => {
      if (!this.cap.hidden) {
        event.preventDefault();
        this.back();
      }
    }, { signal });
    page.addEventListener("click", event => {
      const target = event.target;
      if (!(target instanceof Element)) return;
      const summary = target.closest("summary");
      const row = summary?.parentElement;
      if (!(row instanceof HTMLDetailsElement)) return;
      if (row.matches(".policy-entry, .policy-source")) {
        event.preventDefault();
        if (row.matches(".policy-entry")) {
          this.origin = { key: this.key(row), top: this.body.scrollTop };
        }
        row.open = true;
        this.sync(true);
      } else if (row.classList.contains("conversation-tool-panel") && !row.open) {
        if (!this.cap.hidden) this.reset();
        this.closeTools();
      }
    }, { signal });
    this.observer = new MutationObserver(() => this.sync());
    this.observer.observe(page, { attributeFilter: ["hidden"] });
    for (const node of page.querySelectorAll("#owner-preferences, #paused-preferences, #behavior-policies")) {
      this.observer.observe(node, { childList: true });
    }
    signal.addEventListener("abort", () => this.observer.disconnect(), { once: true });
    this.dialog.addEventListener("close", () => this.reset(), { signal });
  }

  private key(entry: HTMLElement): string {
    return entry.dataset["policyId"] ?? entry.dataset["revisionKey"] ?? "";
  }

  private closeTools(): void {
    for (const panel of this.page.querySelectorAll<HTMLDetailsElement>(":scope > details[open]")) panel.open = false;
  }

  private selected(): HTMLDetailsElement | null {
    return this.page.querySelector<HTMLDetailsElement>(".policy-entry[open]");
  }

  public reset(): void {
    const row = this.selected();
    if (row) {
      row.open = false;
      row.querySelector(".policy-source")?.removeAttribute("open");
      const form = row.querySelector<HTMLElement>(".policy-confirm");
      if (form) form.hidden = true;
      row.querySelector(".policy-action > button")?.removeAttribute("hidden");
    }
    this.origin = null;
    this.retryTitle = "";
    this.display("");
  }

  public failedRead(title: string): void {
    this.retryTitle = title;
    this.sync(true);
  }

  public sync(focus = false): void {
    if (this.page.hidden || !this.dialog.open) {
      this.reset();
      return;
    }
    const row = this.selected();
    if (!row) {
      const deletion = this.page.querySelector("#behavior-reflection-current .policy-confirm:not([hidden])");
      if (deletion) {
        this.evidenceTop = this.body.scrollTop;
        this.display("感想を削除");
        this.body.scrollTop = 0;
        return;
      }
      this.display(this.retryTitle, focus);
      // Invalidated by a revision or a change of enabled state. Never carry an
      // open confirmation onto a replacement rendered for the same facet.
      if (this.origin && !this.retryTitle) this.restoreList();
      return;
    }
    const confirmation = row.querySelector<HTMLElement>(".policy-confirm:not([hidden])");
    const source = row.querySelector(".policy-source[open] > summary");
    this.display(confirmation?.dataset["title"] ?? source?.textContent ?? row.dataset["title"] ?? "伝えた希望", focus);
  }

  public leaveFor(tool: HTMLDetailsElement): void {
    this.reset();
    this.closeTools();
    const trigger = tool.querySelector("summary");
    if (!this.dialog.hasAttribute("data-notebook") && trigger) {
      // Use the same navigation stack as the settings entry, including Back.
      trigger.click();
    } else {
      tool.open = true;
      trigger?.focus();
    }
  }

  private display(title: string, focus = false): void {
    this.dialog.toggleAttribute("data-policy-page", Boolean(title));
    this.page.toggleAttribute("data-policy-retry", Boolean(this.retryTitle));
    this.cap.hidden = !title;
    if (this.heading.textContent !== title) this.heading.textContent = title;
    if (title && focus) {
      this.body.scrollTop = 0;
      this.heading.focus({ preventScroll: true });
    }
  }

  private restoreList(): void {
    const origin = this.origin;
    this.origin = null;
    if (!origin) return;
    const restored = [...this.page.querySelectorAll<HTMLElement>(".policy-entry")]
      .find(entry => this.key(entry) === origin.key);
    this.body.scrollTop = restored ? origin.top : 0;
    (restored?.querySelector("summary") ?? this.page.querySelector<HTMLElement>("#behavior-reflection-status:not(:empty)")
      ?? this.page).focus({ preventScroll: true });
  }

  private back(): void {
    const row = this.selected();
    const cancel = this.page.querySelector<HTMLButtonElement>(".policy-confirm:not([hidden]) > button:first-of-type");
    if (cancel) { cancel.click(); return; }
    const source = row?.querySelector<HTMLDetailsElement>(".policy-source[open]");
    if (source) {
      source.open = false;
      this.sync();
      source.querySelector("summary")?.focus();
      return;
    }
    if (row) row.open = false;
    this.retryTitle = "";
    this.display("");
    this.restoreList();
  }

  public restoreEvidencePosition(): void {
    this.body.scrollTop = this.evidenceTop;
  }
}
