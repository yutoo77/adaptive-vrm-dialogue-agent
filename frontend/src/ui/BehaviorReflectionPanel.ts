import { record, SCENE_LABELS } from "../dialogue/AdaptiveStage";

type FetchLike = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;
type Action = "enable" | "disable" | "save_evidence" | "delete_evidence" | "reflect" | "approve" | "hold" | "reject" | "rollback";

interface Scope {
  readonly id: string;
  readonly scene: string;
  readonly facet: string;
}

export interface BehaviorEvidence extends Scope {
  readonly observed: string;
  readonly valuation: string;
  readonly quote?: string;
}

export interface BehaviorHypothesis extends Scope {
  readonly current: string;
  readonly proposed: string | null;
  readonly status: string;
  readonly support: readonly string[];
  readonly opposition: readonly string[];
  readonly uncertainty: string;
  readonly base_policy_id?: string;
}

interface BehaviorPolicy extends Scope {
  readonly value: string;
  readonly enabled: boolean;
  readonly revisable: boolean;
  readonly has_previous?: boolean;
}

export interface BehaviorReflectionSnapshot {
  readonly enabled: boolean;
  readonly observations: readonly BehaviorEvidence[];
  readonly evidence: readonly BehaviorEvidence[];
  readonly hypotheses: readonly BehaviorHypothesis[];
  readonly policies: readonly BehaviorPolicy[];
}

const ID = /^[a-zA-Z0-9_-]{8,96}$/u;
const MAX_ROWS = 96;
const FETCH_MS = 8000;
const LABELS: Readonly<Record<string, string>> = {
  speech_rate: "話速", cadence: "文の間合い", speech_pause: "文の間合い", motion: "動きの強さ",
  explanation: "説明の進め方", support: "相談への接し方", detail: "説明の詳しさ",
  faster_speech: "少し速く話す", slower_speech: "少しゆっくり話す", normal_speech: "今の話速設定を使う",
  brief_pause: "文と文の間を少し空ける", unhurried: "文と文の間を長めに空ける", no_extra_pause: "間を追加しない",
  example_first: "具体例から", concept_first: "全体像から", small_steps: "小さな手順に分ける",
  listen_first: "まず話を聞く", compare_options: "選択肢を整理する",
  less: "控えめ", normal: "通常", more: "豊かに", helpful: "合っていた", unhelpful: "合わなかった",
  positive: "合っていた", negative: "合わなかった", neutral: "評価なし",
  pending: "未承認", candidate: "未承認", held: "保留中", approved: "承認済み", rejected: "見送り", rolled_back: "取り消し済み",
  insufficient: "根拠不足", conflict: "賛否が割れています", at_boundary: "調整範囲の端", neutral_keep: "変更しません",
  too_many: "根拠が多く判断を保留", blocked: "既に登録した方針を優先", None: "未確認",
};
const RESULT: Readonly<Record<Action, string>> = {
  enable: "この会話の記録を始めました。", disable: "収集を停止し、未保存の観測を破棄しました。",
  save_evidence: "選んだ根拠を保存しました。", delete_evidence: "選んだ根拠を削除しました。",
  reflect: "保存した根拠から提案を確認しました。", approve: "この場面の方針を承認しました。",
  hold: "変更せずに保留しました。", reject: "変更せずに見送りました。", rollback: "この方針を取り消しました。",
};
const LADDER: Readonly<Record<string, readonly [string, string, string]>> = {
  explanation: ["全体像から", "順序を指定しない", "具体例から"],
  speech_rate: ["少しゆっくり", "設定どおり", "少し速く"],
  cadence: ["間を追加しない", "文と文の間を少し空ける", "文と文の間を長めに空ける"],
  motion: ["控えめ", "通常", "豊かに"],
};
const VALUATION: Readonly<Record<string, Readonly<Record<string, string>>>> = {
  explanation: { keep: "この順序が分かりやすい" },
  speech_rate: { less: "もっとゆっくり", more: "もっと速く", keep: "ちょうどよい" },
  cadence: { less: "もっと短い間", more: "もっと長い間", keep: "ちょうどよい" },
  motion: { less: "もっと控えめに", more: "もっと豊かに", keep: "ちょうどよい" },
};

function shortText(value: unknown, cap = 280): value is string {
  return typeof value === "string" && value.length <= cap && value.trim().length > 0;
}

function step(value: unknown): string | null {
  if (value === 0 || value === 1 || value === 2) return String(value);
  return shortText(value, 60) ? value : null;
}

function scope(value: Record<string, unknown>): Scope | null {
  const id = value["id"], scene = value["scene"], facet = value["facet"];
  return typeof id === "string" && ID.test(id) && typeof scene === "string" && Object.hasOwn(SCENE_LABELS, scene)
    && shortText(facet, 60) ? { id, scene, facet } : null;
}

