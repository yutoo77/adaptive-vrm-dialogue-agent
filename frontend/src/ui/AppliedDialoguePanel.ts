import type {
  AIContextTrace,
  DialogueOptions,
  DialogueProviderName,
  DialoguePurpose,
  LearningConsents,
  LearningConsentUpdate,
  LearningPurpose,
  MemoryCandidate,
  ResponseStyle,
} from "../dialogue/types";
import { renderMemoryMode } from "./MemoryMode";
import "./memorySheets.css";

const EVERYDAY_SETTINGS = "adaptive.everyday-settings.v1";
const LOCAL_OPTIONS = [
  "#use-persistent-memory", "#suggest-memory", "#adaptive-context", "#auto-learn-memory",
  "#auto-learn-adaptation", "#auto-learn-behavior",
] as const;
const OPTION_GROUPS = ["#applied-dialogue-options", "#personalization-dialogue-options", "#connection-dialogue-options"];
const SHARED_DIALOGUE = "shared_experience_dialogue";
const OUTBOUND_INPUT: Record<LearningPurpose, string> = {
  memory: "#auto-memory-external", adaptation: "#auto-adaptation-external",
  [SHARED_DIALOGUE]: "#shared-experience-dialogue-external",
};
const LEARNING_PURPOSES = ["memory", "adaptation", SHARED_DIALOGUE] as const;

const PURPOSE_LABEL: Record<DialoguePurpose, string> = {
  general: "一般", learning: "学習", consultation: "相談", casual: "雑談", development: "開発",
};
const STYLE_LABEL: Record<ResponseStyle, string> = {
  balanced: "ふつう", concise: "短め", detailed: "詳しく", beginner: "やさしく",
};
const RETRIEVAL_LABEL: Record<AIContextTrace["retrieval"], string> = {
  off: "使わない", lexical: "文字の一致", hybrid: "意味と文字の一致",
};

interface AppliedDialoguePanelActions {
  readonly setOptions: (options: DialogueOptions) => void;
  readonly inspectSemanticMemory: () => void;
  readonly inspectSemanticAdaptation: () => void;
  readonly getLearningConsents: () => Promise<LearningConsents>;
  readonly updateLearningConsent: (change: LearningConsentUpdate) => Promise<LearningConsents>;
  readonly approve: (candidate: MemoryCandidate, content: string, replacementId?: string) => boolean;
}

/** A candidate lives in RAM until the existing approval path confirms the write. */
export class AppliedDialoguePanel {
  private semanticAvailable = false;
  private semanticAdaptationAvailable = false;
  private provider: DialogueProviderName | undefined;
  private outbound: LearningConsents | null = null;
  private outboundVersion = 0;
  private outboundChanging: LearningPurpose | null = null;
  private outboundReachable = false;
  private outboundLoadFailed = false;
  private outboundWithheld = new Set<LearningPurpose>();
  private outboundErrors = new Set<LearningPurpose>();
  private candidate: MemoryCandidate | null = null;
  private trace: AIContextTrace | null = null;
  private opener: HTMLElement | null = null;

