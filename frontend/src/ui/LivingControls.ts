import { isInitiativeToken, parseProactiveUpdate } from "../dialogue/proactive";
import { focusPauseDuration, initiativePauseCommand } from "../dialogue/focusPause";
import type { DialogueOptions, PersistentMemoryItem, ProactiveOffer, ProactiveUpdate } from "../dialogue/types";

type Pending = Extract<ProactiveUpdate, { action: "pending" }>;

const minute = (value: string): number => {
  const parts = value.split(":").map(Number);
  return parts.length === 2 && parts.every(Number.isFinite) ? (parts[0] ?? 0) * 60 + (parts[1] ?? 0) : 0;
};

const nowMinute = (): number => {
  const now = new Date();
  return now.getHours() * 60 + now.getMinutes();
};

export class LivingControls {
  private readonly enabled: HTMLInputElement;
  private readonly speak: HTMLInputElement;
  private readonly model: HTMLInputElement;
  private readonly modelOption: HTMLElement;
  private readonly deep: HTMLInputElement;
  private readonly start: HTMLInputElement;
  private readonly end: HTMLInputElement;
  private readonly focusDuration: HTMLSelectElement;
  private readonly resume: HTMLButtonElement;
  private readonly offerPanel: HTMLElement;
  private readonly proceed: HTMLButtonElement;
  private readonly input: HTMLTextAreaElement | null;
  private readonly events = new AbortController();
  private offer: ProactiveOffer | null = null;
  private pauseUntil = 0;
  private pauseTimer: ReturnType<typeof setTimeout> | null = null;
  private canShow = true;
  private memoryAllowed = true;
  private readonly durationLimit = 120_000;
  private timeout: ReturnType<typeof setTimeout> | null = null;
  private memories: readonly PersistentMemoryItem[] = [];
  private voiceTimer: ReturnType<typeof setTimeout> | null = null;
  private voiceClaim: AbortController | null = null;
  private requestedVoice = false;
  private canSpeak = false;
  private sessionId = "";
  private modelAvailable = false;
  private pending: Pending | null = null;
  private pendingUntil = 0;
  private nextPollAt = 0;
  private pendingRequested = false;
  private planTimer: ReturnType<typeof setTimeout> | null = null;
  private planRequest: AbortController | null = null;
  private composing = false;

  public constructor(root: HTMLElement, appendDraft: (value: string) => boolean,
    private readonly voice: {
      canPlay: () => boolean;
      onContextChange?: () => void;
      play: (text: string, authorize: (signal: AbortSignal) => Promise<boolean>, intent?: ProactiveOffer["intent"]) => void;
      stop: () => void;
    },
  ) {
    this.enabled = root.querySelector<HTMLInputElement>("#living-initiative")!;
    this.speak = root.querySelector<HTMLInputElement>("#living-speak")!;
    this.model = root.querySelector<HTMLInputElement>("#living-model-initiative")!;
    this.modelOption = root.querySelector<HTMLElement>("#living-model-option")!;
    this.deep = root.querySelector<HTMLInputElement>("#living-deep")!;
    this.start = root.querySelector<HTMLInputElement>("#living-quiet-start")!;
    this.end = root.querySelector<HTMLInputElement>("#living-quiet-end")!;
    this.focusDuration = root.querySelector<HTMLSelectElement>("#living-focus-duration")!;
    this.resume = root.querySelector<HTMLButtonElement>("#living-resume")!;
    this.offerPanel = root.querySelector<HTMLElement>("#living-offer")!;
    this.proceed = root.querySelector<HTMLButtonElement>("#living-offer-use")!;
    const { signal } = this.events;
    this.input = root.querySelector<HTMLTextAreaElement>("#dialogue-input");
    const updateEditing = (): void => {
      if (this.editing && (this.voiceTimer !== null || this.voiceClaim !== null)) this.requestedVoice = true;
      this.voice.onContextChange?.();
      this.render();
    };
    this.input?.addEventListener("input", updateEditing, { signal });
    this.input?.addEventListener("compositionstart", () => { this.composing = true; updateEditing(); }, { signal });
    this.input?.addEventListener("compositionend", () => { this.composing = false; updateEditing(); }, { signal });
    this.enabled.addEventListener("change", () => {
      this.speak.disabled = !this.enabled.checked;
      this.model.disabled = !this.modelAvailable || !this.enabled.checked;
      if (!this.enabled.checked) { this.speak.checked = false; this.model.checked = false; }
      this.clear();
    }, { signal });
    this.model.addEventListener("change", () => this.clear(), { signal });
    this.speak.addEventListener("change", () => { if (!this.speak.checked) this.stopVoice(); }, { signal });
    for (const field of [this.start, this.end]) field.addEventListener("change", () => {
      this.voice.onContextChange?.();
      this.render();
    }, { signal });
    root.querySelector("#living-offer-pause")?.addEventListener("click", () => {
      this.pause(focusPauseDuration(this.focusDuration.value));
    }, { signal });
    this.resume.addEventListener("click", () => this.endPause(), { signal });
    this.proceed.addEventListener("click", async () => {
      const offer = this.offer;
      if (!offer || !this.isAllowed()) return;
      this.proceed.disabled = true;
      try {
        const params = new URLSearchParams({ revision: String(offer.revision), intent: offer.intent ?? "continue_topic" });
        const response = await fetch(`/api/memories/${offer.memory_id}/follow-up?${params}`, {
          signal: AbortSignal.timeout(4_000),
        });
        const body: unknown = response.ok ? await response.json() : null;
        if (this.offer === offer && this.isAllowed() && body && typeof body === "object" && "draft" in body
          && typeof body.draft === "string" && body.draft.length <= 180) appendDraft(body.draft);
      } catch {
        // A stale/unavailable record must not prefill a draft.
      } finally {
        if (this.offer === offer) this.clear();
        this.proceed.disabled = false;
      }
    }, { signal });
  }

