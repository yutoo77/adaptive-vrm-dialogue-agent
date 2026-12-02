import {
  ADAPTATION_AXES, AXIS_LABELS, LEVEL_LABELS, SCENE_LABELS, parseAdaptivePolicy, record,
  type AdaptivePolicy, type AdaptationAxis, type Level,
} from "../dialogue/AdaptiveStage";
import { DIALOGUE_PURPOSES, type DialoguePurpose, type DialogueResponse } from "../dialogue/types";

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

export class ReflectionPanel {
  private readonly events = new AbortController();
  private readonly candidates: HTMLElement;
  private readonly status: HTMLElement;
  private readonly overview: HTMLElement;
  private readonly toggle: HTMLInputElement;
  private pending: AbortController | null = null;
  private policyRequest: AbortController | null = null;
  private ticket: Ticket | null = null;
  private enabled = false;
  private policyOnlyEnabled = false;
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
    this.toggle = root.querySelector<HTMLInputElement>("#reflection-enabled")!;
    this.toggle.addEventListener("change", () => {
      this.enabled = this.toggle.checked;
      this.onEnable(this.enabled);
      if (!this.enabled) this.cancelReview();
      void this.refreshPolicies();
    }, { signal: this.events.signal });
  }

  public isEnabled(): boolean { return this.enabled; }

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

  public setMemoryAllowed(allowed: boolean): void {
    if (this.memoryAllowed === allowed) return;
    this.memoryAllowed = allowed;
    void this.refreshPolicies();
  }

  public async refreshPolicies(): Promise<void> {
    this.policyRequest?.abort();
    this.policies = {};
    this.overview.replaceChildren();
    if (!this.canReadPolicies()) return;
    const pending = new AbortController();
    this.policyRequest = pending;
    try {
      const res = await fetch("/api/adaptation/policies", { signal: pending.signal });
      if (!res.ok || this.policyRequest !== pending) return;
      const payload = record(await res.json());
      if (!payload || this.policyRequest !== pending) return;
      const policies: Partial<Record<DialoguePurpose, AdaptivePolicy>> = {};
      const list = document.createElement("ul");
      for (const scene of DIALOGUE_PURPOSES) {
        const policy = parseAdaptivePolicy(payload[scene]);
        if (!policy || policy.scene !== scene) continue;
        policies[scene] = policy;
        const display = ADAPTATION_AXES.filter((axis) => policy.sources[axis] === "approved" || policy.sources[axis] === "conflict")
          .map((axis) => policy.sources[axis] === "conflict" ? AXIS_LABELS[axis] + "：競合"
            : AXIS_LABELS[axis] + "：" + LEVEL_LABELS[policy[axis]]);
        if (!display.length) continue;
        const item = document.createElement("li");
        item.textContent = SCENE_LABELS[scene] + "： " + display.join("、");
        list.append(item);
      }
      this.policies = policies;
      if (list.childElementCount) this.overview.replaceChildren(list);
    } catch { /* The safe fallback is the unpersonalized policy. */ }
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
    ruleNotes.textContent = candidate.rules.join(" ／ ");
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
    form.append(evidence, edit, ruleNotes, target, actions);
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