function evidenceRow(value: unknown, includeQuote: boolean): BehaviorEvidence | null {
  const item = record(value);
  const identity = item && scope(item);
  const observed = step(item?.["observed"]), valuation = item?.["valuation"], quote = item?.["quote"];
  return identity && observed !== null && shortText(valuation, 60)
    ? { ...identity, observed, valuation, ...(includeQuote && shortText(quote) ? { quote } : {}) } : null;
}

function statements(value: unknown): string[] | null {
  return Array.isArray(value) && value.length <= 12 && value.every((piece) => shortText(piece)) ? [...value] : null;
}

function hypothesisRow(value: unknown): BehaviorHypothesis | null {
  const item = record(value);
  const identity = item && scope(item);
  const current = step(item?.["current"]), raw = item?.["proposed"], proposed = step(raw), status = item?.["status"];
  const support = statements(item?.["support"]), opposition = statements(item?.["opposition"]);
  const uncertainty = item?.["uncertainty"], base = item?.["base_policy_id"];
  return identity && current !== null && (raw === null || proposed !== null) && shortText(status, 40) && support && opposition
    && typeof uncertainty === "string" && uncertainty.length <= 280 ? {
      ...identity, current, proposed, status, support, opposition, uncertainty,
      ...(typeof base === "string" && ID.test(base) ? { base_policy_id: base } : {}),
    } : null;
}

function policyRow(value: unknown): BehaviorPolicy | null {
  const item = record(value);
  const identity = item && scope(item);
  const choice = step(item?.["value"]), enabled = item?.["enabled"], revisable = item?.["revisable"];
  return identity && choice !== null && typeof enabled === "boolean" && typeof revisable === "boolean"
    ? { ...identity, value: choice, enabled, revisable, ...(item?.["has_previous"] === true ? { has_previous: true } : {}) } : null;
}

export function parseBehaviorReflection(value: unknown): BehaviorReflectionSnapshot | null {
  const payload = record(value);
  if (!payload || typeof payload["enabled"] !== "boolean") return null;
  const items = <T>(key: string, parse: (entry: unknown) => T | null): T[] | null => {
    const list = payload[key];
    return Array.isArray(list) && list.length <= MAX_ROWS
      ? list.map(parse).filter((entry): entry is T => entry !== null) : null;
  };
  const observations = items("observations", (entry) => evidenceRow(entry, true));
  const evidence = items("evidence", (entry) => evidenceRow(entry, false));
  const hypotheses = items("hypotheses", hypothesisRow), policies = items("policies", policyRow);
  return observations && evidence && hypotheses && policies
    ? { enabled: payload["enabled"], observations, evidence, hypotheses, policies } : null;
}

function label(key: string): string {
  return Object.hasOwn(LABELS, key) ? LABELS[key]! : key;
}

function scopeLabel(scope: Scope): string {
  return (SCENE_LABELS[scope.scene as keyof typeof SCENE_LABELS] ?? "その他") + "：" + label(scope.facet);
}

function applied(scope: Scope, value: string): string {
  const index = value === "0" ? 0 : value === "1" ? 1 : value === "2" ? 2 : null;
  return (index === null || !Object.hasOwn(LADDER, scope.facet) ? undefined : LADDER[scope.facet]?.[index]) ?? label(value);
}

function feedback(item: BehaviorEvidence): string {
  const table = Object.hasOwn(VALUATION, item.facet) ? VALUATION[item.facet] : undefined;
  return table && Object.hasOwn(table, item.valuation) ? table[item.valuation]! : label(item.valuation);
}

function paragraph(text: string): HTMLParagraphElement {
  const paragraph = document.createElement("p");
  paragraph.className = "persistent-memory-note";
  paragraph.textContent = text;
  return paragraph;
}

/** Settings-only. The server owns approval and dependency checks; no browser storage or optimistic save. */
export class BehaviorReflectionPanel {
  private readonly events = new AbortController();
  private readonly panel: HTMLDetailsElement;
  private readonly content: HTMLElement;
  private readonly status: HTMLElement;
  private readonly settings: HTMLDialogElement | null;
  private readonly memoryTab: HTMLElement | null;
  private readonly visibility: MutationObserver;
  private pending: { readonly controller: AbortController; readonly mutation: boolean } | null = null;
  private snapshot: BehaviorReflectionSnapshot | null = null;
  private dialogueBusy = false;
  private wasVisible = false;
  private refreshRequested = false;