  public constructor(
    private readonly root: HTMLElement,
    private readonly actions: AppliedDialoguePanelActions,
    private readonly signal: AbortSignal,
  ) {
    try {
      const saved = JSON.parse(localStorage.getItem(EVERYDAY_SETTINGS) ?? "null") as Record<string, unknown> | null;
      for (const selector of LOCAL_OPTIONS) {
        const value = saved?.[selector];
        if (typeof value === "boolean") this.required<HTMLInputElement>(selector).checked = value;
      }
    } catch { /* Storage is optional; new automatic consent remains off. */ }
    const publishChange = (): void => {
      let saved = true;
      try {
        localStorage.setItem(EVERYDAY_SETTINGS, JSON.stringify(Object.fromEntries(
          LOCAL_OPTIONS.map((selector) => [selector, this.checked(selector)]),
        )));
      } catch { saved = false; }
      this.root.querySelectorAll<HTMLElement>("#everyday-save-error,[data-everyday-save-error]").forEach(note => {
        note.hidden = saved;
        note.textContent = saved ? "" : "保存できませんでした。この画面にだけ反映しています。";
      });
      this.publishOptions();
    };
    // Pages can move independently. Only owner actions on stored options write
    // browser preferences; inspecting a grant or changing it is a separate operation.
    for (const selector of LOCAL_OPTIONS) this.required(selector).addEventListener("change", publishChange, { signal });
    this.required("#learning-tools").addEventListener("change", () => this.publishOptions(), { signal });
    for (const purpose of LEARNING_PURPOSES) {
      const input = this.required<HTMLInputElement>(OUTBOUND_INPUT[purpose]);
      input.addEventListener("change", () => { void this.changeLearningConsent(purpose, input.checked); }, { signal });
      const retry = this.required<HTMLButtonElement>(`[data-paper-view="${input.id}"] [data-recovery]`);
      retry.addEventListener("click", async () => {
        // Reconcile by reading only. Never repeat the PATCH without an explicit choice.
        retry.disabled = true;
        retry.textContent = "確認中…";
        await this.refreshLearningConsents();
        if (signal.aborted) return;
        retry.textContent = "許可状況を確認";
        retry.disabled = false;
        if (!retry.closest("[data-paper-active]") || !retry.closest("dialog[open]")) return;
        // Restoring focus to the opt-in could make a repeated Space grant
        // access. Announce the confirmed state instead.
        if (retry.hidden) this.required(`[data-paper-view="${input.id}"] .grant-destination`).focus();
        else retry.focus();
      }, { signal });
    }
    this.required("#semantic-memory-status").addEventListener("click", this.actions.inspectSemanticMemory, { signal });
    this.required("#semantic-adaptation-status").addEventListener(
      "click", this.actions.inspectSemanticAdaptation, { signal },
    );
    const dialog = this.required<HTMLDialogElement>("#memory-candidate-review");
    this.root.querySelectorAll<HTMLButtonElement>("[data-review-memory]").forEach(button => {
      button.addEventListener("click", () => {
        if (!this.candidate || dialog.open) return;
        this.opener = button;
        dialog.showModal();
      }, { signal });
    });
    this.required("#memory-candidate-later").addEventListener("click", () => dialog.close(), { signal });
    dialog.addEventListener("close", () => {
      if (dialog.open) return;
      const tab = this.required("#settings-tab-memory");
      const fallback = this.required<HTMLDialogElement>("#settings-dialog").open
        ? (tab.getClientRects().length ? tab : this.required("#settings-memory")) : this.required("#dialogue-input");
      (this.opener && !this.opener.hidden ? this.opener : fallback).focus({ preventScroll: true });
      this.opener = null;
    }, { signal });
    const editor = this.required<HTMLTextAreaElement>("#memory-candidate-content");
    this.required("#memory-candidate-edit").addEventListener("click", () => {
      const editing = !this.required("#memory-candidate-editor").hidden;
      if (editing && !this.validText(editor)) return;
      if (editing) this.required("#memory-candidate-preview").textContent = editor.value.trim();
      this.setEditing(!editing);
      if (!editing) editor.focus();
    }, { signal });
    editor.addEventListener("input", () => editor.setCustomValidity(""), { signal });
    this.required("#memory-candidate-target").addEventListener("change", () => this.renderReplacement(), { signal });
    this.required("#memory-candidate-form").addEventListener("submit", (event) => {
      event.preventDefault();
      if (!this.candidate) return;
      const target = this.required<HTMLSelectElement>("#memory-candidate-target").value;
      if (!this.validText(editor)) return;
      if (!this.actions.approve(this.candidate, editor.value, target || undefined)) {
        this.setError("今は保存できません。内容を残したまま、少し待ってからもう一度お試しください。");
      }
    }, { signal });
    this.required("#memory-candidate-reject").addEventListener("click", () => this.setCandidate(null), { signal });
  }

