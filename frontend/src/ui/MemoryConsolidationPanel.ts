import type { MemoryFacet, MemoryKind } from "../dialogue/types";

const HORIZONS = ["stable", "ongoing", "episode", "temporary"] as const;
type Horizon = (typeof HORIZONS)[number];

interface Timeline {
  readonly horizon: Horizon;
  readonly occurred_at?: string | null;
  readonly expires_at?: string | null;
  readonly topic?: string | null;
  readonly scope?: string | null;
  readonly attribute?: string | null;
  readonly valid_from?: string | null;
  readonly valid_until?: string | null;
}

interface SourceRef {
  readonly id: string;
  readonly revision: number;
  readonly content_hash: string;
}

interface PanelMemory {
  readonly id: string;
  readonly content: string;
  readonly revision?: number;
  readonly created_at?: string;
  readonly enabled?: boolean;
  readonly kind?: MemoryKind;
  readonly facet?: MemoryFacet;
  readonly timeline?: Timeline;
  readonly lineage?: readonly SourceRef[];
}

interface Proposal {
  readonly content: string;
  readonly timeline: Timeline;
  readonly sources: readonly SourceRef[];
  readonly evidence: readonly PanelMemory[];
  readonly grounding: readonly { source_id: string; quote: string }[];
  readonly origin: "extractive" | "semantic";
  readonly fallback?: string;
}

const PANEL_MARKUP = `
  <details class="conversation-tool-panel">
    <summary><span>日付・関連する記憶を整理</span></summary>
    <div class="persistent-memory-content">
      <details>
        <summary>記憶の日時・話題・適用条件</summary>
        <form data-timeline-form class="persistent-memory-form" style="grid-template-columns: minmax(0, 1fr);">
          <label class="microphone-select-row">記憶を選ぶ <select data-timeline-record aria-label="記憶を選ぶ"></select></label>
          <label>内容<textarea data-timeline-content rows="2" maxlength="500" required></textarea></label>
          <label class="microphone-select-row">時間の扱い
            <select data-timeline-horizon aria-label="時間の扱い">
              <option value="stable">継続する好み・事実</option>
              <option value="ongoing">進行中の話題・目標</option>
              <option value="episode">特定の出来事</option>
              <option value="temporary">一時的な状況</option>
            </select>
          </label>
          <label class="microphone-select-row">出来事の日時 <input type="datetime-local" data-timeline-occurred /></label>
          <label class="microphone-select-row">使う期限 <input type="datetime-local" data-timeline-expires /></label>
          <label class="microphone-select-row">話題 <input type="text" maxlength="64" data-timeline-topic /></label>
          <label class="microphone-select-row">適用条件 <input type="text" maxlength="120" data-timeline-scope /></label>
          <details data-timeline-period>
            <summary>状態が変わった場合</summary>
            <p class="persistent-memory-note">変化前の記憶に終了日時を入れ、変化後の状態は別に登録します。誤記は元の記憶を訂正してください。</p>
            <label class="microphone-select-row">変わった項目（例：配色） <input type="text" maxlength="64" data-timeline-attribute /></label>
            <label class="microphone-select-row">状態の開始 <input type="datetime-local" data-timeline-valid-from /></label>
            <label class="microphone-select-row">状態の終了 <input type="datetime-local" data-timeline-valid-until /></label>
          </details>
          <button type="submit" data-timeline-save>記憶を保存</button>
        </form>
      </details>
      <section aria-label="関連する記憶の統合">
        <label class="voice-auto-stop-row">
          <input type="checkbox" data-consolidation-suggest />同じ話題を日付をまたいで探す（端末内）
        </label>
        <div class="persistent-memory-item-actions" data-consolidation-groups hidden></div>
        <details>
          <summary>言い換え・変化を含めて探す</summary>
          <p class="persistent-memory-note">
            選んだ保存済みの記憶（最大12件、各本文の先頭240字）と日時・種類・話題・条件を OpenAI に送ります。
            会話履歴は送りません。従量課金です。
          </p>
          <div data-discovery-pool style="max-height: 14rem; overflow-y: auto;"></div>
          <div class="persistent-memory-item-actions">
            <button type="button" data-discovery-search>選んだ記憶を送って探す</button>
          </div>
          <div data-discovery-results hidden></div>
        </details>
        <fieldset class="applied-dialogue-options">
          <legend>統合元（2〜5件）</legend>
          <div data-consolidation-sources style="max-height: 14rem; overflow-y: auto;"></div>
        </fieldset>
        <label class="voice-auto-stop-row">
          <input type="checkbox" data-consolidation-remote />
          選んだ記憶の本文・日時・条件を OpenAI に送ってまとめる（従量課金）。会話履歴は送りません。
        </label>
        <div class="persistent-memory-item-actions">
          <button type="button" data-consolidation-propose>統合の下書きを作る</button>
        </div>
        <form class="persistent-memory-form" style="grid-template-columns: minmax(0, 1fr);" data-consolidation-review hidden>
          <label>統合する内容<textarea rows="4" maxlength="500" required data-consolidation-draft></textarea></label>
          <details>
            <summary>元の記憶と根拠</summary>
            <ol data-consolidation-evidence></ol>
          </details>
          <p class="persistent-memory-note">元の記憶は残ります。元を訂正・停止・削除すると、この統合記憶も無効になります。</p>
          <div class="persistent-memory-item-actions">
            <button type="submit" data-consolidation-approve>確認して保存</button>
            <button type="button" data-consolidation-dismiss>破棄</button>
          </div>
        </form>
      </section>
      <p role="status" class="persistent-memory-note" data-consolidation-status></p>
    </div>
  </details>
`;