  public setDeepAvailable(available: boolean): void {
    this.deep.disabled = !available;
    if (!available) this.deep.checked = false;
  }

  public setModelAvailable(available: boolean): void {
    this.modelAvailable = available;
    this.modelOption.hidden = !available;
    this.model.disabled = !available || !this.enabled.checked;
    if (!available && this.model.checked) { this.model.checked = false; this.clear(); }
  }

  public turnOptions(): Pick<DialogueOptions, "proactive" | "deep_reasoning"> {
    return {
      ...(this.deep.checked && !this.deep.disabled ? { deep_reasoning: true } : {}),
      ...(this.enabled.checked && this.memoryAllowed ? { proactive: {
        enabled: true, paused: this.temporarilyPaused, local_minute: nowMinute(),
        quiet_start: minute(this.start.value), quiet_end: minute(this.end.value),
        ...(this.speak.checked ? { speak: true } : {}),
        ...(this.model.checked && !this.model.disabled ? { model_planning: true } : {}),
      } } : {}),
    };
  }

  public updateMemories(items: readonly PersistentMemoryItem[]): void {
    this.memories = items;
    if (this.offer && !this.valid()) this.clear();
  }

  public setMemoryAllowed(allowed: boolean): void {
    this.memoryAllowed = allowed;
    if (!allowed) this.clear();
  }

  public setCanShow(allowed: boolean, voiceAllowed: boolean): void {
    if (!voiceAllowed && (this.voiceTimer !== null || this.voiceClaim !== null)) this.requestedVoice = true;
    this.canShow = allowed;
    this.canSpeak = voiceAllowed;
    this.render();
  }

  public receive(offer: ProactiveUpdate | null | undefined, sessionId: string): void {
    this.clear();
    if (!offer || !this.enabled.checked || this.temporarilyPaused || !this.memoryAllowed) return;
    this.sessionId = sessionId;
    if (offer.action === "pending") {
      if (!this.model.checked || this.model.disabled) return;
      this.pending = offer;
      this.pendingUntil = Date.now() + 38_000;
      this.scheduleNextPoll(offer);
      this.render();
      return;
    }
    this.show(offer);
  }

  private show(offer: ProactiveOffer): void {
    this.offer = offer;
    this.requestedVoice = false;
    const topic = offer.label === "前の話の続きを話す" ? "前の話" : `「${offer.label}」`;
    this.proceed.textContent = offer.presentation === "prepared" ? `${topic}の下書きを使う`
      : offer.preview ?? (offer.intent === "check_in" ? `${topic}のその後を話す`
      : offer.intent === "plan_next_step" ? `${topic}の次を考える` : `${topic}の続きを話す`);
    this.timeout = setTimeout(() => this.clear(), this.durationLimit);
    this.render();
  }

