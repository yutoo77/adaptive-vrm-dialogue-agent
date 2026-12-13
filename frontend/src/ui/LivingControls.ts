import { watchCaption } from "./captionFlow";
import {
  isInitiativeToken, isModernInitiativeLine, parseAuthorizedPresentation, parseProactiveUpdate, QUIET_GAP_MS,
} from "../dialogue/proactive";
import { focusPauseDuration, initiativePauseCommand, initiativeQuietDuration } from "../dialogue/focusPause";
import { parseSpeechRateAdjustment, record } from "../dialogue/AdaptiveStage";
import type { DialogueOptions, PersistentMemoryItem, ProactiveOffer, ProactiveUpdate } from "../dialogue/types";
import type { SpeechRateAdjustment } from "../speech/types";

type Pending = Extract<ProactiveUpdate, { action: "pending" }>;
const PREFERENCES_KEY = "adaptive.everyday-initiative.v1";
const SESSION_PAUSE_KEY = "adaptive.everyday-initiative.pause.v1";
const CLOCK_TIME = /^(?:[01]\d|2[0-3]):[0-5]\d$/u;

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
  private readonly idle: HTMLInputElement;
  private readonly modelOption: HTMLElement;
  private readonly deep: HTMLInputElement;
  private readonly start: HTMLInputElement;
  private readonly end: HTMLInputElement;
  private readonly focusDuration: HTMLSelectElement;
  private readonly resume: HTMLButtonElement;
  private readonly summary: HTMLElement;
  private readonly pauseNote: HTMLElement | null;
  private readonly allDay: HTMLElement | null;
  private readonly offerPanel: HTMLElement;
  private readonly proceed: HTMLButtonElement;
  private readonly caption: HTMLSpanElement;
  private readonly keepVisible: HTMLInputElement;
  private readonly input: HTMLTextAreaElement | null;
  private readonly events = new AbortController();
  private offer: ProactiveOffer | null = null;
  private pauseUntil: number | null = 0;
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
  private quietPending = false;
  private quietWaitStarted = false;
  private quietOffer = false;
  private canWaitForQuiet = true;
  private planTimer: ReturnType<typeof setTimeout> | null = null;
  private planRequest: AbortController | null = null;
  private composing = false;
  private scheduledDisplay = 0;
  private displayedOffer: ProactiveOffer | null = null;
  private acknowledged = false;
  private passive = false;
  private clearLayout?: () => void;
  private retirement: ReturnType<typeof setTimeout> | null = null;
  private renderedOffer: ProactiveOffer | null = null;
  private presentationRequest: AbortController | null = null;
  private presentationRequested = false;
  private quietTimer: ReturnType<typeof setTimeout> | null = null;

  public constructor(root: HTMLElement, appendDraft: (value: string) => boolean,
    private readonly voice: {
      canPlay: () => boolean;
      isPlaying: () => boolean;
      onDelivered: (text: string) => void;
      onContextChange?: () => void;
      play: (text: string, authorize: (signal: AbortSignal) => Promise<boolean>,
        intent?: ProactiveOffer["intent"], onCompleted?: () => void, rateAdjustment?: SpeechRateAdjustment) => void;
      stop: () => void;
    },
  ) {
    this.enabled = root.querySelector<HTMLInputElement>("#living-initiative")!;
    this.speak = root.querySelector<HTMLInputElement>("#living-speak")!;
    this.model = root.querySelector<HTMLInputElement>("#living-model-initiative")!;
    this.idle = root.querySelector<HTMLInputElement>("#living-idle-initiative")!;
    this.modelOption = root.querySelector<HTMLElement>("#living-model-option")!;
    this.deep = root.querySelector<HTMLInputElement>("#living-deep")!;
    this.start = root.querySelector<HTMLInputElement>("#living-quiet-start")!;
    this.end = root.querySelector<HTMLInputElement>("#living-quiet-end")!;
    this.focusDuration = root.querySelector<HTMLSelectElement>("#living-focus-duration")!;
    this.resume = root.querySelector<HTMLButtonElement>("#living-resume")!;
    this.summary = root.querySelector<HTMLElement>("#settings-summary-initiative")!;
    this.offerPanel = root.querySelector<HTMLElement>("#living-offer")!;
    this.proceed = root.querySelector<HTMLButtonElement>("#living-offer-use")!;
    this.caption = document.createElement("span");
    this.caption.className = "living-caption";
    this.caption.hidden = true;
    this.proceed.after(this.caption);
    this.keepVisible = root.querySelector<HTMLInputElement>("#living-keep-visible")!;
    this.pauseNote = root.querySelector("#living-pause-note");
    this.allDay = root.querySelector("#quiet-all-day");
    this.restoreLocalSettings();
    const options = root.querySelector<HTMLElement>("#initiative-options")!;
    const showOptions = (): void => {
      options.hidden = !this.enabled.checked;
      // A conversation pause also quiets local reactions with initiative off.
      // Lifting it must never implicitly enable the master switch.
      this.resume.textContent = this.enabled.checked ? "声かけを再開" : "一時停止を解除";
    };
    showOptions();
    this.renderPause();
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
      showOptions();
      this.speak.disabled = !this.enabled.checked;
      this.model.disabled = !this.modelAvailable || !this.enabled.checked;
      if (!this.enabled.checked) { this.speak.checked = false; this.model.checked = false; }
      this.syncIdleSetting();
      this.saveLocalSettings();
      this.clear();
    }, { signal });
    this.model.addEventListener("change", () => {
      this.syncIdleSetting();
      this.clear();
    }, { signal });
    this.idle.addEventListener("change", () => {
      if (!this.idle.checked) this.cancelQuietGap();
      this.voice.onContextChange?.();
    }, { signal });
    this.speak.addEventListener("change", () => {
      this.saveLocalSettings();
      if (!this.speak.checked) {
        this.stopVoice();
        this.scheduleRetirement();
      }
    }, { signal });
    this.keepVisible.addEventListener("change", () => {
      this.saveLocalSettings();
      this.scheduleRetirement();
    }, { signal });
    this.offerPanel.addEventListener("focusin", () => this.cancelRetirement(), { signal });
    this.offerPanel.addEventListener("focusout", () => this.scheduleRetirement(), { signal });
    for (const field of [this.start, this.end, this.focusDuration]) field.addEventListener("change", () => {
      this.saveLocalSettings();
      this.clearQuietTimer();
      this.voice.onContextChange?.();
      this.render();
    }, { signal });
    root.querySelector("#living-offer-pause")?.addEventListener("click", () => {
      this.pause(focusPauseDuration(this.focusDuration.value));
    }, { signal });
    this.resume.addEventListener("click", () => this.endPause(), { signal });
    this.proceed.addEventListener("click", async () => {
      const offer = this.offer;
      const rendered = this.renderedOffer;
      if (!offer || !rendered || this.passive || !this.isAllowed()) return;
      if (offer.reason === "everyday") {
        this.input?.focus();
        return; // The question is already displayed; the user's response is always their own words.
      }
      this.proceed.disabled = true;
      try {
        const params = new URLSearchParams({ revision: String(offer.revision), intent: rendered.intent ?? "continue_topic" });
        const response = await fetch(`/api/memories/${offer.memory_id}/follow-up?${params}`, {
          signal: AbortSignal.timeout(4_000),
        });
        const body: unknown = response.ok ? await response.json() : null;
        if (this.offer === offer && !this.passive && this.isAllowed() && body && typeof body === "object" && "draft" in body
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
    this.syncIdleSetting();
  }

  public turnOptions(): Pick<DialogueOptions, "proactive" | "deep_reasoning"> {
    return {
      ...(this.deep.checked && !this.deep.disabled ? { deep_reasoning: true } : {}),
      ...(this.enabled.checked ? { proactive: {
        enabled: true, everyday: true, paused: this.temporarilyPaused, local_minute: nowMinute(),
        quiet_start: minute(this.start.value), quiet_end: minute(this.end.value),
        use_memory: this.memoryAllowed,
        ...(this.speak.checked ? { speak: true } : {}),
        ...(this.model.checked && !this.model.disabled ? { model_planning: true } : {}),
        ...(this.idle.checked && !this.idle.disabled ? { quiet_gap: true } : {}),
      } } : {}),
    };
  }

  public updateMemories(items: readonly PersistentMemoryItem[]): void {
    this.memories = items;
    if (this.offer && !this.valid()) this.clear();
  }

  public setMemoryAllowed(allowed: boolean): void {
    if (this.memoryAllowed === allowed) return;
    this.memoryAllowed = allowed;
    this.clear(); // A different memory scope needs a fresh completed turn.
  }

  public setCanShow(allowed: boolean, voiceAllowed: boolean, canWaitForQuiet = allowed): void {
    if (!voiceAllowed && (this.voiceTimer !== null || this.voiceClaim !== null)) this.requestedVoice = true;
    this.canShow = allowed;
    this.canSpeak = voiceAllowed;
    this.canWaitForQuiet = canWaitForQuiet;
    this.render();
  }

  public receive(offer: ProactiveUpdate | null | undefined, sessionId: string): void {
    this.clear();
    if (!offer || !this.enabled.checked || this.temporarilyPaused) return;
    this.sessionId = sessionId;
    if (offer.action === "pending") {
      if (!this.model.checked || this.model.disabled) return;
      this.pending = offer;
      this.quietPending = offer.reason === "model_pending" && offer.quiet_gap === true;
      this.pendingUntil = Date.now() + (this.quietPending ? 72_000 : 38_000);
      this.scheduleNextPoll(offer);
      this.render();
      return;
    }
    this.show(offer);
  }

  private show(offer: ProactiveOffer, quiet = false): void {
    this.offer = offer;
    this.quietOffer = quiet;
    this.requestedVoice = false;
    if (!offer.verify_display) this.setPresentation(offer);
    this.timeout = setTimeout(() => {
      if (this.acknowledged && this.displayedOffer && this.renderedOffer?.preview
        && (this.keepVisible.checked || this.editing)) {
        this.retainCaption();
        this.render();
      } else this.clear();
    }, this.durationLimit);
    this.render();
  }

  private setPresentation(offer: ProactiveOffer): void {
    this.clearLayout?.();
    this.renderedOffer = offer;
    const topic = offer.label === "前の話の続きを話す" ? "前の話" : `「${offer.label}」`;
    this.proceed.textContent = offer.reason === "everyday" ? (offer.preview ?? "")
      : offer.presentation === "prepared" ? `${topic}の下書きを使う`
      : offer.preview ?? (offer.intent === "check_in" ? `${topic}のその後を話す`
      : offer.intent === "plan_next_step" ? `${topic}の次を考える` : `${topic}の続きを話す`);
    // Visual line fragments must not add pauses or spaces to the button name.
    this.proceed.setAttribute("aria-label", this.proceed.textContent);
    this.clearLayout = watchCaption(this.proceed, true);
  }

  public clear(): void {
    this.clearLayout?.();
    this.stopPlanning(true);
    const offer = this.offer;
    const token = offer?.verify_display ? (this.displayedOffer === offer
      ? (offer.speech_offer ?? offer.display_offer) : (offer.display_offer ?? offer.speech_offer)) : null;
    this.offer = null;
    this.quietOffer = false;
    this.presentationRequest?.abort();
    this.presentationRequest = null;
    this.presentationRequested = false;
    this.renderedOffer = null;
    this.acknowledged = false;
    this.passive = false;
    this.caption.hidden = true;
    this.caption.textContent = "";
    this.proceed.hidden = false;
    this.offerPanel.removeAttribute("data-passive");
    this.cancelRetirement();
    this.proceed.textContent = "";
    this.proceed.removeAttribute("aria-label");
    this.stopVoice();
    this.displayedOffer = null;
    if (this.scheduledDisplay) cancelAnimationFrame(this.scheduledDisplay);
    this.scheduledDisplay = 0;
    if (this.timeout !== null) clearTimeout(this.timeout);
    this.timeout = null;
    this.clearQuietTimer();
    if (token) {
      void fetch("/api/proactive/cancel", {
        method: "POST", headers: { "Content-Type": "application/json" },
        signal: AbortSignal.timeout(2500), keepalive: true,
        body: JSON.stringify({ offer: token, session_id: this.sessionId }),
      }).catch(() => undefined);
    }
    this.render();
  }

  public cancelQuietGap(): void {
    if (this.quietPending || this.quietOffer) this.clear();
  }

  private syncIdleSetting(): void {
    this.idle.disabled = !this.enabled.checked || !this.model.checked || this.model.disabled;
    if (this.idle.disabled) this.idle.checked = false;
  }

  public dispose(): void {
    this.events.abort();
    if (this.pauseTimer !== null) clearTimeout(this.pauseTimer);
    this.clear();
  }

  public noteUserMessage(message: string): void {
    const command = initiativePauseCommand(message);
    if (command === "focus") this.pause(focusPauseDuration(this.focusDuration.value));
    else if (command === "quiet") this.pause(initiativeQuietDuration(message));
    else if (command === "resume") this.endPause();
  }

  public get temporarilyPaused(): boolean {
    return this.pauseUntil === null || Date.now() < this.pauseUntil;
  }

  private pause(durationMs: number | null): void {
    if (this.pauseTimer !== null) clearTimeout(this.pauseTimer);
    this.pauseUntil = durationMs === null || this.pauseUntil === null
      ? null : Math.max(this.pauseUntil, Date.now() + durationMs);
    this.schedulePauseExpiry();
    this.savePause();
    this.clear();
    this.voice.onContextChange?.();
  }

  private endPause(): void {
    if (this.pauseTimer !== null) clearTimeout(this.pauseTimer);
    this.pauseTimer = null;
    this.pauseUntil = 0;
    this.savePause();
    this.clear();
    this.voice.onContextChange?.();
  }

  private valid(): boolean {
    const offer = this.offer;
    return !!offer && (offer.reason === "everyday" || (this.memoryAllowed && this.memories.some((item) =>
      item.id === offer.memory_id && item.enabled !== false && item.revision === offer.revision)));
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
      && !this.editing && !this.isQuiet()
      && !document.hidden && document.hasFocus() && !document.querySelector("dialog[open]")
      && (!this.offer?.intent || (this.model.checked && !this.model.disabled)) && this.valid();
  }

  private canPlan(): boolean {
    return this.canShow && this.enabled.checked && this.model.checked && !this.model.disabled
      && !this.temporarilyPaused && !this.editing && !this.isQuiet()
      && !document.hidden && document.hasFocus() && !document.querySelector("dialog[open]");
  }

  private canKeepQuietGap(): boolean {
    return this.canWaitForQuiet && this.idle.checked && !this.idle.disabled &&
      !this.temporarilyPaused && !this.editing && !this.isQuiet()
      && !document.hidden && document.hasFocus() && !document.querySelector("dialog[open]");
  }

  private stopPlanning(notify: boolean): void {
    const pending = this.pending;
    const dispatched = this.quietPending || this.pendingRequested;
    this.pending = null;
    this.quietPending = false;
    this.quietWaitStarted = false;
    if (this.planTimer !== null) clearTimeout(this.planTimer);
    this.planTimer = null;
    this.planRequest?.abort();
    this.planRequest = null;
    // Retire an already dispatched proposal when focus, consent or turn ownership is lost.
    if (pending && dispatched && notify) {
      void fetch("/api/proactive/offer", {
        method: "POST", headers: { "Content-Type": "application/json" }, signal: AbortSignal.timeout(2500), keepalive: true,
        body: JSON.stringify({
          offer: pending.plan_offer, session_id: this.sessionId, options: { enabled: false },
        }),
      }).catch(() => undefined);
    }
    this.pendingRequested = false;
  }

  private scheduleNextPoll(pending: Pending): void {
    this.nextPollAt = Date.now() + (pending.retry_after_ms ?? 800);
  }

  private schedulePlanning(): void {
    if (!this.pending) return;
    if (Date.now() >= this.pendingUntil) { this.stopPlanning(true); return; }
    if (this.quietPending && (!this.canKeepQuietGap() || (this.quietWaitStarted && !this.canPlan()))) {
      this.stopPlanning(true);
      return;
    }
    if (!this.canPlan()) {
      if (this.pendingRequested) this.stopPlanning(true);
      return;
    }
    if (this.quietPending && !this.quietWaitStarted) {
      // Start the single uninterrupted gap after the completed response and
      // its playback release the foreground; never rearm a retired ticket.
      this.quietWaitStarted = true;
      this.nextPollAt = Date.now() + QUIET_GAP_MS;
    }
    if (this.planTimer !== null || this.planRequest) return;
    this.planTimer = setTimeout(() => {
      this.planTimer = null;
      if (this.canPlan() && (!this.quietPending || this.canKeepQuietGap())) void this.pollPlan();
      else if (this.quietPending) this.stopPlanning(true);
      if (this.pending && Date.now() >= this.pendingUntil) this.stopPlanning(true);
    }, Math.max(0, Math.min(this.pendingUntil, this.nextPollAt) - Date.now()));
  }

  private async pollPlan(): Promise<void> {
    const pending = this.pending;
    const options = this.turnOptions().proactive;
    if (!pending || !options?.model_planning || !this.canPlan()) return;
    if (this.quietPending && (!options.quiet_gap || !this.canKeepQuietGap())) {
      this.stopPlanning(true);
      return;
    }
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
      if (this.pending !== pending || request.signal.aborted || !this.canPlan()
        || (this.quietPending && !this.canKeepQuietGap())) return;
      if (update?.action === "pending" && update.plan_offer === pending.plan_offer) {
        this.pending = update;
        this.scheduleNextPoll(update);
        return;
      }
      const quiet = this.quietPending;
      this.stopPlanning(false);
      if (update?.action === "suggest") this.show(update, quiet);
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

  // A line already on screen can remain readable, never executable, while the
  // user drafts a reply. Retaining it does not extend the offer's lifetime.
  private retainCaption(): void {
    if (this.passive || !this.renderedOffer?.preview || this.displayedOffer !== this.offer) return;
    this.passive = true;
    this.requestedVoice = true;
    this.proceed.hidden = true;
    this.caption.textContent = this.renderedOffer.preview;
    this.caption.hidden = false;
    this.clearLayout?.();
    this.clearLayout = watchCaption(this.caption, true);
    this.offerPanel.setAttribute("data-passive", "");
    this.stopVoice();
  }

  private cancelRetirement(): void {
    if (this.retirement !== null) clearTimeout(this.retirement);
    this.retirement = null;
    this.offerPanel.removeAttribute("data-retiring");
  }

  private holdCaption(): boolean {
    return this.keepVisible.checked || this.editing || this.offerPanel.contains(document.activeElement)
      || this.voiceClaim !== null || this.voice.isPlaying();
  }

  private scheduleRetirement(): void {
    if (!this.displayedOffer || !this.renderedOffer?.preview || this.holdCaption()) {
      this.cancelRetirement();
      return;
    }
    if (this.retirement !== null) return;
    // Allow time to read and consider a reply, counted from paint or playback
    // completion, not from generation. The history receipt outlives this UI.
    const readingMs = Math.max(10_000, 5_000 + [...this.renderedOffer.preview].length * 200);
    this.retirement = setTimeout(() => {
      if (this.holdCaption()) { this.cancelRetirement(); return; }
      this.offerPanel.setAttribute("data-retiring", "");
      this.retirement = setTimeout(() => {
        if (this.holdCaption()) this.cancelRetirement();
        else this.clear();
      }, 800);
    }, readingMs);
  }

  private render(): void {
    if (this.displayedOffer && this.renderedOffer?.preview && !this.isAllowed()
      && (this.editing || this.keepVisible.checked || document.querySelector("dialog[open]"))) this.retainCaption();
    if (this.quietOffer && !this.passive && (!this.isAllowed() || !this.canKeepQuietGap())) { this.clear(); return; }
    this.renderPause();
    if (this.allDay) this.allDay.hidden = this.start.value !== this.end.value;
    this.scheduleQuietBoundary();
    this.schedulePlanning();
    const offer = this.offer;
    const allowed = !this.passive && this.isAllowed();
    if (!allowed) this.presentationRequest?.abort();
    else if (offer?.verify_display && offer.display_offer && !this.presentationRequested) {
      void this.authorizePresentation(offer, offer.display_offer);
    }
    this.offerPanel.hidden = !this.renderedOffer || (!allowed && !this.passive);
    if (!this.offerPanel.hidden && offer?.display_offer && this.renderedOffer?.preview
      && this.renderedOffer.presentation !== "prepared" && offer !== this.displayedOffer && !this.scheduledDisplay) {
      // Wait for the DOM to have been visible across a paint opportunity, not merely assigned a string.
      const session = this.sessionId;
      this.scheduledDisplay = requestAnimationFrame(() => {
        this.scheduledDisplay = requestAnimationFrame(() => {
          this.scheduledDisplay = 0;
          if (this.offer !== offer || this.offerPanel.hidden || !this.isAllowed() || document.hidden
              || !document.hasFocus() || document.querySelector("dialog[open]")) return;
          const box = this.proceed.getBoundingClientRect();
          if (!box.width || !box.height || box.bottom <= 0 || box.top >= window.innerHeight
              || box.right <= 0 || box.left >= window.innerWidth) return;
          this.displayedOffer = offer;
          this.reportObserved(offer, session, offer.display_offer!, "display", this.renderedOffer?.preview);
          this.scheduleRetirement();
        });
      });
    }
    const allowSpeech = allowed && this.canSpeak && this.speak.checked;
    if (!allowSpeech) this.stopVoice();
    this.scheduleRetirement();
    if (!allowSpeech || this.voiceTimer !== null || !this.offer?.speech_offer || this.requestedVoice) return;
    this.voiceTimer = setTimeout(() => {
      this.voiceTimer = null;
      if (this.canSpeak && this.isAllowed() && this.speak.checked && this.voice.canPlay()) void this.claimVoice();
    }, 1100);
  }

  private async authorizePresentation(offer: ProactiveOffer, token: string): Promise<void> {
    const options = this.turnOptions().proactive;
    if (!options || !this.isAllowed()) return;
    const session = this.sessionId;
    const request = new AbortController();
    this.presentationRequest = request;
    this.presentationRequested = true;
    try {
      const response = await fetch("/api/proactive/presentation", {
        method: "POST", headers: { "Content-Type": "application/json" },
        signal: AbortSignal.any([request.signal, AbortSignal.timeout(2500)]),
        body: JSON.stringify({ offer: token, session_id: session, options }),
      });
      const presentation = parseAuthorizedPresentation(response.ok ? await response.json() : null, offer);
      if (!presentation || request.signal.aborted || this.offer !== offer || this.sessionId !== session ||
        !this.isAllowed() || (this.quietOffer && !this.canKeepQuietGap())) return;
      this.setPresentation(presentation);
      this.render();
    } catch { /* Do not show or retry an unauthorized presentation. */ }
    finally { if (this.presentationRequest === request) this.presentationRequest = null; }
  }

  private async claimVoice(): Promise<void> {
    const offer = this.offer;
    const options = this.turnOptions().proactive;
    if (!offer?.speech_offer || !options) return;
    this.requestedVoice = true;
    const claim = new AbortController();
    this.voiceClaim = claim;
    this.cancelRetirement();
    try {
      const response = await fetch("/api/proactive/claim", { method: "POST", signal: AbortSignal.any([claim.signal, AbortSignal.timeout(4000)]),
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ offer: offer.speech_offer, session_id: this.sessionId, options }),
      });
      const body: unknown = response.ok ? await response.json() : null;
      if (!claim.signal.aborted && this.offer === offer && this.canSpeak && this.speak.checked
        && this.isAllowed() && this.voice.canPlay()
        && body && typeof body === "object" && "text" in body && typeof body.text === "string"
        && body.text.trim() && body.text.length <= 80
        && (!offer.verify_display || isModernInitiativeLine(body.text))) {
        const token = "delivery_token" in body && isInitiativeToken(body.delivery_token) ? body.delivery_token : null;
        // Both local and model-backed speech recheck ownership just before playback.
        if (!token) return;
        const session = this.sessionId;
        const rate = offer.verify_display && "rate_adjustment" in body ? record(body.rate_adjustment) : null;
        const adjustment = parseSpeechRateAdjustment(rate?.["percent"], rate?.["source"]) ?? undefined;
        const text = body.text;
        this.voice.play(text, (signal) => this.authorizePlayback(offer, token, signal), offer.intent,
          () => this.reportObserved(offer, session, token, "speech", text), adjustment);
      }
    } catch { /* Retain the text suggestion. */ }
    finally {
      if (this.voiceClaim === claim) {
        this.voiceClaim = null;
        this.scheduleRetirement();
      }
    }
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

  private reportObserved(offer: ProactiveOffer, session: string, token: string, modality: "display" | "speech",
    text?: string): void {
    const options = this.turnOptions().proactive;
    if (this.offer !== offer || this.sessionId !== session || !options || options.paused ||
      (this.quietOffer && !this.canKeepQuietGap())) return;
    void fetch("/api/proactive/heard", {
      method: "POST", headers: { "Content-Type": "application/json" }, signal: AbortSignal.timeout(2500),
      body: JSON.stringify({ offer: token, session_id: session, options, modality }),
    }).then((response) => {
      // Both modalities still report their own receipts to Core. Mirror its
      // single conversation entry, never a draft label or unconfirmed packet.
      if (!text || this.acknowledged || this.offer !== offer
          || this.sessionId !== session || !this.valid()) return;
      if (response.status !== 204) {
        if (modality === "display" && response.status === 409) this.clear();
        return;
      }
      this.acknowledged = true;
      this.voice.onDelivered(text);
    }).catch(() => undefined);
  }

  private renderPause(): void {
    const paused = this.temporarilyPaused;
    if (!paused && document.activeElement === this.resume) this.enabled.focus({ preventScroll: true });
    this.resume.hidden = !paused;
    const state = !this.enabled.checked ? "オフ" : paused ? "一時停止中" : "オン";
    if (this.summary.textContent !== state) this.summary.textContent = state;
    if (this.pauseNote) {
      const note = !paused ? "" : this.pauseUntil === null ? "声かけを一時停止中"
        : new Date(this.pauseUntil).toLocaleTimeString("ja-JP", { hour: "2-digit", minute: "2-digit" }) + "まで一時停止中";
      if (this.pauseNote.textContent !== note) this.pauseNote.textContent = note;
    }
  }

  private schedulePauseExpiry(): void {
    this.pauseTimer = this.pauseUntil !== null && this.pauseUntil > Date.now()
      ? setTimeout(() => this.endPause(), this.pauseUntil - Date.now()) : null;
  }

  private clearQuietTimer(): void {
    if (this.quietTimer !== null) clearTimeout(this.quietTimer);
    this.quietTimer = null;
  }

  private scheduleQuietBoundary(): void {
    if (this.quietTimer !== null || !(this.offer || this.pending) || this.start.value === this.end.value) return;
    const now = new Date();
    const boundary = minute(this.isQuiet() ? this.end.value : this.start.value);
    const next = new Date(now);
    next.setHours(Math.floor(boundary / 60), boundary % 60, 0, 0);
    if (next <= now) next.setDate(next.getDate() + 1);
    this.quietTimer = setTimeout(() => {
      this.quietTimer = null;
      this.voice.onContextChange?.();
      this.render();
    }, next.getTime() - now.getTime());
  }

  private restoreLocalSettings(): void {
    try {
      const data = JSON.parse(localStorage.getItem(PREFERENCES_KEY) ?? "null") as Record<string, unknown> | null;
      if (data) {
        this.enabled.checked = data.enabled === true;
        this.speak.disabled = !this.enabled.checked;
        this.speak.checked = this.enabled.checked && data.speak === true;
        this.keepVisible.checked = data.keepVisible === true;
        if (typeof data.start === "string" && CLOCK_TIME.test(data.start)) this.start.value = data.start;
        if (typeof data.end === "string" && CLOCK_TIME.test(data.end)) this.end.value = data.end;
        if (data.focus === "5" || data.focus === "15" || data.focus === "30") this.focusDuration.value = data.focus;
      }
      const pause = sessionStorage.getItem(SESSION_PAUSE_KEY);
      const expires = Number(pause);
      if (pause === "manual") this.pauseUntil = null;
      else if (Number.isSafeInteger(expires) && expires > Date.now() && expires <= Date.now() + 86_400_000) {
        this.pauseUntil = expires;
      }
      this.schedulePauseExpiry();
    } catch { /* Optional browser storage. */ }
  }

  private saveLocalSettings(): void {
    try {
      localStorage.setItem(PREFERENCES_KEY, JSON.stringify({
        enabled: this.enabled.checked, speak: this.speak.checked, start: this.start.value,
        end: this.end.value, focus: this.focusDuration.value, keepVisible: this.keepVisible.checked,
      }));
    } catch { /* Operation remains valid without storage. */ }
  }

  private savePause(): void {
    try {
      if (!this.temporarilyPaused) sessionStorage.removeItem(SESSION_PAUSE_KEY);
      else sessionStorage.setItem(SESSION_PAUSE_KEY, this.pauseUntil === null ? "manual" : String(this.pauseUntil));
    } catch { /* Operation remains valid without storage. */ }
  }
}
