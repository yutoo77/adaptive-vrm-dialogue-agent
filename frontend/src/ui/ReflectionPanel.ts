import {
  ADAPTATION_AXES, AXIS_LABELS, LEVEL_LABELS, SCENE_LABELS, parseAdaptivePolicy, record,
  type AdaptivePolicy, type AdaptationAxis, type Level,
} from "../dialogue/AdaptiveStage";
import { DIALOGUE_PURPOSES, type DialoguePurpose, type DialogueResponse, type PersistentMemoryItem } from "../dialogue/types";
import { reflectionProse } from "./reflectionProse";
import { policyLead, policySummary, wishPresentation } from "./notebookPresentation";

type Policies = Readonly<Partial<Record<DialoguePurpose, AdaptivePolicy>>>;
interface Ticket { readonly session: string; readonly request: string }
export interface ReflectionReviewCandidate {
  readonly index: number;
  readonly content: string;
  readonly evidence: string;
  readonly action: "remember" | "retire";
  readonly rules: readonly string[];
  readonly matches: readonly { id: string; content: string }[];
}

const ID = /^[0-9a-f]{32}$/u;
const SESSION = /^[A-Za-z0-9_-]{16,64}$/u;
const RULE_LEVELS = Object.keys(LEVEL_LABELS);

/** Only typed owner requests belong here, not generic likes or inferred memories. */
export function ownerWishes(items: readonly PersistentMemoryItem[]) {
  return items.filter(item => item.automatic_evidence?.origin === "owner_adaptation"
    && item.kind === "semantic" && item.facet === "preference").map(item => ({
    id: item.id, enabled: item.enabled !== false, content: item.content.replace(/^接し方：/u, ""),
    ...(item.revision === undefined ? {} : { revision: item.revision }),
  }));
}

/** A stored preference is eligible, never necessarily applied to the current turn.
 * The manual per-turn review still opts in to guidance, not to speech rate.
 */
export function policyUse(memory: boolean, dialogue: boolean, manual: boolean) {
  if (!memory) return { state: "off", label: "記憶の利用停止中" };
  if (dialogue) return { state: "eligible", label: "場面に応じて参照" };
  if (manual) return { state: "limited", label: "話す速さを除き参照" };
  return { state: "off", label: "会話での利用はオフ" };
}

export class ReflectionPanel {
  private readonly events = new AbortController();
  private readonly candidates: HTMLElement;
  private readonly status: HTMLElement;
  private readonly overview: HTMLElement;
  private readonly wishes: HTMLElement;
  private readonly pausedWishes: HTMLElement;
  private readonly useStatus: HTMLElement;
  private readonly toggle: HTMLInputElement;
  private pending: AbortController | null = null;
  private policyRequest: AbortController | null = null;
  private ticket: Ticket | null = null;
  private enabled = false;
  private policyOnlyEnabled = false;
  private dialogueEnabled = false;
  private memoryAllowed = true;
  private policies: Policies = {};
  private disposed = false;

  public constructor(
    root: HTMLElement,
    private readonly onEnable: (enabled: boolean) => void,
    private readonly onSaved: () => void,
  ) {
    this.candidates = root.querySelector<HTMLElement>("#reflection-candidates")!;
    this.status = root.querySelector<HTMLElement>("#reflection-status")!;
    this.overview = root.querySelector<HTMLElement>("#reflection-policy")!;
    this.wishes = root.querySelector<HTMLElement>("#owner-preferences")!;
    this.pausedWishes = root.querySelector<HTMLElement>("#paused-preferences")!;
    this.useStatus = root.querySelector<HTMLElement>("#policy-use-status")!;
    this.toggle = root.querySelector<HTMLInputElement>("#reflection-enabled")!;
    this.toggle.addEventListener("change", () => {
      this.enabled = this.toggle.checked;
      this.showUse();
      this.onEnable(this.enabled);
      if (!this.enabled) this.cancelReview();
      void this.refreshPolicies();
    }, { signal: this.events.signal });
  }

  public isEnabled(): boolean { return this.enabled; }