export class MemoryConsolidationPanel {
  private readonly lifecycle = new AbortController();
  private items: readonly PanelMemory[] = [];
  private selected = new Set<string>();
  private editing: PanelMemory | null = null;
  private proposal: Proposal | null = null;
  private working = false;
  private busy = false;
  private suggestEpoch = 0;
  private suggestButtons: HTMLButtonElement[] = [];
  private discoveryExcluded = new Set<string>();
  private discoveryButtons: HTMLButtonElement[] = [];
  private discoverySourceStamp = "";

  public constructor(
    private readonly host: HTMLElement,
    private readonly onSaved: () => void,
  ) {
    this.host.innerHTML = PANEL_MARKUP;
    const signal = this.lifecycle.signal;
    this.el<HTMLSelectElement>("[data-timeline-record]").addEventListener("change", () => {
      const id = this.el<HTMLSelectElement>("[data-timeline-record]").value;
      this.loadEditor(this.items.find((row) => row.id === id) ?? null);
    }, { signal });
    this.el<HTMLFormElement>("[data-timeline-form]").addEventListener("submit", (event) => {
      event.preventDefault();
      void this.saveTimeline();
    }, { signal });
    this.el<HTMLButtonElement>("[data-consolidation-propose]").addEventListener(
      "click", () => void this.propose(), { signal },
    );
    this.el<HTMLInputElement>("[data-consolidation-suggest]").addEventListener(
      "change", () => { void this.refreshGroups(); }, { signal },
    );
    this.el<HTMLButtonElement>("[data-discovery-search]").addEventListener(
      "click", () => void this.discover(), { signal },
    );
    this.el<HTMLButtonElement>("[data-consolidation-dismiss]").addEventListener("click", () => {
      this.clearProposal("下書きを破棄しました。");
    }, { signal });
    this.el<HTMLFormElement>("[data-consolidation-review]").addEventListener("submit", (event) => {
      event.preventDefault();
      void this.approve();
    }, { signal });
    this.updateMemories([]);
  }