  public setCandidate(candidate: MemoryCandidate | null): void {
    if (this.candidate === candidate) return;
    const review = this.required<HTMLDialogElement>("#memory-candidate-review");
    // Never switch the meaning of a visible Save button underneath the user.
    if (review.open) review.close();
    this.candidate = candidate;
    this.root.querySelectorAll<HTMLElement>("[data-review-memory]").forEach(button => { button.hidden = !candidate; });
    this.required("#memory-candidate-announcement").textContent = candidate ? "確認できる記憶の候補があります。" : "";
    const editor = this.required<HTMLTextAreaElement>("#memory-candidate-content");
    editor.value = candidate?.content ?? "";
    editor.setCustomValidity("");
    this.required("#memory-candidate-preview").textContent = editor.value;
    this.setEditing(false);
    const replacement = this.required("#memory-candidate-replacement");
    replacement.hidden = !candidate?.conflicts.length;
    const target = this.required<HTMLSelectElement>("#memory-candidate-target");
    target.replaceChildren(new Option("新しい記憶にする", ""));
    candidate?.conflicts.forEach(({ id, content }) => {
      target.add(new Option(`更新：${content.slice(0, 40)}${content.length > 40 ? "…" : ""}`, id));
    });
    const note = this.required("#memory-candidate-note");
    note.textContent = candidate?.duplicate
      ? "同じ内容がすでにあります。編集して保存するか、候補を閉じられます。"
      : candidate?.conflicts.length
        ? "同じ種類の記憶があります。新たに保存するか、置き換える記憶を選んでください。"
        : "";
    note.hidden = !note.textContent;
    this.renderReplacement();
    this.setError(null);
  }

  public reviewed(candidate: MemoryCandidate): void {
    if (this.candidate === candidate) this.setCandidate(null);
  }

  public setBusy(disabled: boolean): void {
    for (const selector of OPTION_GROUPS) this.required<HTMLFieldSetElement>(selector).disabled = disabled;
    this.root.querySelectorAll<HTMLInputElement | HTMLButtonElement | HTMLTextAreaElement | HTMLSelectElement>(
      "#memory-candidate-form textarea, #memory-candidate-form select, #memory-candidate-form button",
    ).forEach((control) => { control.disabled = disabled; });
  }

  public setProvider(provider: DialogueProviderName | undefined): void {
    this.required("#applied-openai-note").hidden = provider !== "openai";
    if (this.provider === provider) return;
    this.provider = provider;
    this.publishOptions();
  }

  public setError(message: string | null): void {
    const error = this.required("#memory-operation-error");
    error.hidden = !message;
    error.textContent = message;
    const candidateError = this.required("#memory-candidate-error");
    candidateError.hidden = !message || !this.required<HTMLDialogElement>("#memory-candidate-review").open;
    candidateError.textContent = candidateError.hidden ? "" : message;
  }

  public setTrace(trace: AIContextTrace | null): void {
    this.trace = trace;
    const panel = this.required("#applied-context-trace");
    const summary = document.createElement("p");
    summary.className = "persistent-memory-note";
    panel.replaceChildren(summary);
    this.refreshReferences();
    if (!trace) {
      summary.textContent = "対話が終わると表示します。";
      return;
    }
    summary.textContent = `目的：${PURPOSE_LABEL[trace.purpose]} ／ 話し方：${STYLE_LABEL[trace.effective_style]}`;
    const details = document.createElement("p");
    details.className = "persistent-memory-note";
    details.textContent = `記憶検索：${RETRIEVAL_LABEL[trace.retrieval]} ／ 資料検索：${trace.tools.calls}回（${toolStatusLabel(trace.tools.status)}） ／ 入力：${trace.input_chars}文字`;
    if (trace.retrieval_mode === "recent_referent") details.textContent += " ／ 直前の話題で補完";
    if (trace.retrieval_mode === "semantic_referent") details.textContent += " ／ 会話中の話題で再検索";
    if (trace.retrieval_mode === "no_retrieval") details.textContent += " ／ 今回は検索しない";
    if (trace.retrieved_memory_refs) {
      details.textContent += ` ／ 記憶候補 ${trace.retrieved_memory_refs.length}件・入力 ${trace.memory_refs.length}件`;
    }
    if (trace.retrieval_selection === "ambiguous") details.textContent += " ／ 対象を特定できず";
    panel.append(details);
    if (trace.model_run) {
      const run = trace.model_run;
      const line = document.createElement("p");
      line.className = "persistent-memory-note";
      const tokens = run.input_tokens !== null && run.output_tokens !== null
        ? ` ／ 入出力 ${run.input_tokens} / ${run.output_tokens}トークン` : "";
      const cost = run.estimated_usd !== null ? ` ／ 推定 $${run.estimated_usd.toFixed(6)}` : "";
      line.textContent = `対話：${run.model} ／ ${run.calls}回・${run.elapsed_ms} ms${tokens}${cost}`;
      if (trace.depth_route === "explicit_complexity") line.textContent += " ／ 上位モデルを使用";
      if (trace.depth_route === "daily_budget") line.textContent += " ／ 日次上限のため通常モデル";
      details.after(line);
    }
    if (trace.memory_refs.length) {
      const disclaimer = document.createElement("p");
      disclaimer.className = "persistent-memory-note";
      disclaimer.textContent = "応答の入力に含めた記憶です。回答が実際に参照したかは分かりません。";
      const refs = document.createElement("ul");
      trace.memory_refs.forEach(({ id, score }) => {
        const item = document.createElement("li");
        item.textContent = `記憶 #${shortMemoryId(id)}（関連度 ${score.toFixed(3)}）`;
        refs.append(item);
      });
      panel.append(disclaimer, refs);
    }
  }