  public setOwnerPreferences(items: readonly PersistentMemoryItem[]): void {
    const dialog = this.wishes.closest("dialog");
    const expanded = new Map([this.wishes, this.pausedWishes].flatMap(group =>
      [...group.querySelectorAll(".wish-actions[open]")].map(entry =>
        [entry.getAttribute("data-revision-key"), Boolean(entry.querySelector(".policy-source[open]"))] as const)));
    this.wishes.replaceChildren();
    this.pausedWishes.replaceChildren();
    for (const item of ownerWishes(items)) {
      const actions = document.createElement("details");
      actions.className = "policy-row policy-entry wish-actions";
      actions.dataset["revisionKey"] = item.id + ":" + item.revision;
      actions.open = expanded.has(actions.dataset["revisionKey"]);
      const { when, text } = wishPresentation(item.content);
      actions.append(policySummary(when, text, !item.enabled), policyLead(when, text, !item.enabled));
      const group = document.createElement("div");
      group.className = "wish-actions-body";
      if (item.enabled) {
        const help = document.createElement("button");
        help.type = "button";
        help.className = "wish-hint";
        help.textContent = "会話で伝え直す";
        help.addEventListener("click", () => {
          if (!dialog?.open) return;
          // Focus the existing composer without changing its draft or sending a message.
          const input = dialog.closest(".app-shell")?.querySelector<HTMLTextAreaElement>("#dialogue-input");
          dialog.addEventListener("close", () => {
            if (!dialog.open && input && !input.disabled) input.focus();
          }, { once: true, signal: this.events.signal });
          dialog.close();
        });
        const how = document.createElement("button");
        how.type = "button";
        how.className = "wish-learning";
        how.textContent = "会話で希望を変えるには";
        how.addEventListener("click", () => {
          const learning = dialog?.querySelector<HTMLDetailsElement>("#policy-learning");
          if (!learning) return;
          actions.open = false;
          if (!learning.open) learning.querySelector("summary")?.click();
          (learning.querySelector<HTMLInputElement>("#auto-learn-adaptation:enabled")
            ?? learning.querySelector("summary"))?.focus();
        });
        group.append(help, how);
      }
      if (item.revision !== undefined) {
        const toggle = document.createElement("button");
        toggle.type = "button";
        toggle.textContent = item.enabled ? "利用停止" : "利用を再開";
        toggle.dataset["toggleWish"] = item.id;
        toggle.dataset["revision"] = String(item.revision);
        group.append(toggle);
      }
      const edit = document.createElement("button");
      edit.type = "button";
      edit.textContent = "記憶を編集";
      edit.setAttribute("aria-label", "記憶を編集：" + item.content);
      edit.addEventListener("click", () => {
        dialog?.dispatchEvent(new CustomEvent("edit-memory", { detail: item.id }));
      });
      group.append(edit);
      const source = document.createElement("details");
      source.className = "policy-source";
      source.open = expanded.get(actions.dataset["revisionKey"]) === true;
      const title = document.createElement("summary");
      title.textContent = "希望を伝えたとき";
      const full = document.createElement("p");
      full.textContent = item.content;
      source.append(title, full);
      const evidence = items.find(row => row.id === item.id)?.automatic_evidence;
      if (!evidence?.signals.length) title.textContent = "保存した内容";
      for (const signal of evidence?.signals ?? []) {
        if (signal.recorded_at && Number.isFinite(Date.parse(signal.recorded_at))) {
          const date = document.createElement("time");
          date.dateTime = signal.recorded_at;
          date.textContent = new Date(signal.recorded_at).toLocaleDateString("ja-JP", { dateStyle: "long" });
          source.append(date);
        }
        const quote = document.createElement("blockquote");
        quote.textContent = signal.quote;
        source.append(quote);
      }
      actions.append(source, group);
      (item.enabled ? this.wishes : this.pausedWishes).append(actions);
    }
    this.showUse();
  }

  /** Effective dialogue options, not the mere presence of a saved policy or a manual review ticket. */
  public setDialogueUse(memoryAllowed: boolean, enabled: boolean): void {
    this.dialogueEnabled = enabled;
    if (this.memoryAllowed !== memoryAllowed) {
      this.memoryAllowed = memoryAllowed;
      void this.refreshPolicies();
    }
    this.showUse();
  }

  private showUse(): void {
    const use = policyUse(this.memoryAllowed, this.dialogueEnabled, this.enabled);
    this.useStatus.textContent = use.state === "eligible" && this.pausedWishes.childElementCount
      ? "有効な項目だけを場面別に参照" : use.label;
    this.useStatus.dataset["state"] = use.state;
  }

  public setPolicyOnlyEnabled(enabled: boolean): void {
    if (this.policyOnlyEnabled === enabled) return;
    this.policyOnlyEnabled = enabled;
    void this.refreshPolicies();
  }

  public cached(scene: DialoguePurpose): AdaptivePolicy | undefined {
    return this.canReadPolicies() ? this.policies[scene] : undefined;
  }

  /** Sensor cue only: read freshly so a policy removed in another tab is not used. */
  public async freshForCue(scene: DialoguePurpose): Promise<AdaptivePolicy | undefined> {
    if (!this.canReadPolicies()) return undefined;
    try {
      const response = await fetch("/api/adaptation/policies", { signal: AbortSignal.timeout(400) });
      if (!response.ok || !this.canReadPolicies()) return undefined;
      const policy = parseAdaptivePolicy(record(await response.json())?.[scene]);
      return policy?.scene === scene && this.canReadPolicies() ? policy : undefined;
    } catch { return undefined; }
  }