  public updateMemories(items: readonly PanelMemory[]): void {
    this.items = items;
    const eligible = items.filter(isSource);
    const usable = new Map(eligible.map((row) => [row.id, row]));
    this.selected = new Set([...this.selected].filter((id) => usable.has(id)));
    if (this.proposal?.sources.some((source) => usable.get(source.id)?.revision !== source.revision)) {
      this.clearProposal("元の記憶が変更されたため、下書きを破棄しました。");
    }
    const records = this.el<HTMLSelectElement>("[data-timeline-record]");
    const editable = items.filter((row) => !row.lineage?.length && row.revision !== undefined);
    records.replaceChildren(new Option("新しい記憶", ""), ...editable.map(
      (row) => new Option(short(row.content, 60), row.id),
    ));
    const current = this.editing && editable.find((row) => row.id === this.editing?.id);
    if (this.editing && (!current || current.revision !== this.editing.revision)) {
      this.loadEditor(current || null);
      this.status("記憶の情報が更新されたため、最新の内容を表示しました。");
    } else {
      records.value = this.editing?.id ?? "";
    }

    const sourceList = this.el<HTMLElement>("[data-consolidation-sources]");
    sourceList.replaceChildren();
    if (eligible.length < 2) {
      const note = document.createElement("p");
      note.className = "persistent-memory-note";
      note.textContent = "統合できる記憶を2件以上保存してください。";
      sourceList.append(note);
    }
    for (const row of eligible) {
      const label = document.createElement("label");
      label.className = "voice-auto-stop-row";
      const check = document.createElement("input");
      check.type = "checkbox";
      check.dataset["memorySourceId"] = row.id;
      check.checked = this.selected.has(row.id);
      check.addEventListener("change", () => {
        if (check.checked && this.selected.size < 5) this.selected.add(row.id);
        else this.selected.delete(row.id);
        check.checked = this.selected.has(row.id);
        this.clearProposal();
      });
      const text = document.createElement("span");
      text.style.overflowWrap = "anywhere";
      text.style.minWidth = "0";
      text.textContent = [row.timeline?.topic, kindLabel(row), short(row.content, 76)].filter(Boolean).join("・");
      label.append(check, text);
      sourceList.append(label);
    }
    this.updateDiscoveryPool(eligible.slice(0, 12));
    this.syncControls();
    void this.refreshGroups();
  }

  public setBusy(busy: boolean): void {
    this.busy = busy;
    this.syncControls();
  }

  public dispose(): void {
    this.lifecycle.abort();
    this.host.replaceChildren();
  }

  private loadEditor(row: PanelMemory | null): void {
    this.editing = row;
    this.el<HTMLSelectElement>("[data-timeline-record]").value = row?.id ?? "";
    this.el<HTMLTextAreaElement>("[data-timeline-content]").value = row?.content ?? "";
    this.el<HTMLSelectElement>("[data-timeline-horizon]").value = row?.timeline?.horizon
      ?? (row?.kind === "episodic" ? "episode" : row?.facet === "project" || row?.facet === "goal" ? "ongoing" : "stable");
    this.el<HTMLInputElement>("[data-timeline-occurred]").value = toDateTimeInput(row?.timeline?.occurred_at);
    this.el<HTMLInputElement>("[data-timeline-expires]").value = toDateTimeInput(row?.timeline?.expires_at);
    this.el<HTMLInputElement>("[data-timeline-topic]").value = row?.timeline?.topic ?? "";
    this.el<HTMLInputElement>("[data-timeline-scope]").value = row?.timeline?.scope ?? "";
    this.el<HTMLInputElement>("[data-timeline-attribute]").value = row?.timeline?.attribute ?? "";
    this.el<HTMLInputElement>("[data-timeline-valid-from]").value = toDateTimeInput(row?.timeline?.valid_from);
    this.el<HTMLInputElement>("[data-timeline-valid-until]").value = toDateTimeInput(row?.timeline?.valid_until);
    this.el<HTMLDetailsElement>("[data-timeline-period]").open = Boolean(
      row?.timeline?.attribute || row?.timeline?.valid_from || row?.timeline?.valid_until,
    );
  }

