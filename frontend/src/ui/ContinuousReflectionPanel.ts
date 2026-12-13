import { record } from "../dialogue/AdaptiveStage";
import type { DialogueResponse } from "../dialogue/types";
import { STAGE_MOTIONS } from "../vrm/stagecraftTypes";
import { parseReflectionCandidate, type ReflectionReviewCandidate } from "./ReflectionPanel";
import { reflectionProse } from "./reflectionProse";

const ID = /^[0-9a-f]{32}$/u;
const SESSION = /^[A-Za-z0-9_-]{16,64}$/u;
const ACTIVE = ["queued", "running"] as const;
const STATUS_TEXT = {
  queued: "順番を待っています。",
  running: "発言を振り返っています。",
  ready: "振り返りが終わりました。",
  failed: "振り返りを完了できませんでした。会話を続けてからお試しください。",
  cancelled: "振り返りを中止しました。",
};
const RESULT_REASON = {
  local_only: "端末内の規則で処理しました。",
  extractor_unavailable: "外部モデルが未設定のため、端末内の規則を使いました。",
  extractor_busy: "外部モデルが使用中のため、端末内の規則を使いました。",
  extractor_failed: "外部モデルの結果を使えなかったため、端末内の規則に戻りました。",
  extractor_timeout: "外部モデルの処理が時間切れのため、端末内の規則に戻りました。",
  insufficient_turns: "振り返りに使える発言が足りません。",
  daily_budget: "今日の外部振り返りの上限に達したため、端末内で処理しました。",
  rate_limited: "外部振り返りの間隔を空けるため、端末内で処理しました。",
  session_budget: "この会話の外部振り返りの上限に達したため、端末内で処理しました。",
  budget_unavailable: "外部振り返りの費用枠を確認できず、端末内で処理しました。",
  request_too_large: "外部送信のサイズ上限を超えたため、端末内で処理しました。",
  approved_context_changed: "参照した記憶が変わったため、外部モデルの候補を使いませんでした。",
  turn_window_changed: "会話が進んだため、途中の外部モデルの候補を使いませんでした。",
  verification_incomplete: "追加の確認を完了できなかったため、外部モデルの候補を使いませんでした。",
};
const MODEL_FAILURE = {
  authentication: "個人APIの認証を確認してください。",
  permissions: "個人Projectで利用権限を確認してください。",
  model_unavailable: "個人Projectで設定したモデルを使えませんでした。",
  quota: "OpenAI側の残高または利用枠を確認してください。",
  rate_limit: "OpenAI側の一時的な回数制限です。",
};
const FETCH_TIMEOUT_MS = 5_000;
const POLL_INTERVAL_MS = 1_000;
const MAX_POLL_MS = 60_000;
const AUTO_POLL_WINDOW_MS = 20_000;
const MAX_QUEUED_REPORTS = 64;
const MAX_ACTIVE_REPORTS = 3;
const AUTO_TRIGGERS = ["turn_threshold", "explicit_correction", "explicit_feedback", "shared_experience"] as const;
const SPEECH_MILESTONES = ["started", "completed", "stopped", "failed"] as const;
const MOTION_TAGS = new Set(STAGE_MOTIONS.map((name) => name.toLowerCase()));
const GUIDANCE_LABELS = {
  example_first: "具体例から", concept_first: "全体像から", small_steps: "小さな手順に分ける",
  friendly: "親しみやすく", reserved: "丁寧な距離感", listen_first: "まず話を聞く", compare_options: "選択肢を整理",
  unhurried: "文と文の間を長めに空ける", brief_pause: "文と文の間を少し空ける", no_extra_pause: "文の間を通常に戻す",
  slower_speech: "少しゆっくり話す", faster_speech: "少し速く話す", normal_speech: "話速を設定どおりに戻す",
};
const SCENE_LABELS = { general: "普段", casual: "雑談", consultation: "相談", learning: "学習", development: "開発" };
const FEEDBACK_TARGET = {
  explanation: "説明", speech_speed: "話速", speech_pause: "文の間合い", motion: "動き", gaze: "視線",
  expression: "表情", backchannel: "相づち", support: "相談への接し方", reply: "返答",
};
const FEEDBACK_SCOPE = { ongoing: "今後も", temporary: "今回だけ", unspecified: "継続するか未確認" };
const FEEDBACK_KIND = {
  evaluation: "感想", change_request: "変更の希望", correction: "訂正", withdrawal: "撤回",
};
type AutomaticTrigger = (typeof AUTO_TRIGGERS)[number];

export interface PresentationAcknowledgment {
  readonly displayed?: boolean;
  readonly speech?: (typeof SPEECH_MILESTONES)[number];
  readonly segment?: number;
  readonly rate_percent?: number;
  readonly cadence_wait_ms?: number;
  readonly motions?: readonly string[];
}

interface QueuedAcknowledgment {
  readonly url: string;
  readonly payload: PresentationAcknowledgment;
}

interface Ticket {
  readonly sessionId: string;
  readonly requestId: string;
  readonly performed: readonly string[];
}

export interface ReviewProposal extends Pick<ReflectionReviewCandidate, "content" | "matches" | "rules"> {
  readonly id: string;
  readonly evidence: readonly string[];
  readonly operation: "remember" | "update" | "withdraw";
  readonly targetId: string | null;
  readonly review?: string;
}