  public async refreshPolicies(): Promise<void> {
    this.policyRequest?.abort();
    this.policyRequest = null;
    this.policies = {};
    this.overview.replaceChildren();
    if (!this.canReadPolicies()) return;
    const pending = new AbortController();
    this.policyRequest = pending;
    try {
      const res = await fetch("/api/adaptation/policies", { signal: pending.signal });
      if (this.policyRequest !== pending) return;
      if (!res.ok) throw Error("policy_unavailable");
      const payload = record(await res.json());
      if (this.policyRequest !== pending) return;
      if (!payload) throw Error("invalid_policy");
      const policies: Partial<Record<DialoguePurpose, AdaptivePolicy>> = {};
      const list = document.createElement("ul");
      for (const scene of DIALOGUE_PURPOSES) {
        const policy = parseAdaptivePolicy(payload[scene]);
        if (!policy || policy.scene !== scene) continue;
        policies[scene] = policy;
        const display = ADAPTATION_AXES.filter((axis) => {
          const common = policies.general;
          return (policy.sources[axis] === "approved" || policy.sources[axis] === "conflict")
            && (scene === "general" || !common || common[axis] !== policy[axis] || common.sources[axis] !== policy.sources[axis]);
        }).map((axis) => policy.sources[axis] === "conflict" ? AXIS_LABELS[axis] + "：希望が異なるため標準"
          : AXIS_LABELS[axis] + "：" + LEVEL_LABELS[policy[axis]]);
        if (!display.length) continue;
        const item = document.createElement("li");
        item.textContent = SCENE_LABELS[scene] + "： " + display.join("、");
        list.append(item);
      }
      this.policies = policies;
      if (list.childElementCount) {
        const detail = document.createElement("details");
        detail.className = "inner-tool-panel";
        const title = document.createElement("summary");
        title.textContent = "場面別のしぐさと説明量";
        detail.append(title, list);
        this.overview.replaceChildren(detail);
      }
    } catch {
      if (this.policyRequest === pending) this.overview.textContent = "場面別の設定を読み込めませんでした。";
    }
  }

  public cancelReview(): void {
    this.pending?.abort();
    this.pending = null;
    if (this.ticket) void fetch(this.path(this.ticket) + "/" + this.ticket.request, { method: "DELETE" }).catch(() => {});
    this.ticket = null;
    this.candidates.replaceChildren();
    this.status.textContent = "";
  }