  private async saveTimeline(): Promise<void> {
    if (!this.begin()) return;
    try {
      const content = this.el<HTMLTextAreaElement>("[data-timeline-content]").value.trim();
      const horizon = this.el<HTMLSelectElement>("[data-timeline-horizon]").value as Horizon;
      const occurred_at = fromDateTimeInput(this.el<HTMLInputElement>("[data-timeline-occurred]").value);
      const expires_at = fromDateTimeInput(this.el<HTMLInputElement>("[data-timeline-expires]").value);
      const topic = this.el<HTMLInputElement>("[data-timeline-topic]").value.trim() || null;
      const attribute = this.el<HTMLInputElement>("[data-timeline-attribute]").value.trim() || null;
      const valid_from = fromDateTimeInput(this.el<HTMLInputElement>("[data-timeline-valid-from]").value);
      const valid_until = fromDateTimeInput(this.el<HTMLInputElement>("[data-timeline-valid-until]").value);
      if (!content || (horizon === "temporary" && !expires_at)) {
        this.status("内容を入力してください。一時的な記憶には使う期限も必要です。");
        return;
      }
      if ((attribute && !topic) || ((valid_from || valid_until) && horizon !== "stable" && horizon !== "ongoing")) {
        this.status("項目を登録する場合は話題も入力してください。状態の期間は、好み・事実または進行中の記憶に設定できます。");
        return;
      }
      if (valid_from && valid_until && Date.parse(valid_from) >= Date.parse(valid_until)) {
        this.status("状態の終了は開始より後に設定してください。");
        return;
      }
      const timeline = {
        horizon, occurred_at, expires_at, topic, attribute, valid_from, valid_until,
        scope: this.el<HTMLInputElement>("[data-timeline-scope]").value.trim() || null,
      };
      const existing = this.editing;
      const body = existing
        ? { content, timeline, expected_revision: existing.revision }
        : { content, timeline, kind: horizon === "episode" ? "episodic" : "semantic",
            facet: horizon === "ongoing" ? "project" : horizon === "episode" ? "detail" : "general" };
      const path = existing ? `/api/memories/${encodeURIComponent(existing.id)}` : "/api/memories";
      const payload = await this.request(path, body, existing ? "PATCH" : "POST");
      if (!isRecord(payload) || !isRecord(payload["item"])) throw new Error("Invalid response");
      this.loadEditor(null);
      this.status(!existing && payload["created"] === false ? "同じ内容の記憶があります。" : "記憶を保存しました。");
      this.onSaved();
    } catch (error) {
      this.handleError(error, "保存できませんでした。日時や接続状態を確認してください。");
    } finally {
      this.finish();
    }
  }

  private async refreshGroups(): Promise<void> {
    const version = ++this.suggestEpoch;
    const choices = this.el<HTMLElement>("[data-consolidation-groups]");
    choices.replaceChildren();
    choices.hidden = true;
    this.suggestButtons = [];
    if (!this.el<HTMLInputElement>("[data-consolidation-suggest]").checked) return;
    try {
      const response = await fetch("/api/memory-consolidation/suggested", {
        signal: AbortSignal.any([this.lifecycle.signal, AbortSignal.timeout(5_000)]),
      });
      const payload: unknown = response.ok ? await response.json() : null;
      if (version !== this.suggestEpoch || !Array.isArray(payload)) return;
      for (const group of payload.slice(0, 3)) {
        if (!isRecord(group) || typeof group["topic"] !== "string" || group["topic"].length > 64
          || !Array.isArray(group["source_ids"]) || group["source_ids"].length < 2 || group["source_ids"].length > 5) continue;
        const ids = group["source_ids"].filter((id: unknown): id is string => typeof id === "string" &&
          this.items.some((row) => row.id === id && isSource(row)));
        if (ids.length !== group["source_ids"].length) continue;
        const button = document.createElement("button");
        button.type = "button";
        button.disabled = this.busy || this.working;
        button.textContent = `「${group["topic"]}」${ids.length}件を選ぶ`;
        button.addEventListener("click", () => {
          this.selected = new Set(ids);
          this.clearProposal();
          this.updateMemories(this.items);
          this.el<HTMLButtonElement>("[data-consolidation-propose]").focus();
        }, { signal: this.lifecycle.signal });
        choices.append(button);
        this.suggestButtons.push(button);
      }
      choices.hidden = !this.suggestButtons.length;
    } catch {
      // Suggestions are optional; manual source selection remains.
    }
  }