export interface ReviewJob {
  readonly id: string;
  readonly status: keyof typeof STATUS_TEXT;
  readonly proposals: readonly ReviewProposal[];
  readonly details?: string;
  readonly automatic?: AutomaticTrigger;
  readonly presentation?: string;
}

type CompletedTurn = Pick<DialogueResponse, "session_id" | "request_id" | "experience_ready">;

export class ContinuousReflectionPanel {
  private readonly events = new AbortController();
  private readonly enable: HTMLInputElement;
  private readonly external: HTMLInputElement;
  private readonly automatic: HTMLInputElement | null;
  private readonly automaticExternal: HTMLInputElement | null;
  private readonly assistant: HTMLInputElement | null;
  private readonly start: HTMLButtonElement;
  private readonly cancel: HTMLButtonElement;
  private readonly controls: HTMLElement;
  private readonly status: HTMLElement;
  private readonly reviewStatus: HTMLElement;
  private readonly cleanupStatus: HTMLElement;
  private readonly proposals: HTMLElement;
  private readonly presentationDetails: HTMLDetailsElement;
  private readonly presentationText: HTMLParagraphElement;
  private sessionId: string | null = null;
  private automaticExternalAvailable = false;
  private ticket: Ticket | null = null;
  private job: ReviewJob | null = null;
  private jobSession: string | null = null;
  private operation: AbortController | null = null;
  private pollTimer: number | null = null;
  private pollDeadline = 0;
  private autoPollTimer: number | null = null;
  private autoPollRequest: AbortController | null = null;
  private autoPollDeadline = 0;
  private settingsVersion = 0;
  private appliedSettingsVersion = 0;
  private settingsUpdate = Promise.resolve();
  private receiptLifetime = new AbortController();
  private readonly finalized = new Map<string, Set<string>>();
  private readonly queuedReports: QueuedAcknowledgment[] = [];
  private activeReports = 0;
  private loading = false;
  private clearing = false;
  private cleanupAfterDialogue: string | null = null;
  private cleanupVersion = 0;
  private dialogueBusy = false;
  private memoryAllowed = false;
  private disposed = false;

  public constructor(
    root: HTMLElement,
    private readonly onEnable: (enabled: boolean) => void,
    private readonly onSaved: () => void,
  ) {
    this.enable = root.querySelector<HTMLInputElement>("#experience-reflection-enabled")!;
    this.external = root.querySelector<HTMLInputElement>("#experience-reflection-external")!;
    this.automatic = root.querySelector<HTMLInputElement>("#experience-reflection-automatic");
    this.automaticExternal = root.querySelector<HTMLInputElement>("#experience-reflection-automatic-external");
    this.assistant = root.querySelector<HTMLInputElement>("#experience-reflection-assistant");
    this.start = root.querySelector<HTMLButtonElement>("#experience-reflection-start")!;
    this.cancel = root.querySelector<HTMLButtonElement>("#experience-reflection-cancel")!;
    this.controls = root.querySelector<HTMLElement>("#experience-reflection-controls")!;
    this.status = root.querySelector<HTMLElement>("#experience-reflection-status")!;
    this.reviewStatus = root.querySelector<HTMLElement>("#experience-reflection-review-status")!;
    this.cleanupStatus = root.querySelector<HTMLElement>("#experience-reflection-cleanup-status")!;
    this.proposals = root.querySelector<HTMLElement>("#experience-reflection-proposals")!;
    this.presentationDetails = document.createElement("details");
    const presentationSummary = document.createElement("summary");
    presentationSummary.textContent = "表示・再生の記録";
    this.presentationText = document.createElement("p");
    this.presentationText.className = "persistent-memory-note";
    this.presentationDetails.append(presentationSummary, this.presentationText);
    this.controls.append(this.presentationDetails);
    const { signal } = this.events;
    this.enable.addEventListener("change", () => {
      this.onEnable(this.enable.checked);
      if (!this.enable.checked) this.reset();
      else this.syncSettings();
      this.renderStatus();
    }, { signal });
    this.external.addEventListener("change", () => {
      if (!this.external.checked && !this.job?.automatic && (this.activeJob() || (this.loading && !this.job))) {
        void this.stop();
      }
    }, { signal });
    this.automatic?.addEventListener("change", () => {
      if (!this.automatic?.checked) {
        if (this.automaticExternal) this.automaticExternal.checked = false;
        this.stopAutoPolling();
        this.clearVisibleAutomaticJob();
      }
      this.syncSettings();
      this.renderStatus();
    }, { signal });
    this.automaticExternal?.addEventListener("change", () => {
      if (!this.automaticExternal?.checked) this.clearVisibleAutomaticJob();
      this.syncSettings();
      this.renderControls();
    }, { signal });
    this.assistant?.addEventListener("change", () => {
      if (!this.assistant?.checked) this.clearVisibleAutomaticJob();
      this.syncSettings();
      this.renderControls();
    }, { signal });
    this.start.addEventListener("click", () => { void this.submit(); }, { signal });
    this.cancel.addEventListener("click", () => { void this.stop(); }, { signal });
    this.renderStatus();
  }