  public constructor(
    root: HTMLElement,
    private readonly sessionId: () => string,
    private readonly onPolicyChange: () => void = () => {},
    private readonly fetchImpl: FetchLike = globalThis.fetch.bind(globalThis),
  ) {
    this.panel = root.querySelector<HTMLDetailsElement>("#behavior-reflection-panel")!;
    this.content = root.querySelector<HTMLElement>("#behavior-reflection-current")!;
    this.status = root.querySelector<HTMLElement>("#behavior-reflection-status")!;
    this.settings = root.querySelector<HTMLDialogElement>("#settings-dialog");
    this.memoryTab = root.querySelector<HTMLElement>("#settings-memory");
    this.panel.addEventListener("toggle", () => { this.checkVisibility(); }, { signal: this.events.signal });
    this.visibility = new MutationObserver(() => this.checkVisibility());
    if (this.settings) this.visibility.observe(this.settings, { attributes: true, attributeFilter: ["open"] });
    if (this.memoryTab) this.visibility.observe(this.memoryTab, { attributes: true, attributeFilter: ["hidden"] });
  }

  public setDialogueBusy(busy: boolean): void {
    this.dialogueBusy = busy;
    this.updateButtons();
    if (!busy && this.isVisible()) void this.refresh();
  }

  public onTurnCommitted(): void { if (this.isVisible() && !this.dialogueBusy) void this.refresh(); }

  public reset(): void {
    this.pending?.controller.abort();
    this.pending = null;
    this.snapshot = null;
    this.refreshRequested = false;
    this.status.textContent = "";
    this.content.replaceChildren();
    if (this.isVisible()) void this.refresh();
  }

  public dispose(): void {
    this.events.abort();
    this.visibility.disconnect();
    this.pending?.controller.abort();
    this.pending = null;
    this.snapshot = null;
    this.content.replaceChildren();
  }

  private isVisible(): boolean { return this.panel.open && (this.settings?.open ?? true) && !(this.memoryTab?.hidden); }

  private checkVisibility(): void {
    const visible = this.isVisible();
    if (visible && !this.wasVisible) void this.refresh();
    if (!visible && this.pending && !this.pending.mutation) {
      this.pending.controller.abort();
      this.pending = null;
      this.refreshRequested = false;
    }
    this.wasVisible = visible;
  }

  private refresh(keepNotice = false): Promise<void> {
    if (this.pending) { this.refreshRequested = true; return Promise.resolve(); }
    return this.request(undefined, undefined, keepNotice);
  }

