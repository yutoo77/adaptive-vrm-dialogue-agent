import { record, SCENE_LABELS } from "../dialogue/AdaptiveStage";
import { occasion, policyLead, policySummary } from "./notebookPresentation";
import { PolicyPaper } from "./PolicyPaper";
import { icon } from "./icons";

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
  readonly previousValue?: string;
  readonly automatic?: boolean;
  readonly supportCount?: number;
  readonly tentativeSupportCount?: number;
}

export interface BehaviorReflectionSnapshot {
  readonly enabled: boolean;
  readonly automatic?: boolean;
  readonly automaticNotice?: string;
  readonly observations: readonly BehaviorEvidence[];
  readonly evidence: readonly BehaviorEvidence[];
  readonly hypotheses: readonly BehaviorHypothesis[];
  readonly policies: readonly BehaviorPolicy[];
}

const ID = /^[a-zA-Z0-9_-]{8,96}$/u;
const MAX_ROWS = 96;
const FETCH_MS = 8000;
const LABELS: Readonly<Record<string, string>> = {
  speech_rate: "話す速さ", cadence: "文の間合い", speech_pause: "文の間合い", motion: "動きの強さ",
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
  enable: "この会話の記録を始めました。", disable: "記録を止め、未保存の感想を破棄しました。",
  save_evidence: "感想を保存しました。", delete_evidence: "感想を削除しました。",
  reflect: "感想を確認しました。", approve: "この場面の調整を保存しました。",
  hold: "変更せずに保留しました。", reject: "変更せずに見送りました。", rollback: "調整を解除しました。",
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
  const previous = step(item?.["previous_value"]);
  const support = item?.["support_count"], tentative = item?.["tentative_support_count"];
  const counts = typeof support === "number" && Number.isInteger(support) && support >= 0 && support <= MAX_ROWS
    && typeof tentative === "number" && Number.isInteger(tentative) && tentative >= 0 && tentative <= support
    ? { supportCount: support, tentativeSupportCount: tentative } : {};
  return identity && choice !== null && typeof enabled === "boolean" && typeof revisable === "boolean"
    ? { ...identity, value: choice, enabled, revisable,
      ...counts,
      ...(item?.["has_previous"] === true ? { has_previous: true } : {}),
      ...(item?.["has_previous"] === true && previous !== null ? { previousValue: previous } : {}),
      ...(item?.["automatic"] === true ? { automatic: true } : {}),
    } : null;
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
    ? { enabled: payload["enabled"], observations, evidence, hypotheses, policies,
      ...(payload["automatic"] === true ? { automatic: true } : {}),
      ...(shortText(payload["automatic_notice"]) ? { automaticNotice: payload["automatic_notice"] } : {}),
    } : null;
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

export function adjustmentPresentation(policy: BehaviorPolicy) {
  const when = occasion(policy.scene as keyof typeof SCENE_LABELS);
  const value = applied(policy, policy.value);
  let text = value;
  if (policy.facet === "speech_rate") {
    if (value === "既定" || value === "設定どおり") text = "設定どおりの速さで話す";
    else if (value === "少し速め") text = "少し速めに話す";
    else if (!value.endsWith("話す") && !value.endsWith("使う")) text += "話す";
  } else if (policy.facet === "explanation") {
    if (value.endsWith("から")) text += "始める";
    else if (value === "指定なし") text = "説明の順序は決めない";
  } else if (policy.facet === "motion") {
    text = value === "通常" ? "いつものしぐさにする" : "しぐさを" + (value === "豊かに" ? value : value + "に") + "する";
  } else if (policy.facet === "cadence") {
    if (value === "追加なし") text = "間を追加しない";
    else if (value.endsWith("間")) text = "文と文の間に" + value + "を置く";
  } else text = label(policy.facet) + "：" + value;
  return { when, text };
}

export function learnedAdjustment(policy: BehaviorPolicy): string {
  const { when, text } = adjustmentPresentation(policy);
  return when + "は" + text;
}

/** The browser cannot infer the parent of a policy from a list of inactive rows. */
export function rollbackPresentation(policy: BehaviorPolicy) {
  const facet = label(policy.facet);
  const title = adjustmentPresentation(policy).when + "の" + facet;
  const short = (value: string) => {
    const text = applied(policy, value);
    if (policy.facet === "speech_rate" && ["既定", "設定どおり"].includes(text)) return "設定どおりの速さ";
    return text;
  };
  const previous = policy.previousValue === undefined ? null : short(policy.previousValue);
  const open = previous === null ? "この調整を解除" : policy.facet === "speech_rate" ? "前の速さに戻す" : "前の調整に戻す";
  return { title, current: short(policy.value), previous, open };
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
  private readonly policies: HTMLElement;
  private readonly manual: HTMLElement;
  private readonly status: HTMLElement;
  private readonly retry: HTMLButtonElement;
  private readonly paper: PolicyPaper;
  private readonly settings: HTMLDialogElement | null;
  private readonly page: HTMLElement;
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
    this.policies = root.querySelector<HTMLElement>("#behavior-policies")!;
    this.manual = root.querySelector<HTMLElement>("#manual-behavior-actions")!;
    this.status = root.querySelector<HTMLElement>("#behavior-reflection-status")!;
    this.settings = root.querySelector<HTMLDialogElement>("#settings-dialog");
    this.page = this.panel.closest<HTMLElement>("[role=tabpanel]")!;
    this.paper = new PolicyPaper(this.page, this.events.signal);
    this.retry = this.page.querySelector<HTMLButtonElement>("#policy-retry")!;
    this.retry.addEventListener("click", () => { void this.refresh(); }, { signal: this.events.signal });
    this.visibility = new MutationObserver(() => this.checkVisibility());
    if (this.settings) this.visibility.observe(this.settings, { attributes: true, attributeFilter: ["open"] });
    this.visibility.observe(this.page, { attributes: true, attributeFilter: ["hidden"] });
  }

  public setDialogueBusy(busy: boolean): void {
    this.dialogueBusy = busy;
    this.updateButtons();
    if (!busy && this.isVisible()) void this.refresh();
  }

  public onTurnCommitted(): void { if (this.isVisible() && !this.dialogueBusy) void this.refresh(); }

  public pauseAutomatic(): void {
    const session = this.sessionId();
    if (!ID.test(session) || this.events.signal.aborted) return;
    void this.fetchImpl(`/api/dialogue/sessions/${encodeURIComponent(session)}/behavior-reflection`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      signal: AbortSignal.any([this.events.signal, AbortSignal.timeout(FETCH_MS)]),
      body: JSON.stringify({ action: "pause_automatic" }),
    }).catch(() => undefined);
  }

  public reset(): void {
    this.pending?.controller.abort();
    this.pending = null;
    this.refreshRequested = false;
    this.status.textContent = "";
    this.retry.hidden = true;
    this.paper.reset();
    this.clearRows();
    if (this.isVisible()) void this.refresh();
  }

  public dispose(): void {
    this.events.abort();
    this.visibility.disconnect();
    this.pending?.controller.abort();
    this.pending = null;
    this.clearRows();
  }

  private clearRows(): void {
    this.snapshot = null;
    this.content.replaceChildren();
    this.manual.replaceChildren();
    this.policies.replaceChildren();
    this.manual.closest("details")?.removeAttribute("data-recording");
  }

  private isVisible(): boolean { return (this.settings?.open ?? true) && !this.page.hidden; }

  private checkVisibility(): void {
    const visible = this.isVisible();
    if (visible && !this.wasVisible) void this.refresh();
    if (!visible && this.pending && !this.pending.mutation) {
      this.pending.controller.abort();
      this.pending = null;
      this.refreshRequested = false;
    }
    if (!visible) {
      this.paper.reset();
      if (!this.pending) this.clearRows();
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
    const restoring = action === "rollback" ? this.snapshot?.policies.find(item => item.id === target) : undefined;
    const retrying = !this.retry.hidden;
    this.retry.hidden = true;
    const active = document.activeElement;
    const actionKey = active instanceof HTMLButtonElement && this.page.contains(active) ? active.dataset["actionKey"] : null;
    this.pending = current;
    this.updateButtons();
    if (!this.snapshot || action) this.status.textContent = "確認中…";
    let stale = false;
    let rolledBack = false;
    const endpoint = `/api/dialogue/sessions/${encodeURIComponent(session)}/behavior-reflection`;
    try {
      const response = await this.fetchImpl(endpoint, {
        signal: AbortSignal.any([current.controller.signal, AbortSignal.timeout(FETCH_MS)]),
        ...(action ? {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action, ...(target ? { target_id: target } : {}) }),
        } : {}),
      });
      if (this.pending !== current || session !== this.sessionId()) return;
      if (!response.ok) {
        stale = Boolean(action && (response.status === 409 || response.status === 410));
        if (!stale) {
          this.clearRows();
          this.retry.hidden = false;
          if (restoring) this.paper.failedRead(rollbackPresentation(restoring).title);
        }
        this.status.textContent = stale ? "根拠や会話が変わったため反映しませんでした。" :
          response.status === 404 ? "感想からの調整は現在利用できません。" :
            action ? "変更結果を確認できませんでした。" : "現在の調整を取得できませんでした。";
        return;
      }
      let snapshot = parseBehaviorReflection(await response.json());
      if (this.pending !== current || session !== this.sessionId()) return;
      if (!snapshot) throw new Error("Unreadable adjustment");
      if (action === "rollback") {
        // Neither has_previous nor a different active row proves which policy was restored.
        rolledBack = true;
        this.onPolicyChange();
        const latest = await this.fetchImpl(endpoint, {
          cache: "no-store", signal: AbortSignal.any([current.controller.signal, AbortSignal.timeout(FETCH_MS)]),
        });
        snapshot = latest.ok ? parseBehaviorReflection(await latest.json()) : null;
        if (this.pending !== current || session !== this.sessionId()) return;
        if (!snapshot) throw new Error("Unavailable post-rollback state");
      }
      this.snapshot = snapshot;
      if (retrying) this.paper.reset();
      this.render();
      if (action === "reflect" || action === "save_evidence") {
        // Keep the settings trail intact: Back returns to the manual session.
        if (this.settings && !this.settings.hasAttribute("data-notebook")) {
          if (this.isVisible()) this.panel.dispatchEvent(new CustomEvent("paper-evidence", { bubbles: true }));
        } else this.panel.open = true;
      }
      // Do not replace a stale-write notice with a success message during the read-only refresh.
      if (action) this.status.textContent = RESULT[action];
      else if (retrying) this.status.textContent = "現在の調整を確認しました。";
      else if (!keepNotice || this.status.textContent === "確認中…") this.status.textContent = "";
      if (retrying) this.status.focus();
      if (action === "approve" || action === "delete_evidence") this.onPolicyChange();
    } catch {
      if (this.pending === current && session === this.sessionId()) {
        this.clearRows();
        this.retry.hidden = false;
        if (rolledBack) {
          const result = document.createElement("strong");
          result.textContent = RESULT.rollback;
          this.status.replaceChildren(result, "現在の調整を取得できませんでした。");
        } else {
          this.status.textContent = action ? "変更結果を確認できませんでした。" : "記録を取得できませんでした。";
        }
        if (restoring) this.paper.failedRead(rollbackPresentation(restoring).title);
      }
    } finally {
      if (this.pending === current) {
        this.pending = null;
        this.updateButtons();
        if (!this.isVisible()) this.clearRows();
        if (actionKey && this.isVisible() && (document.activeElement === document.body || document.activeElement === active)) {
          const next = [...this.page.querySelectorAll<HTMLButtonElement>("button[data-action-key]")]
            .find((item) => item.dataset["actionKey"] === actionKey);
          const manual = action === "enable" || action === "disable"
            ? this.manual.querySelector<HTMLButtonElement>("button") : null;
          const target = action === "reflect" || action === "save_evidence"
            ? this.panel.querySelector("summary") : next ?? manual;
          (target?.getClientRects().length ? target : this.status).focus();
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
    const expanded = new Map([...this.policies.querySelectorAll("details.learned-actions[open]")].map(entry =>
      [entry.getAttribute("data-policy-id"), Boolean(entry.querySelector(".policy-source[open]"))]));
    this.policies.replaceChildren();
    this.content.replaceChildren();
    for (const policy of data.policies.filter(item => item.enabled)) {
      const row = document.createElement("details");
      row.className = "policy-row policy-entry learned-actions";
      row.dataset["policyId"] = policy.id;
      row.dataset["title"] = label(policy.facet);
      row.open = expanded.has(policy.id);
      const { when, text } = adjustmentPresentation(policy);
      row.append(policySummary(when, text), policyLead(when, text));
      const source = document.createElement("details");
      source.className = "policy-source";
      source.open = expanded.get(policy.id) === true;
      const title = document.createElement("summary");
      title.textContent = "調整のきっかけ";
      source.append(title);
      source.append(paragraph(policy.automatic ? "感想からの調整" : "自分で選んだ調整"));
      if (policy.supportCount) {
        const weak = policy.tentativeSupportCount ? `（弱い手がかり ${policy.tentativeSupportCount}件）` : "";
        source.append(paragraph(`きっかけになった感想 ${policy.supportCount}件${weak}`));
      }
      // The server supplies counts, not the evidence IDs for an adjustment.
      // Show the full history separately, without claiming every rating led to it.
      if (data.evidence.length) {
        const history = document.createElement("button");
        history.type = "button";
        history.textContent = "すべての感想を見る";
        history.addEventListener("click", () => this.paper.leaveFor(this.panel));
        source.append(history);
      }
      row.append(source);
      if (policy.revisable) row.append(this.rollback(policy));
      this.policies.append(row);
    }
    if (data.automaticNotice) this.content.append(paragraph(data.automaticNotice));
    const known = new Map([...data.observations, ...data.evidence].map((item) => [item.id, item]));
    if (data.hypotheses.length) this.section("接し方の提案", data.hypotheses.map((item) => this.hypothesisCard(item, known)));
    if (data.evidence.length) this.section("保存した感想", data.evidence.map((item) => {
      const card = this.evidenceCard(item);
      card.append(this.removeEvidence(item));
      return card;
    }));
    const inactive = data.policies.filter(item => !item.enabled);
    if (inactive.length) this.section("利用停止中", inactive.map(item => paragraph(learnedAdjustment(item))));
    this.manual.closest("details")?.toggleAttribute("data-recording", data.enabled);
    const controls = document.createElement("div");
    controls.className = "vision-actions";
    controls.append(data.enabled ? this.button("disable", "一時記録を停止") : this.button("enable", "この会話で記録する"));
    if (data.enabled && data.evidence.length) controls.append(this.button("reflect", "保存した感想から候補を作る"));
    this.manual.replaceChildren(controls);
    if (data.enabled) this.manual.append(paragraph("記録を止めると未保存の感想は消えます。自動学習の設定は変わりません。"));
    if (data.enabled) for (const item of data.observations) {
      const card = this.evidenceCard(item);
      if (item.quote) card.append(paragraph(`発言：「${item.quote}」`));
      card.append(this.button("save_evidence", "この感想を保存", item.id));
      this.manual.append(card);
    }
  }

  private rollback(policy: BehaviorPolicy): HTMLElement {
    const { title, current, previous, open } = rollbackPresentation(policy);
    const form = document.createElement("div");
    form.dataset["title"] = title;
    if (previous !== null) {
      for (const [name, value] of [["今", current], ["戻すと", previous]] as const) {
        const line = document.createElement("p");
        line.className = "policy-comparison";
        const term = document.createElement("span");
        term.textContent = name;
        line.append(term, value);
        form.append(line);
      }
    } else {
      const ask = paragraph("「" + current + "」を解除しますか？");
      ask.className = "policy-question";
      const subject = policy.facet === "speech_rate" ? "速さ" : label(policy.facet);
      form.append(ask, paragraph("解除後の" + subject + "はまだ分かりません。"));
    }
    return this.confirm(open, form, this.button("rollback", previous === null ? "解除する" : "元に戻す", policy.id));
  }

  private removeEvidence(item: BehaviorEvidence): HTMLElement {
    const form = document.createElement("div");
    form.append(paragraph("この感想は元に戻せません。関連する調整も無効になることがあります。"));
    const submit = this.button("delete_evidence", "削除", item.id);
    submit.className = "is-danger";
    return this.confirm("この感想を削除", form, submit, true);
  }

  private confirm(label: string, form: HTMLElement, submit: HTMLButtonElement, remove = false): HTMLElement {
    const open = document.createElement("button");
    open.type = "button";
    if (remove) {
      open.innerHTML = icon("trash");
      open.dataset["roomHint"] = "above";
      open.setAttribute("aria-label", label);
    } else open.textContent = label;
    form.className = "policy-confirm";
    form.hidden = true;
    const cancel = document.createElement("button");
    cancel.type = "button";
    cancel.textContent = "やめる";
    form.append(cancel, submit);
    const toggle = (visible: boolean) => {
      form.hidden = !visible;
      open.hidden = visible;
      this.paper.sync();
      if (!visible && remove) this.paper.restoreEvidencePosition();
      (visible ? cancel : open).focus();
    };
    open.addEventListener("click", () => toggle(true));
    cancel.addEventListener("click", () => toggle(false));
    const fragment = document.createElement("div");
    fragment.className = "policy-action";
    fragment.append(open, form);
    return fragment;
  }

  private evidenceCard(item: BehaviorEvidence): HTMLElement {
    const card = document.createElement("div");
    card.className = "policy-row";
    const description = document.createElement("div");
    const source = document.createElement("small");
    source.textContent = scopeLabel(item);
    const value = document.createElement("p");
    value.textContent = `${applied(item, item.observed)} → ${feedback(item)}`;
    description.append(source, value);
    card.append(description);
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

  private section(title: string, children: HTMLElement[]): void {
    const section = document.createElement("section");
    const heading = document.createElement("h4");
    heading.textContent = title;
    section.append(heading, ...children);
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
    for (const container of [this.content, this.manual, this.policies]) {
      for (const element of container.querySelectorAll<HTMLButtonElement>("button[data-action-key]")) {
        element.disabled = this.dialogueBusy || Boolean(this.pending);
      }
    }
  }
}