  public isEnabled(): boolean { return this.enable.checked; }

  private behaviorReceipts = false;

  public setBehaviorReceipts(enabled: boolean): void {
    this.behaviorReceipts = enabled;
  }

  public wantsReceipts(): boolean { return this.isEnabled() || this.behaviorReceipts; }

  public trackSession(sessionId: string): void {
    if (!this.wantsReceipts() || !SESSION.test(sessionId) || this.sessionId === sessionId) return;
    if (this.sessionId !== null) this.reset();
    this.sessionId = sessionId;
    this.syncSettings();
    void this.loadCapabilities(sessionId);
  }

  public onCommitted(response: CompletedTurn, performed: readonly string[] = []): void {
    if (!this.isEnabled() || this.disposed || !SESSION.test(response.session_id) || !ID.test(response.request_id)) return;
    this.trackSession(response.session_id);
    this.receiptsFor(response.request_id);
    if (response.experience_ready) {
      this.ticket = {
        sessionId: response.session_id, requestId: response.request_id,
        performed: [...new Set(performed)].filter((tag) => /^[a-z][a-z0-9_-]{0,31}$/u.test(tag)).slice(0, 6),
      };
    }
    this.renderStatus();
    this.watchAutomatic();
  }

  public recordPresentation(
    response: Pick<CompletedTurn, "session_id" | "request_id">, report: PresentationAcknowledgment,
  ): void {
    if (!this.wantsReceipts() || this.disposed || response.session_id !== this.sessionId ||
        !ID.test(response.request_id) || this.queuedReports.length >= MAX_QUEUED_REPORTS) return;
    const payload = normalizePresentationAcknowledgment(report);
    if (!payload) return;
    // Main may flush real browser acknowledgments before its next-frame stage review callback.
    // The terminal response is already available; the backend checks the committed ticket again.
    const reported = this.receiptsFor(response.request_id);
    const key = JSON.stringify(payload);
    if (reported.has(key) || reported.size >= 144) return;
    reported.add(key);
    this.queuedReports.push({
      url: path(response.session_id, response.request_id) + "/presentation", payload,
    });
    this.flushReports();
  }

  private receiptsFor(requestId: string): Set<string> {
    let reported = this.finalized.get(requestId);
    if (!reported) {
      reported = new Set();
      this.finalized.set(requestId, reported);
      const oldest = this.finalized.keys().next().value;
      if (this.finalized.size > 10 && oldest) this.finalized.delete(oldest);
    }
    return reported;
  }

  public setDialogueBusy(busy: boolean): void {
    this.dialogueBusy = busy;
    if (!busy && this.cleanupAfterDialogue) {
      const id = this.cleanupAfterDialogue;
      this.cleanupAfterDialogue = null;
      this.queueCleanup(id);
    }
    this.renderControls();
  }

  public setMemoryAllowed(allowed: boolean): void {
    if (this.memoryAllowed === allowed) return;
    if (!allowed) {
      this.clearVisibleAutomaticJob();
      if (this.activeJob() || (this.loading && !this.job)) void this.stop();
    }
    this.memoryAllowed = allowed;
    this.syncSettings();
  }

  public reset(): void {
    const sessionId = this.sessionId;
    this.sessionId = null;
    this.ticket = null;
    this.job = null;
    this.jobSession = null;
    this.stopPolling();
    this.stopAutoPolling();
    this.abortOperation();
    this.settingsVersion += 1;
    this.receiptLifetime.abort();
    this.receiptLifetime = new AbortController();
    this.finalized.clear();
    this.queuedReports.length = 0;
    this.external.checked = false;
    if (this.automatic) this.automatic.checked = false;
    if (this.automaticExternal) this.automaticExternal.checked = false;
    this.automaticExternalAvailable = false;
    if (this.assistant) this.assistant.checked = false;
    this.loading = false;
    this.proposals.replaceChildren();
    this.reviewStatus.textContent = "";
    this.cleanupStatus.hidden = true;
    this.renderStatus();
    if (sessionId) {
      // Also clear on completion if a submitted turn had not reached the server yet.
      if (!this.isEnabled() && this.dialogueBusy) this.cleanupAfterDialogue = sessionId;
      this.queueCleanup(sessionId);
    }
  }

  private queueCleanup(sessionId: string): void {
    const version = ++this.cleanupVersion;
    this.clearing = true;
    this.renderControls();
    void this.settingsUpdate.catch(() => {}).then(() => this.clearSession(sessionId)).then(() => {
      if (version === this.cleanupVersion) this.cleanupStatus.hidden = true;
    }).catch(() => {
      if (this.disposed || version !== this.cleanupVersion) return;
      this.cleanupStatus.hidden = false;
      this.cleanupStatus.textContent = "サーバー側の中止を確認できませんでした。再接続後に新しい会話を始めてください。";
    }).finally(() => {
      if (version !== this.cleanupVersion) return;
      this.clearing = false;
      this.renderControls();
    });
  }

  public dispose(): void {
    this.events.abort();
    this.disposed = true;
    this.reset();
  }

  private activeJob(): boolean {
    return this.job != null && ACTIVE.some((state) => state === this.job?.status);
  }