  public refreshReferences(): void {
    const referencedIds = new Set(this.trace?.memory_refs.map(({ id }) => id));
    this.root.querySelectorAll<HTMLElement>("[data-memory-reference]").forEach((label) => {
      const id = label.dataset["memoryReference"] ?? "";
      label.textContent = referencedIds.has(id) ? "直前の返答のために参照しました" : "";
      label.hidden = !referencedIds.has(id);
    });
  }

  private renderReplacement(): void {
    const target = this.required<HTMLSelectElement>("#memory-candidate-target").value;
    const current = this.candidate?.conflicts.find(({ id }) => id === target);
    const previous = this.required("#memory-candidate-previous");
    previous.hidden = !current;
    previous.textContent = current ? `更新前：${current.content}` : "";
    this.required("#memory-candidate-approve").textContent = current ? "更新を承認" : "承認して保存";
  }

  private setEditing(editing: boolean): void {
    this.required("#memory-candidate-editor").hidden = !editing;
    this.required("#memory-candidate-preview").hidden = editing;
    const toggle = this.required("#memory-candidate-edit");
    toggle.setAttribute("aria-expanded", String(editing));
    toggle.textContent = editing ? "文章の表示に戻る" : "内容を直す";
  }

  private validText(editor: HTMLTextAreaElement): boolean {
    if (editor.value.trim() && editor.value.trim().length <= 500) return true;
    this.setEditing(true);
    editor.setCustomValidity("1〜500文字で入力してください。");
    editor.reportValidity();
    return false;
  }

  public publishOptions(): void {
    if (this.signal.aborted) return;
    const memory = this.checked("#use-persistent-memory");
    this.required("#memory-disabled-note").hidden = memory;
    const automatic = memory && this.checked("#auto-learn-memory");
    renderMemoryMode(this.root, this.outboundReachable && this.outbound?.memory.allowed === true
      && !this.outboundWithheld.has("memory") && this.outboundChanging !== "memory");
    const explicit = memory && this.checked("#auto-learn-adaptation");
    const experience = memory && this.checked("#auto-learn-behavior");
    const memoryRevision = this.renderLearningConsent("memory", automatic, this.semanticAvailable);
    const adaptationRevision = this.renderLearningConsent(
      "adaptation", explicit || experience, this.semanticAdaptationAvailable,
    );
    // A saved dialogue grant may be configured in advance while using a local
    // conversation model. It is applicable only to an OpenAI conversation.
    this.renderLearningConsent(SHARED_DIALOGUE, memory, true);
    // The server owns the standing grant. Stop using memory for new OpenAI
    // requests while a requested withdrawal has not been confirmed.
    const pausedForWithdrawal = this.provider === "openai" && this.outboundWithheld.has(SHARED_DIALOGUE);
    const granted = this.outbound?.adaptation?.allowed === true;
    const summary = this.required("#policy-grant-status");
    summary.textContent = this.outboundChanging === "adaptation" ? "確認中…"
      : this.outboundErrors.has("adaptation") || this.outboundLoadFailed ? "許可を要確認"
      : granted ? "OpenAI 許可済み" : "";
    this.required("#policy-learning-note").textContent = !memory
      ? "保存した記憶の利用を停止中です。"
      : pausedForWithdrawal ? "記憶の外部利用の取り消しを確認するまで、保存した希望は使いません。"
      : "いずれかがオンなら、保存した接し方を場面に応じて参照します。";
    for (const id of ["auto-learn-memory", "auto-learn-adaptation", "auto-learn-behavior"]) {
      this.required<HTMLInputElement>("#" + id).disabled = !memory;
    }
    this.actions.setOptions({
      use_persistent_memory: memory && !pausedForWithdrawal,
      suggest_memory: this.checked("#suggest-memory"),
      // Legacy adaptive context can enable the optional remote reference planner.
      // Do not set that flag on the owner's behalf when enabling local learning.
      adaptive_context: this.checked("#adaptive-context"),
      auto_learn_memory: automatic,
      auto_memory_external: memoryRevision !== undefined,
      ...(memoryRevision === undefined ? {} : { memory_consent_revision: memoryRevision }),
      auto_learn_adaptation: explicit,
      auto_learn_behavior: experience,
      auto_adaptation_external: adaptationRevision !== undefined,
      ...(adaptationRevision === undefined ? {} : { adaptation_consent_revision: adaptationRevision }),
      learning_tools: this.checked("#learning-tools"),
    });
    this.root.dispatchEvent(new Event("consent-rendered"));
  }