  private updateDiscoveryPool(records: readonly PanelMemory[]): void {
    const stamp = records.map(({ id, revision }) => `${id}:${revision}`).join(",");
    if (stamp !== this.discoverySourceStamp) {
      this.discoverySourceStamp = stamp;
      this.clearDiscovery();
    }
    this.discoveryExcluded = new Set([...this.discoveryExcluded].filter(
      (id) => records.some((row) => row.id === id),
    ));
    const pool = this.el<HTMLElement>("[data-discovery-pool]");
    pool.replaceChildren();
    for (const row of records) {
      const check = document.createElement("input");
      check.type = "checkbox";
      check.dataset["discoveryId"] = row.id;
      check.checked = !this.discoveryExcluded.has(row.id);
      check.addEventListener("change", () => {
        if (check.checked) this.discoveryExcluded.delete(row.id);
        else this.discoveryExcluded.add(row.id);
        this.clearDiscovery();
        this.syncControls();
      });
      const label = document.createElement("label");
      label.className = "voice-auto-stop-row";
      const text = document.createElement("span");
      text.style.overflowWrap = "anywhere";
      const metadata = [
        row.timeline?.topic, row.timeline?.scope, kindLabel(row), row.facet,
        row.created_at ? `登録 ${row.created_at.slice(0, 10)}` : null,
        row.timeline?.occurred_at ? `出来事 ${row.timeline.occurred_at.slice(0, 10)}` : null,
        row.timeline?.expires_at ? `期限 ${row.timeline.expires_at.slice(0, 10)}` : null,
      ].filter(Boolean).join("・");
      text.textContent = `${[...row.content].slice(0, 240).join("")}（${metadata}）`;
      label.append(check, text);
      pool.append(label);
    }
  }

  private clearDiscovery(): void {
    const results = this.el<HTMLElement>("[data-discovery-results]");
    results.replaceChildren();
    results.hidden = true;
    this.discoveryButtons = [];
  }

  private discoveryRecords(): readonly PanelMemory[] {
    return this.items.filter(isSource).slice(0, 12).filter((row) => !this.discoveryExcluded.has(row.id));
  }

  private async discover(): Promise<void> {
    const rows = this.discoveryRecords();
    if (rows.length < 2 || !this.begin()) return;
    this.clearDiscovery();
    this.status("関連する記憶を探しています…");
    const sourceStamp = this.discoverySourceStamp;
    try {
      const sources = rows.map(({ id, revision }) => ({ id, revision }));
      const response = await this.request("/api/memory-consolidation/discover", { sources, allow_external: true });
      if (!isRecord(response) || !Array.isArray(response["groups"])) throw new Error("Invalid response");
      if (sourceStamp !== this.discoverySourceStamp) {
        this.status("記憶が更新されました。送信する候補をもう一度確認してください。");
        return;
      }
      if (typeof response["fallback"] === "string") {
        this.status("関連を探せませんでした。端末内の候補か、手動選択を使えます。");
        return;
      }
      const groups = response["groups"].slice(0, 3);
      for (const group of groups) this.renderDiscoveryGroup(group, rows);
      const found = this.discoveryButtons.length;
      this.el<HTMLElement>("[data-discovery-results]").hidden = found === 0;
      this.status(found ? "見つかった候補です。根拠を確かめてから選んでください。"
        : "この範囲では関連する候補が見つかりませんでした。");
    } catch (error) {
      this.handleError(error, "関連を探せませんでした。接続状態を確認してください。");
    } finally {
      this.finish();
    }
  }