  private clearVisibleAutomaticJob(): void {
    if (!this.job?.automatic) return;
    this.stopPolling();
    this.abortOperation();
    this.job = null;
    this.jobSession = null;
    this.loading = false;
    this.proposals.replaceChildren();
    this.reviewStatus.textContent = "";
  }

  private syncSettings(): void {
    const sessionId = this.sessionId;
    if (!this.isEnabled() || this.disposed || !sessionId || (!this.automatic && !this.assistant)) return;
    const version = ++this.settingsVersion;
    const payload = {
      automatic: this.automatic?.checked === true,
      automatic_external: this.automatic?.checked === true &&
        this.automaticExternal?.checked === true && this.automaticExternalAvailable,
      include_assistant: this.assistant?.checked === true,
      use_memory: this.memoryAllowed,
    };
    this.settingsUpdate = this.settingsUpdate.catch(() => {}).then(async () => {
      if (version !== this.settingsVersion || this.sessionId !== sessionId || !this.isEnabled()) return;
      const response = await this.request(path(sessionId) + "/settings", this.events.signal, "PUT", payload);
      if (!response.ok) throw Error();
      if (version !== this.settingsVersion || this.sessionId !== sessionId) return;
      this.appliedSettingsVersion = version;
      this.cleanupStatus.hidden = true;
      this.watchAutomatic();
    }).catch(() => {
      if (version !== this.settingsVersion || this.disposed) return;
      this.cleanupStatus.hidden = false;
      this.cleanupStatus.textContent = "振り返り設定の反映を確認できませんでした。";
    });
  }

  private async loadCapabilities(sessionId: string): Promise<void> {
    if (!this.automaticExternal) return;
    const signal = this.receiptLifetime.signal;
    try {
      const response = await this.request(path(sessionId) + "/capabilities", signal);
      if (signal.aborted || this.sessionId !== sessionId) return;
      const info = response.ok ? record(await response.json()) : null;
      if (signal.aborted || this.sessionId !== sessionId) return;
      this.automaticExternalAvailable = info?.["automatic_external_available"] === true;
      this.automaticExternal.title = this.automaticExternalAvailable
        ? "" : "個人用のOpenAI設定と費用枠が確認できる場合に使えます。";
      this.renderControls();
    } catch {
      // If capability discovery fails, leave automatic external processing disabled.
    }
  }

  private shouldWatchAutomatic(): boolean {
    return this.automatic?.checked === true && this.isEnabled() && this.sessionId !== null &&
      !this.disposed && !this.loading && !this.clearing && this.appliedSettingsVersion === this.settingsVersion &&
      !this.activeJob() && !this.job?.proposals.length;
  }

  private watchAutomatic(): void {
    if (!this.shouldWatchAutomatic()) return;
    this.autoPollDeadline = Date.now() + AUTO_POLL_WINDOW_MS;
    this.scheduleAutoPoll();
  }

  private scheduleAutoPoll(): void {
    if (!this.shouldWatchAutomatic() || Date.now() >= this.autoPollDeadline ||
        this.autoPollTimer !== null || this.autoPollRequest !== null) return;
    this.autoPollTimer = window.setTimeout(() => {
      this.autoPollTimer = null;
      void this.pollAutomatic();
    }, POLL_INTERVAL_MS);
  }

  private async pollAutomatic(): Promise<void> {
    const sessionId = this.sessionId;
    if (!sessionId || !this.shouldWatchAutomatic()) return;
    const controller = new AbortController();
    this.autoPollRequest = controller;
    try {
      const result = await this.request(path(sessionId) + "/latest", controller.signal);
      if (!result.ok) return;
      const job = parseReviewJob(await result.json());
      if (this.autoPollRequest !== controller || this.sessionId !== sessionId || !this.shouldWatchAutomatic()) return;
      if (job?.automatic && job.id !== this.job?.id && job.status !== "cancelled") {
        this.jobSession = sessionId;
        this.pollDeadline = Date.now() + MAX_POLL_MS;
        this.showJob(job);
      }
    } catch {
      // A failed status refresh must not affect the conversation or cause a retry outside the bounded window.
    } finally {
      if (this.autoPollRequest === controller) {
        this.autoPollRequest = null;
        this.scheduleAutoPoll();
      }
    }
  }

  private stopAutoPolling(): void {
    if (this.autoPollTimer !== null) window.clearTimeout(this.autoPollTimer);
    this.autoPollTimer = null;
    this.autoPollRequest?.abort();
    this.autoPollRequest = null;
  }

  private flushReports(): void {
    while (this.activeReports < MAX_ACTIVE_REPORTS) {
      const item = this.queuedReports.shift();
      if (!item) return;
      this.activeReports += 1;
      void this.request(item.url, this.receiptLifetime.signal, "POST", item.payload).catch(() => {}).finally(() => {
        this.activeReports -= 1;
        this.flushReports();
      });
    }
  }