  public async refreshLearningConsents(): Promise<void> {
    if (this.signal.aborted || this.outboundChanging) return;
    const version = ++this.outboundVersion;
    try {
      const snapshot = await this.actions.getLearningConsents();
      if (version !== this.outboundVersion) return;
      this.outbound = snapshot;
      this.outboundReachable = true;
      this.outboundLoadFailed = false;
      for (const purpose of LEARNING_PURPOSES) {
        // A lost PATCH response may hide a successful commit. Only a fresh
        // server snapshot can resolve it; a rejected withdrawal stays withheld.
        if (this.outboundWithheld.has(purpose)) {
          if (snapshot[purpose]?.allowed !== false) continue;
          this.outboundWithheld.delete(purpose);
        } else if (!snapshot[purpose]) continue;
        this.outboundErrors.delete(purpose);
      }
    } catch {
      if (version !== this.outboundVersion) return;
      this.outboundReachable = false;
      this.outboundLoadFailed = true;
    }
    this.publishOptions();
  }

  private async changeLearningConsent(purpose: LearningPurpose, allowed: boolean): Promise<void> {
    const current = this.outbound?.[purpose];
    if (!current || !this.outboundReachable || this.outboundChanging) {
      this.publishOptions();
      return;
    }
    ++this.outboundVersion;
    this.outboundChanging = purpose;
    this.outboundErrors.delete(purpose);
    if (!allowed) this.outboundWithheld.add(purpose);
    this.publishOptions();
    try {
      const result = await this.actions.updateLearningConsent({
        purpose, allowed, expected_revision: current.revision,
      });
      if (result[purpose]?.allowed !== allowed || (current.allowed !== allowed
        && result[purpose]?.revision === current.revision)) {
        throw new Error("Consent update not confirmed");
      }
      this.outbound = result;
      this.outboundWithheld.delete(purpose);
      this.outboundReachable = true;
      this.outboundLoadFailed = false;
    } catch {
      this.outboundErrors.add(purpose);
      this.outboundReachable = false;
    } finally {
      this.outboundChanging = null;
      this.publishOptions();
    }
    if (!this.outboundReachable) await this.refreshLearningConsents();
  }