  private renderDiscoveryGroup(group: unknown, rows: readonly PanelMemory[]): void {
    if (!isRecord(group) || typeof group["topic"] !== "string" || group["topic"].length > 64
      || !Array.isArray(group["evidence"]) || group["evidence"].length < 2 || group["evidence"].length > 5) return;
    const evidence = document.createElement("ul");
    const ids = new Set<string>();
    for (const item of group["evidence"] as unknown[]) {
      if (!isRecord(item) || typeof item["id"] !== "string" || typeof item["quote"] !== "string"
        || typeof item["revision"] !== "number" || ids.has(item["id"])) return;
      const row = rows.find((source) => source.id === item["id"] && source.revision === item["revision"]);
      if (!row || ![...row.content].slice(0, 240).join("").includes(item["quote"])) return;
      ids.add(item["id"]);
      const quote = document.createElement("li");
      quote.style.overflowWrap = "anywhere";
      quote.textContent = `「${item["quote"]}」`;
      evidence.append(quote);
    }
    const reason = group["relation"] === "change" ? "変化の候補"
      : group["relation"] === "contrast" ? "条件の違いの候補" : "関連の候補";
    const details = document.createElement("details");
    const summary = document.createElement("summary");
    summary.textContent = `${group["topic"]}（${reason}）`;
    const actions = document.createElement("div");
    actions.className = "persistent-memory-item-actions";
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = `この${ids.size}件を統合元に選ぶ`;
    button.addEventListener("click", () => {
      this.selected = ids;
      this.clearProposal();
      this.updateMemories(this.items);
      this.el<HTMLButtonElement>("[data-consolidation-propose]").focus();
    }, { signal: this.lifecycle.signal });
    actions.append(button);
    details.append(summary, evidence, actions);
    this.el<HTMLElement>("[data-discovery-results]").append(details);
    this.discoveryButtons.push(button);
  }

  private async propose(): Promise<void> {
    if (this.selected.size < 2 || this.selected.size > 5 || !this.begin()) return;
    const consent = this.el<HTMLInputElement>("[data-consolidation-remote]");
    const allow_external = consent.checked;
    consent.checked = false;
    this.clearProposal("統合の下書きを作成中…");
    const source_ids = [...this.selected];
    try {
      const proposal = parseProposal(await this.request("/api/memory-consolidation/propose", {
        source_ids, allow_external,
        expected_sources: this.items.filter((row) => this.selected.has(row.id))
          .map(({ id, revision }) => ({ id, revision })),
      }));
      if (!proposal || proposal.sources.length !== source_ids.length
        || proposal.sources.some((entry) => !source_ids.includes(entry.id))) throw new Error("Invalid response");
      if (proposal.sources.some((entry) => !this.items.some(
        (row) => row.id === entry.id && row.revision === entry.revision && isSource(row),
      ))) {
        this.clearProposal("元の記憶が変更されました。選び直してください。");
        return;
      }
      this.proposal = proposal;
      const editor = this.el<HTMLTextAreaElement>("[data-consolidation-draft]");
      editor.value = proposal.content;
      const evidence = this.el<HTMLElement>("[data-consolidation-evidence]");
      evidence.replaceChildren(...proposal.evidence.map((row) => {
        const line = document.createElement("li");
        line.dataset["evidenceId"] = row.id;
        const quote = proposal.grounding.find((entry) => entry.source_id === row.id)?.quote;
        const meta = document.createElement("small");
        const source = this.items.find((item) => item.id === row.id);
        meta.textContent = [
          row.timeline?.topic,
          row.timeline?.occurred_at ? toDateTimeInput(row.timeline.occurred_at).replace("T", " ") : null,
          kindLabel(source ?? row),
        ].filter(Boolean).join("・");
        const text = document.createElement("p");
        text.style.overflowWrap = "anywhere";
        text.textContent = row.content;
        line.append(meta, text);
        if (quote) {
          const excerpt = document.createElement("q");
          excerpt.style.overflowWrap = "anywhere";
          excerpt.textContent = quote;
          line.append(excerpt);
        }
        return line;
      }));
      this.el<HTMLFormElement>("[data-consolidation-review]").hidden = false;
      this.status(proposal.fallback ? "外部の下書きを使えなかったため、端末内でまとめました。" : "内容と根拠を確認してください。");
    } catch (error) {
      this.handleError(error, "下書きを作れませんでした。元の記憶と接続状態を確認してください。");
    } finally {
      this.finish();
    }
  }