  private renderControls(): void {
    this.controls.hidden = !this.isEnabled();
    this.enable.disabled = this.clearing || this.cleanupAfterDialogue !== null;
    if (this.automaticExternal) {
      this.automaticExternal.disabled = !this.automatic?.checked || !this.automaticExternalAvailable || this.clearing;
    }
    this.start.disabled = !this.ticket || this.loading || this.clearing || this.activeJob() || this.dialogueBusy ||
      (this.job?.status === "ready" && this.job.proposals.length > 0);
    this.cancel.hidden = !this.activeJob();
    this.cancel.disabled = this.loading;
    this.proposals.querySelectorAll<HTMLButtonElement>("button").forEach((button) => {
      button.disabled = this.loading || this.dialogueBusy || button.dataset["unavailable"] === "true";
    });
  }

  private renderStatus(): void {
    this.status.textContent = this.job ? (this.job.automatic ? "自動：" : "") +
      STATUS_TEXT[this.job.status] + (this.job.details ?? "") :
      this.loading ? "振り返りを受け付けています。" :
      this.ticket ? "この会話を振り返れます。" :
        this.automatic?.checked ? "会話の区切りで候補を準備します。" : "設定後、何度か話すと振り返れます。";
    this.presentationDetails.hidden = this.job?.presentation === undefined;
    this.presentationText.textContent = this.job?.presentation ?? "";
    this.renderControls();
  }

  private async submit(): Promise<void> {
    const ticket = this.ticket;
    if (!ticket || this.loading || this.clearing || this.activeJob() || this.dialogueBusy || this.disposed) return;
    if (this.job?.status === "ready" && this.job.proposals.length > 0) return;
    const controller = this.newOperation();
    this.job = null;
    this.jobSession = null;
    this.loading = true;
    this.reviewStatus.textContent = "";
    this.proposals.replaceChildren();
    this.renderStatus();
    try {
      const response = await this.request(path(ticket.sessionId), controller.signal, "POST", {
        request_id: ticket.requestId,
        allow_external: this.external.checked,
        use_memory: this.memoryAllowed,
        ...(this.assistant?.checked && this.appliedSettingsVersion === this.settingsVersion
          ? { include_assistant: true } : {}),
        performed: ticket.performed,
      });
      const job = response.ok ? parseReviewJob(await response.json()) : null;
      if (this.operation !== controller) {
        // Consent was withdrawn after submission but before the job ID arrived.
        if (job) void this.discardJob(ticket.sessionId, job.id);
        return;
      }
      this.loading = false;
      if (!job) {
        this.status.textContent = "受付できませんでした。少し待ってからお試しください。";
        this.renderControls();
        return;
      }
      this.ticket = this.ticket === ticket ? null : this.ticket;
      this.jobSession = ticket.sessionId;
      this.pollDeadline = Date.now() + MAX_POLL_MS;
      this.showJob(job);
    } catch {
      if (this.operation !== controller) return;
      this.loading = false;
      this.status.textContent = "振り返りに接続できませんでした。";
      this.renderControls();
    }
  }

  private showJob(job: ReviewJob): void {
    this.job = job;
    this.renderStatus();
    if (this.activeJob()) {
      this.stopPolling();
      this.pollTimer = window.setTimeout(() => { void this.poll(); }, POLL_INTERVAL_MS);
      return;
    }
    this.proposals.replaceChildren(...job.proposals.map((proposal) => this.card(job, proposal)));
    this.renderControls();
    if (job.status === "ready") this.reviewStatus.textContent = job.proposals.length
      ? "確認したい候補を選んでください。" : "今回は保存する候補がありません。";
    else this.reviewStatus.textContent = "";
    if (!job.proposals.length) this.scheduleAutoPoll();
  }

  private async poll(): Promise<void> {
    if (!this.jobSession || !this.job || !this.activeJob() || this.disposed) return;
    this.pollTimer = null;
    const { id } = this.job;
    const controller = this.newOperation();
    try {
      const response = await this.request(path(this.jobSession, id), controller.signal);
      if (!response.ok) throw Error();
      const job = parseReviewJob(await response.json());
      if (!job || job.id !== id) throw Error();
      if (this.operation !== controller) return;
      if (ACTIVE.some((state) => state === job.status) && Date.now() >= this.pollDeadline) throw Error();
      this.showJob(job);
    } catch {
      if (this.operation !== controller) return;
      if (Date.now() < this.pollDeadline) {
        this.pollTimer = window.setTimeout(() => { void this.poll(); }, POLL_INTERVAL_MS);
      } else {
        this.status.textContent = "状態を確認できませんでした。「処理を中止」から終了できます。";
      }
    }
  }

  private async stop(): Promise<void> {
    const [sessionId, job] = [this.jobSession, this.job];
    this.stopPolling();
    const controller = this.newOperation();
    this.loading = true;
    this.renderControls();
    try {
      if (sessionId && job) {
        const response = await this.request(path(sessionId, job.id), controller.signal, "DELETE");
        if (!response.ok && response.status !== 404 && response.status !== 410) throw Error();
      } else if (this.sessionId) {
        await this.clearSession(this.sessionId);
        this.ticket = null;
      }
      if (this.operation !== controller) return;
      this.loading = false;
      if (job) {
        this.showJob({ id: job.id, status: "cancelled", proposals: [], ...(job.automatic ? { automatic: job.automatic } : {}) });
      }
      else {
        this.renderStatus();
        this.status.textContent = STATUS_TEXT.cancelled;
      }
    } catch {
      if (this.operation !== controller) return;
      this.loading = false;
      this.status.textContent = "中止できませんでした。もう一度お試しください。";
      this.renderControls();
    }
  }