  public clear(): void {
    this.stopPlanning(true);
    this.stopVoice();
    this.offer = null;
    if (this.timeout !== null) clearTimeout(this.timeout);
    this.timeout = null;
    this.render();
  }

  public dispose(): void {
    this.events.abort();
    if (this.pauseTimer !== null) clearTimeout(this.pauseTimer);
    this.clear();
  }

  public noteUserMessage(message: string): void {
    const command = initiativePauseCommand(message);
    if (command === "focus") this.pause(focusPauseDuration(this.focusDuration.value));
    else if (command === "quiet") this.pause(45_000);
    else if (command === "resume") this.endPause();
  }

  public get temporarilyPaused(): boolean {
    return performance.now() < this.pauseUntil;
  }

  private pause(durationMs: number): void {
    if (this.pauseTimer !== null) clearTimeout(this.pauseTimer);
    this.pauseUntil = Math.max(this.pauseUntil, performance.now() + durationMs);
    this.pauseTimer = setTimeout(() => this.endPause(), Math.max(0, this.pauseUntil - performance.now()));
    this.clear();
    this.voice.onContextChange?.();
  }

  private endPause(): void {
    if (this.pauseTimer !== null) clearTimeout(this.pauseTimer);
    this.pauseTimer = null;
    this.pauseUntil = 0;
    this.clear();
    this.voice.onContextChange?.();
  }

  private valid(): boolean {
    return this.memories.some((item) => this.offer && item.id === this.offer.memory_id &&
      item.enabled !== false && item.revision === this.offer.revision);
  }

  public isQuiet(): boolean {
    const current = nowMinute();
    const start = minute(this.start.value), end = minute(this.end.value);
    return start === end || (start < end ? current >= start && current < end : current >= start || current < end);
  }

  public get editing(): boolean {
    // The composer may clear or replace its value programmatically.
    return this.composing || !!this.input?.value.trim();
  }

  private isAllowed(): boolean {
    return this.canShow && this.enabled.checked && !this.temporarilyPaused
      && this.memoryAllowed && !this.editing && !this.isQuiet()
      && (!this.offer?.intent || (this.model.checked && !this.model.disabled)) && this.valid();
  }

  private canPlan(): boolean {
    return this.canShow && this.enabled.checked && this.model.checked && !this.model.disabled
      && !this.temporarilyPaused && this.memoryAllowed && !this.editing && !this.isQuiet()
      && !document.hidden && document.hasFocus() && !document.querySelector("dialog[open]");
  }

  private stopPlanning(notify: boolean): void {
    const pending = this.pending;
    this.pending = null;
    if (this.planTimer !== null) clearTimeout(this.planTimer);
    this.planTimer = null;
    this.planRequest?.abort();
    this.planRequest = null;
    // Retire an already dispatched proposal when focus, consent or turn ownership is lost.
    if (pending && this.pendingRequested && notify) {
      void fetch("/api/proactive/offer", {
        method: "POST", headers: { "Content-Type": "application/json" }, signal: AbortSignal.timeout(2500),
        body: JSON.stringify({
          offer: pending.plan_offer, session_id: this.sessionId, options: { enabled: false },
        }),
      }).catch(() => undefined);
    }
    this.pendingRequested = false;
  }

  private scheduleNextPoll(pending: Pending): void {
    this.nextPollAt = Date.now() + (pending.reason === "model_later" ? pending.retry_after_ms : 800);
  }

  private schedulePlanning(): void {
    if (!this.pending) return;
    if (Date.now() >= this.pendingUntil) { this.stopPlanning(true); return; }
    if (!this.canPlan()) {
      if (this.pendingRequested) this.stopPlanning(true);
      return;
    }
    if (this.planTimer !== null || this.planRequest) return;
    this.planTimer = setTimeout(() => {
      this.planTimer = null;
      if (this.canPlan()) void this.pollPlan();
      if (this.pending && Date.now() >= this.pendingUntil) this.stopPlanning(true);
    }, Math.max(0, Math.min(this.pendingUntil, this.nextPollAt) - Date.now()));
  }