  private async approve(): Promise<void> {
    if (!this.proposal || !this.begin()) return;
    const { timeline, sources } = this.proposal;
    try {
      const content = this.el<HTMLTextAreaElement>("[data-consolidation-draft]").value.trim();
      if (!content) {
        this.status("統合する内容を入力してください。");
        return;
      }
      const payload = await this.request("/api/memory-consolidation/approve", { content, timeline, sources });
      if (!isRecord(payload) || !isRecord(payload["item"])) throw new Error("Invalid response");
      this.selected.clear();
      this.clearProposal(payload["created"] === false ? "この統合記憶は保存済みです。" : "統合記憶を保存しました。");
      this.updateMemories(this.items);
      this.onSaved();
    } catch (error) {
      this.handleError(error, "統合記憶を保存できませんでした。内容や接続状態を確認してください。");
    } finally {
      this.finish();
    }
  }

  private async request(path: string, body: object, method: "POST" | "PATCH" = "POST"): Promise<unknown> {
    const response = await fetch(path, {
      method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: AbortSignal.any([this.lifecycle.signal, AbortSignal.timeout(16_000)]),
    });
    if (!response.ok) throw new HttpFailure(response.status);
    return response.json();
  }

  private handleError(error: unknown, fallback: string): void {
    if (this.lifecycle.signal.aborted) return;
    if (error instanceof HttpFailure && (error.status === 404 || error.status === 409)) {
      this.clearProposal("元の記憶が変更されたか、見つかりません。最新の一覧から選び直してください。");
      this.onSaved();
    } else {
      this.status(fallback);
    }
  }

  private begin(): boolean {
    if (this.busy || this.working || this.lifecycle.signal.aborted) return false;
    this.working = true;
    this.syncControls();
    return true;
  }

  private finish(): void {
    this.working = false;
    if (!this.lifecycle.signal.aborted) this.syncControls();
  }

  private clearProposal(status = ""): void {
    this.proposal = null;
    this.el<HTMLFormElement>("[data-consolidation-review]").hidden = true;
    this.el<HTMLTextAreaElement>("[data-consolidation-draft]").value = "";
    this.el<HTMLElement>("[data-consolidation-evidence]").replaceChildren();
    this.status(status);
    this.syncControls();
  }

  private syncControls(): void {
    const disabled = this.busy || this.working;
    const locked = [
      "[data-timeline-form] :is(input, select, textarea, button)",
      "[data-consolidation-remote]",
      "[data-consolidation-suggest]",
      "[data-discovery-id]",
      "[data-consolidation-draft]",
      "[data-consolidation-dismiss]",
    ].join(", ");
    for (const control of this.host.querySelectorAll<HTMLElement>(locked)) {
      control.toggleAttribute("disabled", disabled);
    }
    for (const check of this.host.querySelectorAll<HTMLInputElement>("[data-memory-source-id]")) {
      check.disabled = disabled || (!check.checked && this.selected.size >= 5);
    }
    for (const button of this.suggestButtons) button.disabled = disabled;
    for (const button of this.discoveryButtons) button.disabled = disabled;
    this.el<HTMLButtonElement>("[data-discovery-search]").disabled = disabled || this.discoveryRecords().length < 2;
    this.el<HTMLButtonElement>("[data-consolidation-propose]").disabled = disabled || this.selected.size < 2;
    this.el<HTMLButtonElement>("[data-consolidation-approve]").disabled = disabled || this.proposal === null;
  }