  private card(job: ReviewJob, proposal: ReviewProposal): HTMLElement {
    const form = document.createElement("form");
    form.className = "reflection-card";
    const evidence = document.createElement("ul");
    evidence.className = "persistent-memory-note reflection-evidence";
    proposal.evidence.forEach((quote) => {
      const line = document.createElement("li");
      line.textContent = `発言：「${quote}」`;
      evidence.append(line);
    });
    const rules = document.createElement("p");
    rules.className = "persistent-memory-note";
    rules.textContent = "接し方に反映すること：" + proposal.rules.join(" ／ ");
    rules.hidden = !proposal.rules.length;
    const review = document.createElement("p");
    review.className = "persistent-memory-note";
    review.textContent = proposal.review ? `未承認の提案：${proposal.review}` : "未承認の提案";
    const editor = document.createElement("textarea");
    editor.setAttribute("aria-label", "まとめた候補を編集");
    editor.rows = 2;
    editor.maxLength = 500;
    editor.required = true;
    editor.value = proposal.content;
    editor.readOnly = proposal.operation === "withdraw";
    const target = document.createElement("select");
    target.setAttribute("aria-label", "既存の記憶との関係");
    target.append(new Option(proposal.operation === "withdraw" ? "利用停止する記憶を選ぶ"
      : proposal.operation === "update" ? "更新する記憶を選ぶ" : "新しい記憶にする", ""));
    const matches = proposal.targetId
      ? proposal.matches.filter(({ id }) => id === proposal.targetId) : proposal.matches;
    matches.forEach(({ id, content }) => {
      target.append(new Option((proposal.operation === "withdraw" ? "利用停止：" : "置き換える：") + content, id));
    });
    target.hidden = !matches.length && proposal.operation === "remember";
    target.required = proposal.operation !== "remember";
    const actions = document.createElement("div");
    actions.className = "vision-actions";
    const approve = document.createElement("button");
    approve.type = "submit";
    approve.textContent = proposal.operation === "withdraw" ? "利用停止を承認"
      : proposal.operation === "update" ? "更新を承認" : "承認して保存";
    if (target.required && !matches.length) approve.dataset["unavailable"] = "true";
    const decline = document.createElement("button");
    decline.type = "button";
    decline.textContent = "見送る";
    decline.addEventListener("click", () => { void this.review(job, proposal, form, "reject"); });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const content = editor.value.trim();
      if ((!content && proposal.operation !== "withdraw") || (target.required && !target.value)) return;
      void this.review(job, proposal, form, "approve", {
        ...(content !== proposal.content && proposal.operation !== "withdraw" ? { edited_content: content } : {}),
        ...(target.value ? { replace_id: target.value } : {}),
      });
    });
    actions.append(approve, decline);
    form.append(review, reflectionProse(editor), rules, evidence, target, actions);
    return form;
  }

  private async review(
    job: ReviewJob, proposal: ReviewProposal, form: HTMLElement,
    action: "approve" | "reject", values: Record<string, string> = {},
  ): Promise<void> {
    if (!this.jobSession || this.job?.id !== job.id || this.loading || this.dialogueBusy) return;
    const controller = this.newOperation();
    this.loading = true;
    this.reviewStatus.textContent = "";
    this.renderControls();
    try {
      const response = await this.request(path(this.jobSession, job.id) + "/" + action, controller.signal, "POST", {
        proposal_id: proposal.id, ...values,
      });
      if (this.operation !== controller) return;
      if (!response.ok) {
        this.reviewStatus.textContent = response.status === 409
          ? "候補か記憶が更新されました。会話を続けて振り返り直してください。"
          : "反映できませんでした。入力を確認してください。";
        return;
      }
      this.job = { ...this.job, proposals: this.job.proposals.filter(({ id }) => id !== proposal.id) };
      this.reviewStatus.textContent = action === "reject" ? "保存せず見送りました。" :
        proposal.operation === "withdraw" ? "選んだ記憶の利用を停止しました。" : "承認した内容を保存しました。";
      if (form.contains(document.activeElement)) this.external.focus();
      form.remove();
      if (action === "approve") this.onSaved();
    } catch {
      if (this.operation === controller) this.reviewStatus.textContent = "接続できませんでした。";
    } finally {
      if (this.operation === controller) {
        this.loading = false;
        this.renderControls();
        this.watchAutomatic();
      }
    }
  }

  private stopPolling(): void {
    if (this.pollTimer !== null) window.clearTimeout(this.pollTimer);
    this.pollTimer = null;
  }

  private abortOperation(): void {
    this.operation?.abort();
    this.operation = null;
  }

  private newOperation(): AbortController {
    this.abortOperation();
    this.operation = new AbortController();
    return this.operation;
  }

  private request(url: string, signal: AbortSignal, method = "GET", body?: object): Promise<Response> {
    return fetch(url, {
      method, signal: AbortSignal.any([signal, AbortSignal.timeout(FETCH_TIMEOUT_MS)]),
      ...(body ? { body: JSON.stringify(body), headers: { "Content-Type": "application/json" } } : {}),
    });
  }

  private async clearSession(sessionId: string): Promise<void> {
    const response = await fetch(path(sessionId), {
      method: "DELETE", signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
    });
    if (!response.ok && response.status !== 404 && response.status !== 410) throw Error();
  }

  private async discardJob(sessionId: string, id: string): Promise<void> {
    await fetch(path(sessionId, id), {
      method: "DELETE", signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
    }).catch(() => {});
  }
}