  private async request(action?: Action, target?: string, keepNotice = false): Promise<void> {
    const session = this.sessionId();
    if (this.events.signal.aborted || this.pending || (action && this.dialogueBusy) || !ID.test(session)) return;
    const current = { controller: new AbortController(), mutation: Boolean(action) };
    const active = document.activeElement;
    const actionKey = active instanceof HTMLButtonElement && this.content.contains(active) ? active.dataset["actionKey"] : null;
    this.pending = current;
    this.updateButtons();
    if (!this.snapshot || action) this.status.textContent = "確認中…";
    let stale = false;
    try {
      const response = await this.fetchImpl(`/api/dialogue/sessions/${encodeURIComponent(session)}/behavior-reflection`, {
        signal: AbortSignal.any([current.controller.signal, AbortSignal.timeout(FETCH_MS)]),
        ...(action ? {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action, ...(target ? { target_id: target } : {}) }),
        } : {}),
      });
      if (this.pending !== current || session !== this.sessionId()) return;
      if (!response.ok) {
        stale = Boolean(action && (response.status === 409 || response.status === 410));
        this.status.textContent = stale ? "根拠や会話が変わったため反映しませんでした。" :
          response.status === 404 ? "行動の振り返りは現在利用できません。" : "操作を完了できませんでした。";
        return;
      }
      const snapshot = parseBehaviorReflection(await response.json());
      if (this.pending !== current || session !== this.sessionId()) return;
      if (!snapshot) { this.status.textContent = "確認できる形式の記録がありません。"; return; }
      this.snapshot = snapshot;
      this.render();
      // Do not replace a stale-write notice with a success message during the read-only refresh.
      if (action) this.status.textContent = RESULT[action];
      else if (!keepNotice || this.status.textContent === "確認中…") this.status.textContent = "";
      if (action === "approve" || action === "rollback" || action === "delete_evidence") this.onPolicyChange();
    } catch {
      if (this.pending === current && session === this.sessionId()) {
        this.status.textContent = action ? "結果を確認できません。開き直して状態を確認してください。" : "記録を取得できませんでした。";
      }
    } finally {
      if (this.pending === current) {
        this.pending = null;
        this.updateButtons();
        if (actionKey && this.isVisible() && (document.activeElement === document.body || this.panel.contains(document.activeElement))) {
          const next = [...this.content.querySelectorAll("button")].find((item) => item.dataset["actionKey"] === actionKey);
          if (next) next.focus();
          else this.panel.querySelector("summary")?.focus();
        }
        if ((stale || this.refreshRequested) && this.isVisible() && session === this.sessionId()) {
          void this.refresh(stale || Boolean(action));
        }
        this.refreshRequested = false;
      }
    }
  }

  private render(): void {
    const data = this.snapshot;
    if (!data) return;
    const controls = document.createElement("div");
    controls.className = "vision-actions";
    controls.append(data.enabled ? this.button("disable", "一時記録を停止") : this.button("enable", "この会話で記録する"));
    if (data.enabled && data.evidence.length) controls.append(this.button("reflect", "保存した根拠を振り返る"));
    const hint = paragraph(data.enabled
      ? "停止すると未保存の観測を破棄します。保存した根拠と方針は残ります。"
      : "一時記録は停止中。保存した根拠や方針はここで管理できます。");
    this.content.replaceChildren(controls, hint);
    if (data.enabled) this.section("今回の観測（未保存）", data.observations.map((item) => {
      const card = this.evidenceCard(item);
      if (item.quote) card.append(paragraph(`発言：「${item.quote}」`));
      card.append(this.button("save_evidence", "根拠を保存", item.id));
      return card;
    }), "この会話でまだ観測を取得していません。");
    if (data.evidence.length) this.section("保存した根拠", data.evidence.map((item) => {
      const card = this.evidenceCard(item);
      card.append(this.button("delete_evidence", "根拠を削除", item.id));
      return card;
    }));
    const known = new Map([...data.observations, ...data.evidence].map((item) => [item.id, item]));
    if (data.hypotheses.length) this.section("接し方の提案", data.hypotheses.map((item) => this.hypothesisCard(item, known)));
    if (data.policies.length) this.section("承認した方針", data.policies.map((item) => {
      const card = document.createElement("div");
      card.className = "reflection-card";
      card.append(paragraph(`${scopeLabel(item)} ／ ${applied(item, item.value)}${item.enabled ? "" : "（使用停止）"}`));
      if (item.enabled && item.revisable) {
        if (item.has_previous) card.append(paragraph("有効な前の方針があれば戻します。"));
        card.append(this.button("rollback", "この方針を取り消す", item.id));
      }
      return card;
    }));
  }

  private evidenceCard(item: BehaviorEvidence): HTMLElement {
    const card = document.createElement("div");
    card.className = "reflection-card";
    card.append(paragraph(`${scopeLabel(item)} ／ 実施：${applied(item, item.observed)} ／ 評価：${feedback(item)}`));
    return card;
  }

  private hypothesisCard(item: BehaviorHypothesis, known: ReadonlyMap<string, BehaviorEvidence>): HTMLElement {
    const card = document.createElement("div");
    card.className = "reflection-card";
    const evidenceLabels = (strings: readonly string[]): string => strings.map((source) => {
      const row = known.get(source);
      return row ? `${applied(row, row.observed)}（${feedback(row)}）` : ID.test(source) ? "取得できない根拠" : source;
    }).join("、") || "なし";
    card.append(
      paragraph(`${scopeLabel(item)} ／ ${label(item.status)}`),
      paragraph(item.proposed === null ? `現在：${applied(item, item.current)}` :
        `${applied(item, item.current)} → ${applied(item, item.proposed)}`),
      paragraph(`支持する根拠：${evidenceLabels(item.support)}`),
      paragraph(`反対の根拠：${evidenceLabels(item.opposition)}`),
    );
    if (item.uncertainty) card.append(paragraph(`まだ分からない点：${item.uncertainty}`));
    const unreviewed = item.status === "pending" || item.status === "candidate";
    if (item.proposed !== null && (unreviewed || item.status === "held")) {
      const controls = document.createElement("div");
      controls.className = "vision-actions";
      controls.append(this.button("approve", "この方針を承認", item.id));
      if (unreviewed) controls.append(this.button("hold", "保留する", item.id));
      controls.append(this.button("reject", "見送る", item.id));
      card.append(controls);
    }
    return card;
  }

  private section(title: string, children: HTMLElement[], empty?: string): void {
    const section = document.createElement("section");
    const heading = document.createElement("h3");
    heading.textContent = title;
    section.append(heading, ...children);
    if (!children.length && empty) section.append(paragraph(empty));
    this.content.append(section);
  }

  private button(action: Action, text: string, target?: string): HTMLButtonElement {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = text;
    button.dataset["actionKey"] = `${action}:${target ?? ""}`;
    button.disabled = this.dialogueBusy || Boolean(this.pending);
    button.addEventListener("click", () => { void this.request(action, target); }, { signal: this.events.signal });
    return button;
  }

  private updateButtons(): void {
    for (const element of this.content.querySelectorAll("button")) element.disabled = this.dialogueBusy || Boolean(this.pending);
  }
}