  private renderLearningConsent(purpose: LearningPurpose, enabled: boolean, configured: boolean): string | undefined {
    const selector = OUTBOUND_INPUT[purpose];
    const id = selector.slice(1);
    const input = this.required<HTMLInputElement>(selector);
    const grant = this.outboundReachable ? this.outbound?.[purpose] : undefined;
    const changing = this.outboundChanging === purpose;
    const shared = purpose === SHARED_DIALOGUE;
    const failed = this.outboundLoadFailed || (this.outboundReachable && !grant);
    const error = this.outboundErrors.has(purpose);
    // The server tells us whether a destination is configured, not whether a
    // provider is online or a request is in flight. Keep these axes separate.
    const permission = changing ? "changing" : failed || error ? "error"
      : !grant ? "unknown" : grant.allowed ? "granted" : "denied";
    const availability = !grant ? "unknown" : !configured || !grant.available ? "unconfigured"
      : !enabled || (shared && this.provider !== "openai") ? "paused" : "ready";
    const brief = permission === "changing" ? "更新中…" : permission === "error" ? "要確認"
      : permission === "unknown" ? "確認中…" : permission === "granted" ? "許可中" : "未許可";
    const status = availability === "unconfigured" ? "設定なし" : availability === "paused" ? "休止中"
      : grant?.allowed ? "利用可" : "設定可";
    for (const row of this.root.querySelectorAll<HTMLElement>(`[data-purpose="${id}"], [data-grant="${id}"]`)) {
      row.dataset["permission"] = permission;
      row.dataset["availability"] = availability;
      row.dataset["allowed"] = grant ? String(grant.allowed) : "unknown";
      const value = row.querySelector("small");
      if (value) value.textContent = row.hasAttribute("data-purpose") && grant && !changing && !error
        ? `${grant.allowed ? "許可済み" : "未許可"}・${status}` : brief;
    }

    // Turning off a local feature does not revoke a standing grant. A checked
    // grant can always be withdrawn while Core is reachable.
    if (!changing) input.checked = grant?.allowed === true;
    input.indeterminate = !grant || changing;
    input.disabled = !grant || this.outboundChanging !== null
      || (!grant.allowed && (!configured || !grant.available || !enabled));
    const note = this.required(shared ? "#shared-experience-dialogue-consent-note" : `#semantic-${purpose}-consent-note`);
    const reason = (): string => {
      if (changing) return "許可を更新中…";
      if (error) {
        if (!this.outboundWithheld.has(purpose)) return "許可を確認できませんでした。もう一度切り替えてください。";
        // After a fresh read, the destination already reports a remaining grant.
        // Local suspension still holds until Core confirms withdrawal.
        const paused = shared ? "このタブではOpenAIの返答に記憶を使いません。" : "このタブではこの送信を停止中です。";
        return grant?.allowed ? paused : "取り消しを確認できません。\n" + paused;
      }
      if (failed) return "許可を取得できません。接続を確認し、もう一度お試しください。";
      if (!grant) return "許可を確認中…";
      if (availability === "unconfigured") return "今の接続では使えません。";
      if (!enabled) {
        if (!this.checked("#use-persistent-memory")) return "会話での記憶の利用を停止中です。";
        if (purpose === "memory") return "自動で覚えるときに使えます。";
        return "希望を覚えるか、感想から調整するときに使えます。";
      }
      return availability === "paused" ? "会話の送信先がOpenAIのときだけ使います。" : "";
    };
    note.textContent = reason();
    if (shared) return undefined;
    const revision = permission === "granted" && availability === "ready"
      && !this.outboundWithheld.has(purpose) ? grant?.revision : undefined;
    this.required(`#semantic-${purpose}-status`).hidden = revision === undefined;
    if (revision === undefined) this.required(`#semantic-${purpose}-note`).textContent = "";
    return revision;
  }

  public setSemanticMemoryAvailable(available: boolean): void {
    if (this.semanticAvailable === available) return;
    this.semanticAvailable = available;
    this.publishOptions();
  }

  public setSemanticAdaptationAvailable(available: boolean): void {
    if (this.semanticAdaptationAvailable === available) return;
    this.semanticAdaptationAvailable = available;
    this.publishOptions();
  }

  private checked(selector: string): boolean {
    return this.required<HTMLInputElement>(selector).checked;
  }

  private required<T extends HTMLElement = HTMLElement>(selector: string): T {
    const element = this.root.querySelector<T>(selector);
    if (!element) throw new Error(`Missing applied dialogue element: ${selector}`);
    return element;
  }
}

function shortMemoryId(id: string): string {
  return id.slice(0, 12);
}

function toolStatusLabel(status: string): string {
  if (["off", "disabled"].includes(status)) return "未使用";
  if (["skipped", "not_requested", "direct", "not_needed"].includes(status)) return "資料は不要";
  if (["success", "used", "completed"].includes(status)) return "完了";
  if (status === "limit_reached") return "上限まで実行";
  if (status === "no_match") return "該当なし";
  if (status === "timeout") return "時間切れ";
  return "未完了";
}