function path(session: string, id?: string): string {
  return "/api/dialogue/sessions/" + session + "/experience-reflection" + (id ? "/" + id : "");
}

export function normalizePresentationAcknowledgment(report: PresentationAcknowledgment): PresentationAcknowledgment | null {
  const displayed = report.displayed === true;
  const speech = SPEECH_MILESTONES.find((milestone) => report.speech === milestone);
  const segment = report.segment;
  if (segment !== undefined && (!speech || !Number.isInteger(segment) || segment < 0 || segment > 31)) return null;
  const motions = [...new Set((report.motions ?? []).map((motion) => motion.toLowerCase())
    .filter((motion) => MOTION_TAGS.has(motion)))].slice(0, 8);
  if (!displayed && !speech && !motions.length) return null;
  return {
    ...(displayed ? { displayed: true } : {}),
    ...(speech ? { speech, segment: segment ?? 0 } : {}),
    ...(speech === "started" && segment !== undefined && boundedInteger(report.rate_percent, 60, 160)
      ? { rate_percent: report.rate_percent } : {}),
    ...(speech === "started" && segment !== undefined && segment > 0 && boundedInteger(report.cadence_wait_ms, 1, 2000)
      ? { cadence_wait_ms: report.cadence_wait_ms } : {}),
    ...(motions.length ? { motions } : {}),
  };
}

function boundedInteger(value: unknown, min: number, max: number): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= min && value <= max;
}

export function parseReviewJob(value: unknown): ReviewJob | null {
  const row = record(value);
  if (!row || typeof row["job_id"] !== "string" || !ID.test(row["job_id"])
      || typeof row["status"] !== "string" || !Object.hasOwn(STATUS_TEXT, row["status"])
      || !Array.isArray(row["proposals"]) || row["proposals"].length > 6) return null;
  const status = row["status"] as ReviewJob["status"];
  const proposals = status === "ready"
    ? row["proposals"].map(parseReviewProposal).filter((proposal): proposal is ReviewProposal => proposal !== null)
    : [];
  const details = status === "ready" ? reviewSummary(row) : "";
  const automatic = AUTO_TRIGGERS.find((trigger) => row["trigger"] === trigger);
  const presentation = status === "ready" ? presentationSummary(row["presentation"]) : null;
  return {
    id: row["job_id"], status, proposals,
    ...(details ? { details } : {}), ...(automatic ? { automatic } : {}),
    ...(presentation ? { presentation } : {}),
  };
}

function presentationSummary(value: unknown): string | null {
  if (!Array.isArray(value) || !value.length || value.length > 10) return null;
  let generated = 0, displayed = 0, speechStarted = 0, speechCompleted = 0, speechInterrupted = 0;
  let speechFailed = 0, speechUnconfirmed = 0, selected = 0, motionStarted = 0;
  const rates: number[] = [], waits: number[] = [];
  for (const entry of value) {
    const row = record(entry);
    if (!row || typeof row["turn_id"] !== "string" || !ID.test(row["turn_id"])) continue;
    if (row["generated_reply"] === true) generated += 1;
    if (row["text_displayed"] === true) displayed += 1;
    if (Array.isArray(row["selected"]) && row["selected"].length > 0) selected += 1;
    if (Array.isArray(row["motions_started"]) && row["motions_started"].length > 0) motionStarted += 1;
    const delivery = record(row["speech_delivery"]);
    const count = (key: string): number => {
      const value = delivery?.[key];
      return typeof value === "number" && Number.isInteger(value) && value >= 0 && value <= 32 ? value : 0;
    };
    speechStarted += count("started");
    speechCompleted += count("completed");
    speechInterrupted += count("interrupted");
    speechFailed += count("failed");
    speechUnconfirmed += count("unconfirmed") + count("pending");
    const voice = row["voice"];
    if (Array.isArray(voice) && voice.length <= 32) {
      for (const value of voice) {
        const clip = record(value);
        const segment = clip?.["segment"], rate = clip?.["rate_percent"], wait = clip?.["cadence_wait_ms"];
        if (!boundedInteger(segment, 0, 31)) continue;
        if (boundedInteger(rate, 60, 160)) rates.push(rate);
        if (segment > 0 && boundedInteger(wait, 1, 2000)) waits.push(wait);
      }
    }
  }
  const outcomes = [
    speechInterrupted ? `中断 ${speechInterrupted}` : "", speechFailed ? `失敗 ${speechFailed}` : "",
    speechUnconfirmed ? `完了未確認 ${speechUnconfirmed}` : "",
  ].filter(Boolean);
  const ratesText = rates.length ? ` ／ 再生区間の合成速度 ${formatRange(rates, "%")}` : "";
  const waitsText = waits.length ? ` ／ 追加の待ち時間 ${formatRange(waits, "ms")}` : "";
  return `返答：生成 ${generated}・全文表示 ${displayed} ／ 音声区間：開始 ${speechStarted}・完了 ${speechCompleted}` +
    (outcomes.length ? "・" + outcomes.join("・") : "") + ` ／ 演技：選択 ${selected}・開始 ${motionStarted}` +
    ratesText + waitsText;
}