  private status(message: string): void {
    this.el<HTMLElement>("[data-consolidation-status]").textContent = message;
  }

  private el<T extends HTMLElement>(selector: string): T {
    const element = this.host.querySelector<T>(selector);
    if (!element) throw new Error(`Memory consolidation markup: ${selector}`);
    return element;
  }
}

class HttpFailure extends Error {
  public constructor(public readonly status: number) { super(`HTTP ${status}`); }
}

function isSource(row: PanelMemory): boolean {
  const expiry = row.timeline?.expires_at;
  return row.enabled !== false && row.revision !== undefined
    && !row.lineage?.length && row.timeline?.horizon !== "temporary"
    && !row.timeline?.valid_from && !row.timeline?.valid_until
    && (!expiry || Date.parse(expiry) > Date.now());
}

function short(value: string, length: number): string {
  return value.length > length ? `${value.slice(0, length)}…` : value;
}

function kindLabel(row: PanelMemory): string {
  if (row.timeline?.horizon === "episode" || row.kind === "episodic") return "出来事";
  if (row.timeline?.horizon === "ongoing" || row.facet === "goal" || row.facet === "project") return "進行中";
  return row.facet === "preference" ? "好み" : "記憶";
}

function fromDateTimeInput(value: string): string | null {
  return value ? new Date(value).toISOString() : null;
}

function toDateTimeInput(value: string | null | undefined): string {
  if (!value) return "";
  const date = new Date(value);
  if (!Number.isFinite(date.valueOf())) return "";
  return new Date(date.valueOf() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isTimeline(value: unknown): value is Timeline {
  return isRecord(value)
    && HORIZONS.includes(value["horizon"] as Horizon)
    && ["occurred_at", "expires_at", "topic", "scope", "attribute", "valid_from", "valid_until"].every(
      (field) => value[field] === undefined || value[field] === null || typeof value[field] === "string",
    );
}

function isSourceRef(value: unknown): value is SourceRef {
  if (!isRecord(value)) return false;
  return typeof value["id"] === "string" && /^[0-9a-f]{32}$/.test(value["id"])
    && typeof value["revision"] === "number" && Number.isInteger(value["revision"]) && value["revision"] > 0
    && typeof value["content_hash"] === "string" && /^[0-9a-f]{64}$/.test(value["content_hash"]);
}

function parseProposal(value: unknown): Proposal | null {
  if (!isRecord(value)) return null;
  const { content, timeline, sources, evidence, origin, grounding, fallback } = value;
  if (typeof content !== "string" || !content || content.length > 500 || !isTimeline(timeline)
    || !Array.isArray(sources) || sources.length < 2 || sources.length > 5 || !sources.every(isSourceRef)
    || new Set(sources.map((item) => item.id)).size !== sources.length
    || !Array.isArray(evidence) || evidence.length !== sources.length
    || !Array.isArray(grounding) || grounding.length > sources.length
    || (origin !== "semantic" && origin !== "extractive")) return null;
  const safeEvidence: PanelMemory[] = [];
  for (const ref of sources) {
    const row: unknown = evidence.find((item: unknown) => isRecord(item) && item["id"] === ref.id);
    if (!isRecord(row) || row["revision"] !== ref.revision || typeof row["content"] !== "string"
      || !isTimeline(row["timeline"])) return null;
    safeEvidence.push({ id: ref.id, revision: ref.revision, content: row["content"], timeline: row["timeline"] });
  }
  const quotes: { source_id: string; quote: string }[] = [];
  for (const quote of grounding as unknown[]) {
    if (!isRecord(quote) || typeof quote["source_id"] !== "string" || typeof quote["quote"] !== "string") return null;
    quotes.push({ source_id: quote["source_id"], quote: quote["quote"] });
  }
  return { content, timeline, sources, evidence: safeEvidence, origin, grounding: quotes,
    ...(typeof fallback === "string" ? { fallback } : {}) };
}