  public async begin(response: DialogueResponse, performed: readonly string[]): Promise<void> {
    if (!this.enabled || !response.reflection_ready || this.disposed
        || !ID.test(response.request_id) || !SESSION.test(response.session_id)) return;
    this.cancelReview();
    const ticket = { session: response.session_id, request: response.request_id };
    const controller = new AbortController();
    this.ticket = ticket;
    this.pending = controller;
    this.status.textContent = "振り返っています…";
    try {
      const res = await fetch(this.path(ticket), {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          request_id: ticket.request,
          performed: [...new Set(performed.map((entry) => entry.toLowerCase()))]
            .filter((entry) => /^[a-z][a-z0-9_-]{0,31}$/u.test(entry)).slice(0, 6),
        }), signal: controller.signal,
      });
      if (this.ticket !== ticket) return;
      if (!res.ok) { this.status.textContent = "今回の振り返りは利用できませんでした。"; return; }
      const result = record(await res.json());
      if (this.ticket !== ticket) return;
      const candidates = Array.isArray(result?.["candidates"]) ? result["candidates"].slice(0, 6)
        .map((entry, index) => parseReflectionCandidate(entry, index))
        .filter((entry): entry is ReflectionReviewCandidate => entry !== null) : [];
      this.status.textContent = candidates.length ? "承認する候補を選べます。" : "今回は保存の候補がありません。";
      this.candidates.replaceChildren(...candidates.map((candidate) => this.card(ticket, candidate)));
    } catch {
      if (this.ticket === ticket) this.status.textContent = "振り返りに接続できませんでした。";
    } finally {
      if (this.pending === controller) this.pending = null;
    }
  }

  public dispose(): void {
    this.disposed = true;
    this.events.abort();
    this.cancelReview();
    this.policyRequest?.abort();
  }

  private path(ticket: Ticket): string {
    return "/api/dialogue/sessions/" + ticket.session + "/reflection";
  }

  private canReadPolicies(): boolean {
    return !this.disposed && (this.enabled || this.policyOnlyEnabled) && this.memoryAllowed;
  }

  private card(ticket: Ticket, candidate: ReflectionReviewCandidate): HTMLElement {
    const form = document.createElement("form");
    form.className = "reflection-card";
    const evidence = document.createElement("p");
    evidence.className = "persistent-memory-note";
    evidence.textContent = "発言：「" + candidate.evidence + "」";
    const edit = document.createElement("textarea");
    edit.setAttribute("aria-label", "振り返り候補を編集");
    edit.maxLength = 500;
    edit.rows = 2;
    edit.required = true;
    edit.value = candidate.content;
    edit.readOnly = candidate.action === "retire";
    const ruleNotes = document.createElement("p");
    ruleNotes.className = "persistent-memory-note";
    ruleNotes.textContent = "接し方に反映すること：" + candidate.rules.join(" ／ ");
    ruleNotes.hidden = candidate.rules.length === 0;
    const target = document.createElement("select");
    target.setAttribute("aria-label", "関連する記憶の扱い");
    target.append(new Option(candidate.action === "retire" ? "利用停止する記憶を選ぶ" : "別の記憶として追加", ""));
    for (const item of candidate.matches) {
      target.append(new Option((candidate.action === "retire" ? "利用停止：" : "記憶を置き換える：") + item.content, item.id));
    }
    target.hidden = candidate.matches.length === 0 && candidate.action !== "retire";
    target.required = candidate.action === "retire";
    const approve = document.createElement("button");
    approve.type = "submit";
    approve.textContent = candidate.action === "retire" ? "利用停止を承認" : "この候補を承認";
    approve.disabled = candidate.action === "retire" && candidate.matches.length === 0;
    const reject = document.createElement("button");
    reject.type = "button";
    reject.textContent = "見送る";
    reject.addEventListener("click", () => {
      form.remove();
      if (!this.candidates.childElementCount) this.cancelReview();
    });
    const actions = document.createElement("div");
    actions.className = "vision-actions";
    actions.append(approve, reject);
    form.append(reflectionProse(edit), ruleNotes, evidence, target, actions);
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      if (this.ticket !== ticket || (target.required && !target.value)) return;
      approve.disabled = true;
      void this.save(ticket, candidate, edit.value, target.value, form).finally(() => { approve.disabled = false; });
    });
    return form;
  }

  private async save(ticket: Ticket, candidate: ReflectionReviewCandidate, edit: string, replace: string, form: HTMLElement): Promise<void> {
    try {
      const res = await fetch(this.path(ticket) + "/approve", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          request_id: ticket.request, index: candidate.index,
          ...(edit === candidate.content ? {} : { edited_content: edit }),
          ...(replace ? { replace_id: replace } : {}),
        }),
      });
      if (this.ticket !== ticket) return;
      if (!res.ok) {
        const err = record(await res.json().catch(() => null));
        if (this.ticket === ticket) this.status.textContent = typeof err?.["detail"] === "string"
          ? err["detail"] : "承認できませんでした。";
        return;
      }
      form.remove();
      this.status.textContent = candidate.action === "retire" ? "利用を停止しました。" : "承認した内容を記憶に保存しました。";
      this.onSaved();
      void this.refreshPolicies();
    } catch {
      if (this.ticket === ticket) this.status.textContent = "保存先に接続できませんでした。";
    }
  }
}

export function parseReflectionCandidate(entry: unknown, index: number, matchLimit = 5): ReflectionReviewCandidate | null {
  const row = record(entry);
  if (!row || typeof row["content"] !== "string" || row["content"].length > 500
      || typeof row["evidence"] !== "string" || row["evidence"].length > 500
      || (row["action"] !== "remember" && row["action"] !== "retire")) return null;
  const rules = Array.isArray(row["rules"]) ? row["rules"].slice(0, 7).flatMap((value) => {
    const rule = record(value);
    if (!rule || !DIALOGUE_PURPOSES.some((scene) => scene === rule["scene"])
        || !ADAPTATION_AXES.some((axis) => axis === rule["axis"]) || !RULE_LEVELS.includes(String(rule["level"]))) return [];
    return [SCENE_LABELS[rule["scene"] as DialoguePurpose] + "：" + AXIS_LABELS[rule["axis"] as AdaptationAxis]
      + " " + LEVEL_LABELS[rule["level"] as Level]];
  }) : [];
  const matches = Array.isArray(row["matches"]) ? row["matches"].slice(0, matchLimit).flatMap((value) => {
    const item = record(value);
    return item && typeof item["id"] === "string" && ID.test(item["id"]) && typeof item["content"] === "string"
      && item["content"].length <= 500 ? [{ id: item["id"], content: item["content"] }] : [];
  }) : [];
  return { index, content: row["content"], evidence: row["evidence"], action: row["action"], rules, matches };
}