function formatRange(values: number[], unit: string): string {
  const min = Math.min(...values), max = Math.max(...values);
  return min === max ? `${min}${unit}` : `${min}–${max}${unit}`;
}

function reviewSummary(row: Record<string, unknown>): string {
  const code = row["code"];
  const reason = typeof code === "string" && Object.hasOwn(RESULT_REASON, code)
    ? RESULT_REASON[code as keyof typeof RESULT_REASON] : "";
  const failure = row["model_failure"];
  const nextStep = typeof failure === "string" && Object.hasOwn(MODEL_FAILURE, failure)
    ? MODEL_FAILURE[failure as keyof typeof MODEL_FAILURE] : "";
  const reserved = row["reserved_usd"];
  const reservation = typeof reserved === "number" && Number.isFinite(reserved) && reserved > 0
    ? `（費用枠 $${reserved.toFixed(6)}）` : "";
  const original = reviewRunSummary(row["model_run"]);
  const verified = row["verification"] === "completed" ? reviewRunSummary(row["verification_run"]) : "";
  const verification = verified ? ` ／ 再確認${verified}` : "";
  return reason + nextStep + original + verification + reservation;
}

function reviewRunSummary(value: unknown): string {
  const run = record(value);
  if (!run || typeof run["model"] !== "string" || !/^[a-z0-9._:/-]{1,120}$/iu.test(run["model"])
    || typeof run["elapsed_ms"] !== "number" || !Number.isSafeInteger(run["elapsed_ms"]) || run["elapsed_ms"] < 0) {
    return "";
  }
  const inTokens = run["input_tokens"];
  const outTokens = run["output_tokens"];
  const tokens = typeof inTokens === "number" && typeof outTokens === "number" &&
    Number.isSafeInteger(inTokens) && Number.isSafeInteger(outTokens) && inTokens >= 0 && outTokens >= 0
    ? ` ／ 入出力 ${inTokens} / ${outTokens}トークン` : "";
  const cost = run["estimated_usd"];
  const estimate = typeof cost === "number" && Number.isFinite(cost) && cost >= 0
    ? ` ／ 推定 $${cost.toFixed(6)}` : "";
  return `（${run["model"]} ／ ${run["elapsed_ms"]} ms${tokens}${estimate}）`;
}

function parseReviewProposal(value: unknown, index: number): ReviewProposal | null {
  const row = record(value);
  if (!row || typeof row["id"] !== "string" || !ID.test(row["id"]) || row["decision"] !== "pending") return null;
  const operation = row["operation"];
  if (operation !== "remember" && operation !== "update" && operation !== "withdraw") return null;
  if (!Array.isArray(row["evidence"]) || !row["evidence"].length || row["evidence"].length > 4) return null;
  const evidence = row["evidence"].map((entry: unknown) => record(entry)?.["quote"]);
  if (!evidence.every((quote): quote is string => typeof quote === "string" && quote.length >= 2 && quote.length <= 500)) return null;
  const targetId = row["target_id"];
  if (targetId !== null && (typeof targetId !== "string" || !ID.test(targetId))) return null;
  if ((operation === "remember") !== (targetId === null)) return null;
  const candidate = parseReflectionCandidate({
    ...row, evidence: evidence[0], action: operation === "withdraw" ? "retire" : "remember",
  }, index, 6);
  if (!candidate || !candidate.content.trim()) return null;
  const guidance = Array.isArray(row["guidance"]) ? row["guidance"].slice(0, 3).flatMap((value) => {
    const item = record(value), scene = item?.["scene"], mode = item?.["mode"];
    if (typeof scene !== "string" || !Object.hasOwn(SCENE_LABELS, scene)
      || typeof mode !== "string" || !Object.hasOwn(GUIDANCE_LABELS, mode)) return [];
    return [SCENE_LABELS[scene as keyof typeof SCENE_LABELS] + "：" + GUIDANCE_LABELS[mode as keyof typeof GUIDANCE_LABELS]];
  }) : [];
  const review = record(row["review"]);
  const kind = review?.["kind"], scope = review?.["scope"], feedback = review?.["target"];
  const labels = typeof kind === "string" && Object.hasOwn(FEEDBACK_KIND, kind) &&
    typeof scope === "string" && Object.hasOwn(FEEDBACK_SCOPE, scope) &&
    typeof feedback === "string" && Object.hasOwn(FEEDBACK_TARGET, feedback)
    ? `${FEEDBACK_TARGET[feedback as keyof typeof FEEDBACK_TARGET]}への${FEEDBACK_KIND[kind as keyof typeof FEEDBACK_KIND]}（${FEEDBACK_SCOPE[scope as keyof typeof FEEDBACK_SCOPE]}）`
    : "";
  return {
    id: row["id"], operation, targetId, evidence,
    content: candidate.content, rules: [...candidate.rules, ...guidance], matches: candidate.matches,
    ...(labels ? { review: labels } : {}),
  };
}
