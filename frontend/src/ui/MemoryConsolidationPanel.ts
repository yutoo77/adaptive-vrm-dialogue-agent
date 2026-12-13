import { localTime, type Entry } from "./memoryDates";
import type { MemoryFacet, MemoryKind } from "../dialogue/types";
import { MemoryDatePaper } from "./MemoryDatePaper";
import "./memoryTools.css";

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
  readonly automatic_evidence?: Exclude<Entry["automatic_evidence"], undefined>;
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
  <details class="inner-tool-panel" id="memory-dates" data-heading="日付と条件">
    <summary>日付や条件を編集</summary>
  </details>
  <details class="inner-tool-panel" id="combine-page">
    <summary>記憶をまとめる</summary>
    <div class="persistent-memory-content">
      <fieldset class="applied-dialogue-options">
        <legend data-select-label>記憶を選ぶ（2〜5件）</legend>
        <div data-consolidation-sources></div>
      </fieldset>
      <div data-consolidation-tools hidden>
        <label class="voice-auto-stop-row">
          <input type="checkbox" data-consolidation-suggest />別の日の同じ話題を探す（端末内）
        </label>
        <div class="persistent-memory-item-actions" data-consolidation-groups hidden></div>
        <details>
          <summary>OpenAIで言い換えや変化を探す</summary>
          <p class="persistent-memory-note">
            選んだ記憶（最大12件、各240字まで）と日時・種類・話題・条件をOpenAIに送ります。
            会話履歴は含みません。従量課金です。
          </p>
          <div data-discovery-pool></div>
          <button type="button" data-discovery-search>選んだ記憶を送って探す</button>
          <div data-discovery-results hidden></div>
        </details>
        <div data-consolidation-action hidden>
          <label class="voice-auto-stop-row">
            <input type="checkbox" data-consolidation-remote aria-describedby="consolidation-scope" />今回の下書きをOpenAIで作る
          </label>
          <p class="persistent-memory-note" id="consolidation-scope">オンのとき、選んだ記憶の本文・日時・条件を送ります。会話履歴は含みません。従量課金です。</p>
          <button type="button" class="paper-primary" data-consolidation-propose>統合の下書きを作る</button>
        </div>
      </div>
      <form class="persistent-memory-form" data-consolidation-review hidden>
        <label>統合する内容<textarea rows="4" maxlength="500" required data-consolidation-draft></textarea></label>
        <details>
          <summary>元の記憶と根拠</summary>
          <ol data-consolidation-evidence></ol>
        </details>
        <p class="persistent-memory-note">元の記憶は残ります。元の記憶を訂正・停止・削除すると、まとめた記憶も無効になります。</p>
        <div class="persistent-memory-item-actions">
          <button type="button" data-consolidation-dismiss>破棄</button>
          <button type="submit" class="paper-primary" data-consolidation-approve>確認して保存</button>
        </div>
      </form>
      <p role="status" class="persistent-memory-note" data-consolidation-status></p>
    </div>
  </details>