  private async pollPlan(): Promise<void> {
    const pending = this.pending;
    const options = this.turnOptions().proactive;
    if (!pending || !options?.model_planning || !this.canPlan()) return;
    if (Date.now() >= this.pendingUntil) { this.stopPlanning(true); return; }
    const request = new AbortController();
    this.planRequest = request;
    this.pendingRequested = true;
    try {
      const result = await fetch("/api/proactive/offer", {
        method: "POST", headers: { "Content-Type": "application/json" },
        signal: AbortSignal.any([request.signal, AbortSignal.timeout(2500)]),
        body: JSON.stringify({ offer: pending.plan_offer, session_id: this.sessionId, options }),
      });
      const update = parseProactiveUpdate(result.ok ? await result.json() : null);
      if (this.pending !== pending || request.signal.aborted || !this.canPlan()) return;
      if (update?.action === "pending" && update.plan_offer === pending.plan_offer) {
        this.pending = update;
        this.scheduleNextPoll(update);
        return;
      }
      this.stopPlanning(false);
      if (update?.action === "suggest") this.show(update);
    } catch {
      if (this.pending === pending) this.stopPlanning(true);
    } finally {
      if (this.planRequest === request) this.planRequest = null;
      this.schedulePlanning();
    }
  }

  private stopVoice(): void {
    if (this.voiceTimer !== null) clearTimeout(this.voiceTimer);
    this.voiceTimer = null;
    this.voiceClaim?.abort(); this.voiceClaim = null;
    this.voice.stop();
  }

  private render(): void {
    this.resume.hidden = !this.temporarilyPaused;
    this.schedulePlanning();
    this.offerPanel.hidden = !this.offer || !this.isAllowed();
    if (!this.isAllowed() || !this.canSpeak || !this.speak.checked) { this.stopVoice(); return; }
    if (this.voiceTimer !== null || !this.offer?.speech_offer || this.requestedVoice) return;
    this.voiceTimer = setTimeout(() => {
      this.voiceTimer = null;
      if (this.canSpeak && this.isAllowed() && this.speak.checked && this.voice.canPlay()) void this.claimVoice();
    }, 1100);
  }

  private async claimVoice(): Promise<void> {
    const offer = this.offer;
    const options = this.turnOptions().proactive;
    if (!offer?.speech_offer || !options) return;
    this.requestedVoice = true;
    const claim = new AbortController();
    this.voiceClaim = claim;
    try {
      const response = await fetch("/api/proactive/claim", { method: "POST", signal: AbortSignal.any([claim.signal, AbortSignal.timeout(4000)]),
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ offer: offer.speech_offer, session_id: this.sessionId, options }),
      });
      const body: unknown = response.ok ? await response.json() : null;
      if (!claim.signal.aborted && this.offer === offer && this.canSpeak && this.speak.checked
        && this.isAllowed() && this.voice.canPlay()
        && body && typeof body === "object" && "text" in body && typeof body.text === "string"
        && body.text.trim() && body.text.length <= 80) {
        const token = "delivery_token" in body && isInitiativeToken(body.delivery_token) ? body.delivery_token : null;
        // Both local and model-backed speech recheck ownership just before playback.
        if (!token) return;
        this.voice.play(body.text, (signal) => this.authorizePlayback(offer, token, signal), offer.intent);
      }
    } catch { /* Retain the text suggestion. */ }
    finally { if (this.voiceClaim === claim) this.voiceClaim = null; }
  }

  private async authorizePlayback(offer: ProactiveOffer, token: string, signal: AbortSignal): Promise<boolean> {
    const allowed = () => !signal.aborted && this.offer === offer && this.canSpeak && this.speak.checked
      && this.isAllowed() && this.voice.canPlay();
    const options = this.turnOptions().proactive;
    if (!allowed() || !options || (offer.intent && !options.model_planning)) return false;
    try {
      const response = await fetch("/api/proactive/delivery", {
        method: "POST", headers: { "Content-Type": "application/json" },
        signal: AbortSignal.any([signal, AbortSignal.timeout(2500)]),
        body: JSON.stringify({ offer: token, session_id: this.sessionId, options }),
      });
      return response.ok && allowed();
    } catch { return false; }
  }
}