`;

export class MemoryConsolidationPanel {
  private readonly lifecycle = new AbortController();
  private items: readonly PanelMemory[] = [];
  private selected = new Set<string>();
  private readonly dates: MemoryDatePaper;
  private proposal: Proposal | null = null;
  private working = false;
  private busy = false;
  private suggestEpoch = 0;
  private suggestButtons: HTMLButtonElement[] = [];
  private discoveryExcluded = new Set<string>();
  private discoveryButtons: HTMLButtonElement[] = [];
  private discoverySourceStamp = "";
  private draftSourceStamp = "";

  public constructor(
    private readonly host: HTMLElement,
    private readonly onSaved: () => void,
  ) {
    this.host.innerHTML = PANEL_MARKUP;
    const signal = this.lifecycle.signal;
    this.dates = new MemoryDatePaper(this.el("#memory-dates"), async (body, row) => {
      const path = row ? "/api/memories/" + encodeURIComponent(row.id) : "/api/memories";
      const result = await this.request(path, body, row ? "PATCH" : "POST");
      if (!isRecord(result) || !isRecord(result["item"]) || typeof result["item"]["id"] !== "string"
        || typeof result["item"]["content"] !== "string" || !Number.isInteger(result["item"]["revision"])
        || row && row.id !== result["item"]["id"]) throw new Error("Invalid response");
      return {item: result["item"] as unknown as PanelMemory, created: result["created"] === true};
    }, onSaved, signal);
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
    this.dates.update(items);
    const summary = this.el<HTMLElement>("#combine-page > summary");
    summary.setAttribute("aria-disabled", String(eligible.length < 2));
    summary.dataset["need"] = eligible.length < 2 ? "対象が2件必要" : "";

    const sourceList = this.el<HTMLElement>("[data-consolidation-sources]");
    this.el<HTMLElement>("[data-select-label]").hidden = eligible.length < 2;
    this.el<HTMLElement>("[data-consolidation-tools]").hidden = eligible.length < 2;
    sourceList.replaceChildren();
    if (eligible.length < 2) {
      const note = document.createElement("p");
      note.className = "persistent-memory-note";
      note.textContent = eligible.length ? "もう1件あると、まとめられます。" : "まとめるには記憶が2件以上必要です。";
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
      text.textContent = short(row.content, 76);
      const meta = document.createElement("small");
      meta.textContent = [row.timeline?.topic, kindLabel(row)].filter(Boolean).join("・");
      text.append(meta);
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
        row.timeline?.topic, row.timeline?.scope, kindLabel(row),
        row.facet && ({ general: "事実", preference: "好み", goal: "目標", project: "取り組み", detail: "出来事" })[row.facet],
        row.created_at ? `登録 ${row.created_at.slice(0, 10)}` : null,
        row.timeline?.occurred_at ? `出来事 ${row.timeline.occurred_at.slice(0, 10)}` : null,
        row.timeline?.expires_at ? `期限 ${row.timeline.expires_at.slice(0, 10)}` : null,
      ].filter(Boolean);
      text.textContent = [...row.content].slice(0, 240).join("");
      const meta = document.createElement("small");
      meta.textContent = [...new Set(metadata)].join("・");
      text.append(meta);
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
          row.timeline?.occurred_at ? localTime(row.timeline.occurred_at).replace("T", " ") : null,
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
    if (!response.ok) {
      if (response.status === 409 && method === "PATCH") {
        const detail: unknown = await response.json().catch(() => null);
        if (isRecord(detail) && isRecord(detail["detail"]) && detail["detail"]["code"] === "duplicate_memory")
          throw new Error("duplicate_memory");
      }
      throw new HttpFailure(response.status);
    }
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
    this.dates.setBusy(disabled);
    const locked = [
      "[data-consolidation-remote]",
      "[data-consolidation-suggest]",
      "[data-discovery-id]",
      "[data-consolidation-draft]",
      "[data-consolidation-dismiss]",
    ].join(", ");
    for (const control of this.host.querySelectorAll<HTMLElement>(locked)) {
      control.toggleAttribute("disabled", disabled);
    }
    // The one-shot grant follows these source revisions, not a hidden checkbox.
    // Manual selection, suggested groups and refreshes all pass here before propose().
    const stamp = this.items.filter(row => this.selected.has(row.id))
      .map(row => `${row.id}:${row.revision}`).sort().join(",");
    if (stamp !== this.draftSourceStamp) {
      this.draftSourceStamp = stamp;
      this.el<HTMLInputElement>("[data-consolidation-remote]").checked = false;
    }
    const tooFew = this.el<HTMLElement>("[data-consolidation-tools]").hasAttribute("hidden");
    for (const check of this.host.querySelectorAll<HTMLInputElement>("[data-memory-source-id]")) {
      check.disabled = disabled || tooFew || (!check.checked && this.selected.size >= 5);
    }
    for (const button of this.suggestButtons) button.disabled = disabled;
    for (const button of this.discoveryButtons) button.disabled = disabled;
    this.el<HTMLButtonElement>("[data-discovery-search]").disabled = disabled || this.discoveryRecords().length < 2;
    this.el<HTMLElement>("[data-consolidation-action]").hidden = this.selected.size < 2;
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
