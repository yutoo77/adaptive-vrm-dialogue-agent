import {
  performanceEmotionToState,
  type CharacterState,
  type PerformancePlan,
} from "../types/character";
import { DialogueApiError } from "./DialogueClient";
import type { AdaptivePolicy, SpeechStageCue } from "./AdaptiveStage";
import type { SpeechRateAdjustment } from "../speech/types";
import type {
  AIContextTrace,
  DialogueCancellationResponse,
  DialogueHealth,
  DialogueOptions,
  DialogueResponse,
  DialogueRole,
  EmotionalContinuity,
  MemoryCandidate,
  MemoryWriteOptions,
  PersistentMemoryClearResponse,
  PersistentMemoryDeleteResponse,
  PersistentMemoryItem,
  PersistentMemoryListResponse,
  PersistentMemoryMutationResponse,
  ResponseStyle,
  SessionResetResponse,
  SharedDecisionDraft,
} from "./types";

export interface DialogueGateway {
  readonly getHealth: (signal?: AbortSignal) => Promise<DialogueHealth>;
  readonly sendMessage: (
    message: string,
    sessionId: string,
    responseStyle: ResponseStyle,
    signal?: AbortSignal,
    options?: DialogueOptions,
  ) => Promise<DialogueResponse>;
  readonly streamMessage?: (
    message: string,
    sessionId: string,
    responseStyle: ResponseStyle,
    onTextDelta: (delta: string) => void,
    signal?: AbortSignal,
    options?: DialogueOptions,
    onStageCue?: (cue: SpeechStageCue) => void,
    onSpeechCadence?: (gapMs: number, adjustment?: SpeechRateAdjustment) => void,
    onTurnStagePolicy?: (policy: AdaptivePolicy) => void,
  ) => Promise<DialogueResponse>;
  readonly cancelActiveDialogue: (sessionId: string) => Promise<DialogueCancellationResponse>;
  readonly resetSession: (sessionId: string, signal?: AbortSignal) => Promise<SessionResetResponse>;
  readonly listMemories: (signal?: AbortSignal) => Promise<PersistentMemoryListResponse>;
  readonly createMemory: (
    content: string,
    signal?: AbortSignal,
    options?: MemoryWriteOptions,
  ) => Promise<PersistentMemoryMutationResponse>;
  readonly createSharedDecision: (
    draft: SharedDecisionDraft, signal?: AbortSignal,
  ) => Promise<PersistentMemoryMutationResponse>;
  readonly updateMemory: (
    memoryId: string,
    content: string,
    signal?: AbortSignal,
    options?: MemoryWriteOptions,
  ) => Promise<PersistentMemoryMutationResponse>;
  readonly deleteMemory: (
    memoryId: string, signal?: AbortSignal, expectedRevision?: number,
  ) => Promise<PersistentMemoryDeleteResponse>;
  readonly clearMemories: (signal?: AbortSignal) => Promise<PersistentMemoryClearResponse>;
}

export interface SpeechOutput {
  readonly speak: (text: string, performance?: PerformancePlan, onStarted?: () => void) => void;
  readonly beginStreaming?: (onStarted?: () => void) => void;
  readonly appendStreamingText?: (delta: string) => void;
  readonly appendStreamingCue?: (cue: SpeechStageCue) => void;
  readonly setSpeechCadence?: (gapMs: number, adjustment?: SpeechRateAdjustment) => void;
  readonly completeStreaming?: (finalText: string, performance?: PerformancePlan) => void;
  readonly toggle: () => void;
  readonly stop: () => void;
  readonly discard?: (announce?: boolean) => void;
  readonly dispose: () => void;
}

export interface DialogueCallbacks {
  readonly onConnectionChange: (health: DialogueHealth | null, errorMessage?: string) => void;
  readonly onConnectionCheck?: (checking: boolean) => void;
  readonly onRejectedDraft?: (message: string) => void;
  readonly onMessage: (role: DialogueRole, text: string) => void;
  readonly onPartialAssistantMessage?: (text: string) => void;
  readonly onCompleteAssistantMessage?: (text: string) => void;
  readonly onDiscardPartialAssistantMessage?: () => void;
  readonly onBusyChange: (busy: boolean) => void;
  readonly onCharacterState: (state: CharacterState) => void;
  readonly onPerformancePlan?: (performance: PerformancePlan) => void;
  readonly onTurnCommitted?: (response: DialogueResponse, userMessage: string) => void;
  readonly onTurnStagePolicy?: (policy: AdaptivePolicy) => void;
  readonly onContinuityChange?: (continuity: EmotionalContinuity) => void;
  readonly onError: (message: string) => void;
  readonly onClearError: () => void;
  readonly onLatency?: (latencyMs: number) => void;
  readonly onResponseTiming?: (stage: ResponseTimingStage, latencyMs: number) => void;
  readonly onMemoryChange?: (turns: number, maxTurns: number) => void;
  readonly onSummaryChange?: (available: boolean) => void;
  readonly onPersistentMemoriesChange?: (items: readonly PersistentMemoryItem[]) => void;
  readonly onPersistentMemoryBusyChange?: (busy: boolean) => void;
  readonly onMemoryNotice?: (message: string) => void;
  readonly onMemoryError?: (message: string | null) => void;
  readonly onMemoryCandidate?: (candidate: MemoryCandidate) => void;
  readonly onMemoryCandidateReviewed?: (candidate: MemoryCandidate) => void;
  readonly onAIContext?: (trace: AIContextTrace | null) => void;
  readonly onCancelled?: () => void;
  readonly onConversationReset?: () => void;
}

export type ResponseTimingStage = "first-text" | "text-complete" | "speech-start";

type SessionIdFactory = () => string;

const REJECTED_BEFORE_COMMIT = new Set([
  "dialogue_provider_changed", "local_engine_offline", "local_model_missing", "local_engine_busy",
  "local_timeout", "local_invalid_response", "local_generation_failed", "dialogue_deadline",
]);
const UNCERTAIN_CONNECTION = new Set(["backend_connection_lost", "backend_unavailable", "incomplete_stream", "client_timeout"]);
const STARTUP_RETRY_DELAY_MS = 350;

function isTransientStartupFailure(error: unknown): boolean {
  return error instanceof DialogueApiError && (error.code === "backend_connection_lost" || error.code === "client_timeout"
    || (error.code === "backend_unavailable" && [502, 503, 504].includes(error.status ?? 0)));
}

function waitForStartupRetry(signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) { reject(signal.reason); return; }
    const abort = (): void => { clearTimeout(timer); reject(signal.reason); };
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", abort);
      resolve();
    }, STARTUP_RETRY_DELAY_MS);
    signal.addEventListener("abort", abort, { once: true });
  });
}

function rejectedBeforeCommit(code: string | null): boolean {
  return code !== null && REJECTED_BEFORE_COMMIT.has(code);
}

export class DialogueController {
  private health: DialogueHealth | null = null;
  private requestController: AbortController | null = null;
  private connectionController: AbortController | null = null;
  private idleTimer: ReturnType<typeof globalThis.setTimeout> | null = null;
  private busy = false;
  private memoryBusy = false;
  private disposed = false;
  private cancelRequested = false;
  private cancellationRequest: Promise<DialogueCancellationResponse> | null = null;
  private sessionId: string;
  private responseStyle: ResponseStyle = "balanced";
  private options: DialogueOptions = {};
  private reflectionEnabled = false;
  private experienceReflectionEnabled = false;

  public constructor(
    private readonly gateway: DialogueGateway,
    private readonly callbacks: DialogueCallbacks,
    private readonly speechOutput: SpeechOutput | null = null,
    private readonly createSessionId: SessionIdFactory = defaultSessionIdFactory,
  ) {
    this.sessionId = this.createSessionId();
  }

  public async initialize(reconnect = false): Promise<void> {
    if (this.disposed || this.connectionController || this.busy || this.memoryBusy) return;
    const controller = new AbortController();
    this.connectionController = controller;
    this.callbacks.onConnectionCheck?.(true);
    try {
      try {
        this.health = await this.gateway.getHealth(controller.signal);
      } catch (error: unknown) {
        if (reconnect || controller.signal.aborted || !isTransientStartupFailure(error)) throw error;
        // The read-only health check can race backend startup; never retry a dialogue or a setting error here.
        await waitForStartupRetry(controller.signal);
        this.health = await this.gateway.getHealth(controller.signal);
      }
      if (!this.disposed) {
        this.callbacks.onConnectionChange(this.health);
        if (!reconnect) {
          this.callbacks.onMemoryChange?.(0, this.health.session_memory_max_turns);
          this.callbacks.onSummaryChange?.(false);
        }
        try {
          if (this.health.persistent_memory_enabled) await this.loadPersistentMemories(controller.signal);
        } catch (error: unknown) {
          if (!this.disposed) this.callbacks.onError(this.getPublicError(error));
        }
      }
    } catch (error: unknown) {
      if (this.disposed) return;
      this.health = null;
      this.callbacks.onConnectionChange(null, this.getPublicError(error));
    } finally {
      if (this.connectionController === controller) this.connectionController = null;
      if (!this.disposed) this.callbacks.onConnectionCheck?.(false);
    }
  }

  public send(
    rawMessage: string, sharedImage?: DialogueOptions["visual_context"],
    extras?: Pick<DialogueOptions, "timed_stage_cues" | "deep_reasoning" | "proactive" |
      "unavailable_visual_reference" | "shared_learning_target" | "shared_learning_quarantined" |
      "shared_memory_owner_text_external" | "shared_learning_focus" | "shared_learning_visual">,
  ): boolean {
    const message = rawMessage.trim();
    if (!message || message.length > 1000 || this.busy || this.disposed || this.connectionController) return false;
    if (this.health?.status !== "ready") {
      this.callbacks.onError("Backendへ接続できていません。起動状態またはAPI設定を確認してください。");
      return false;
    }

    const options = {
      ...this.options,
      ...extras,
      expected_provider: this.health.provider,
      ...(sharedImage ? { visual_context: sharedImage } : {}),
      ...(this.reflectionEnabled ? { reflect_after_turn: true } : {}),
      ...(this.experienceReflectionEnabled ? { experience_reflection: true } : {}),
    };
    void this.performSend(message, this.responseStyle, options);
    return true;
  }

  public setReflectionEnabled(enabled: boolean): void {
    this.reflectionEnabled = enabled;
  }

  public setExperienceReflectionEnabled(enabled: boolean): void {
    this.experienceReflectionEnabled = enabled;
  }

  public getSessionId(): string {
    return this.sessionId;
  }

  public cancelResponse(): boolean {
    if (!this.busy || this.disposed || this.cancelRequested) return false;
    this.cancelRequested = true;
    this.speechOutput?.stop();
    this.clearIdleTimer();
    this.callbacks.onDiscardPartialAssistantMessage?.();
    this.callbacks.onClearError();
    this.callbacks.onCharacterState("idle");

    const activeRequest = this.requestController;
    const cancellation = this.gateway.cancelActiveDialogue(this.sessionId);
    this.cancellationRequest = cancellation;
    void cancellation
      .then((response) => {
        if (response.cancelled) {
          activeRequest?.abort(new DOMException("Response cancelled by the user.", "AbortError"));
        }
      })
      .catch(() => activeRequest?.abort(new DOMException("Cancellation status is unknown.", "AbortError")));
    return true;
  }

  public toggleSpeech(): void {
    if (this.disposed) return;
    // While the model is still writing, never replay a partial reply. A stop
    // silences just this utterance; the current text stream continues to completion.
    if (this.busy) this.speechOutput?.stop();
    else this.speechOutput?.toggle();
  }

  public setResponseStyle(style: ResponseStyle): boolean {
    if (this.busy || this.disposed) return false;
    this.responseStyle = style;
    return true;
  }

  public setDialogueOptions(options: DialogueOptions): void {
    this.options = { ...options };
  }

  public resetConversation(): boolean {
    if (this.busy || this.disposed || this.connectionController) return false;
    if (!this.health) {
      this.callbacks.onError("Backendへ接続できていないため、新しい会話を開始できません。");
      return false;
    }
    void this.performReset();
    return true;
  }

  public addPersistentMemory(rawContent: string, options?: MemoryWriteOptions): boolean {
    const content = rawContent.trim();
    if (!content || content.length > 500 || !this.canMutateMemory()) return false;
    void this.performMemoryMutation(async (signal) => {
      const result = await this.gateway.createMemory(content, signal, options);
      return result.created ? "記憶を追加しました。" : "同じ内容がすでに保存されています。";
    });
    return true;
  }

  public async saveSharedDecision(draft: SharedDecisionDraft): Promise<boolean | null> {
    if (this.options.use_persistent_memory === false || !this.canMutateMemory()) return null;
    let created: boolean | null = null;
    await this.performMemoryMutation(async (signal) => {
      const saved = await this.gateway.createSharedDecision(draft, signal);
      created = saved.created;
      return saved.created ? "選んだ理由を記憶しました。" : "同じ選択と理由がすでに保存されています。";
    });
    return created;
  }

  public updatePersistentMemory(memoryId: string, rawContent: string, options?: MemoryWriteOptions): boolean {
    const content = rawContent.trim();
    if (!isMemoryId(memoryId) || !content || content.length > 500 || !this.canMutateMemory()) return false;
    void this.performMemoryMutation(
      (signal) => this.gateway.updateMemory(memoryId, content, signal, options),
      "記憶を更新しました。",
    );
    return true;
  }

  public approveMemoryCandidate(
    candidate: MemoryCandidate,
    rawContent: string,
    replacementId?: string,
  ): boolean {
    const content = rawContent.trim();
    const replacement = candidate.conflicts.find(({ id }) => id === replacementId);
    if (!content || content.length > 500 || (replacementId && !replacement) || !this.canMutateMemory()) {
      return false;
    }
    const { kind, facet } = candidate;
    void this.performMemoryMutation(async (signal) => {
      const result = replacement
        ? await this.gateway.updateMemory(replacement.id, content, signal, {
            kind, facet, expected_revision: replacement.revision,
          })
        : await this.gateway.createMemory(content, signal, { kind, facet });
      if (!this.disposed) this.callbacks.onMemoryCandidateReviewed?.(candidate);
      return replacement
        ? "選んだ記憶を更新しました。"
        : result.created
          ? "承認した内容を長期記憶へ追加しました。"
          : "同じ内容がすでに保存されています。";
    });
    return true;
  }

  public deletePersistentMemory(memoryId: string, expectedRevision?: number): boolean {
    if (!isMemoryId(memoryId) || !this.canMutateMemory()) return false;
    void this.performMemoryMutation(
      (signal) => this.gateway.deleteMemory(memoryId, signal, expectedRevision),
      "長期記憶を1件削除しました。",
    );
    return true;
  }

  public clearPersistentMemories(): boolean {
    if (!this.canMutateMemory()) return false;
    void this.performMemoryMutation(
      (signal) => this.gateway.clearMemories(signal),
      "長期記憶をすべて削除しました。",
    );
    return true;
  }

  public refreshPersistentMemories(): boolean {
    if (!this.canMutateMemory()) return false;
    void this.performMemoryMutation(async () => undefined);
    return true;
  }

  public dispose(): void {
    this.connectionController?.abort();
    this.disposed = true;
    this.requestController?.abort();
    this.requestController = null;
    this.speechOutput?.dispose();
    this.clearIdleTimer();
  }

  private async performSend(message: string, responseStyle: ResponseStyle, options: DialogueOptions): Promise<void> {
    const usesLocalAdaptation = options.adaptive_context === true || options.use_persistent_memory !== false && (
      options.auto_learn_adaptation === true || options.auto_learn_behavior === true
    );
    const startedAt = performance.now();
    this.busy = true;
    this.speechOutput?.stop();
    this.clearIdleTimer();
    this.callbacks.onClearError();
    this.callbacks.onDiscardPartialAssistantMessage?.();
    this.callbacks.onMessage("user", message);
    this.callbacks.onBusyChange(true);
    this.callbacks.onCharacterState("thinking");

    const controller = new AbortController();
    this.requestController = controller;
    let partialReply = "";
    let firstTextObserved = false;
    let responseFinalized = false;
    let responseInvalidated = false;
    const streamingSpeech = resolveStreamingSpeech(this.gateway, this.speechOutput);
    const reportSpeechStarted = (): void => {
      if (this.disposed || responseInvalidated) return;
      this.callbacks.onResponseTiming?.(
        "speech-start",
        Math.max(0, Math.round(performance.now() - startedAt)),
      );
      if (!responseFinalized) this.callbacks.onCharacterState("speaking");
    };
    streamingSpeech?.beginStreaming(reportSpeechStarted);
    const receiveTextDelta = (delta: string): void => {
      if (!delta || this.disposed || this.cancelRequested || controller.signal.aborted
        || this.requestController !== controller) return;
      partialReply += delta;
      if (!firstTextObserved) {
        firstTextObserved = true;
        this.callbacks.onResponseTiming?.(
          "first-text",
          Math.max(0, Math.round(performance.now() - startedAt)),
        );
      }
      this.callbacks.onPartialAssistantMessage?.(partialReply);
      streamingSpeech?.appendStreamingText(delta);
    };
    try {
      const response = this.gateway.streamMessage
        ? await this.gateway.streamMessage(
            message,
            this.sessionId,
            responseStyle,
            receiveTextDelta,
            controller.signal,
            options,
            (cue) => {
              if (!this.disposed && !this.cancelRequested && !controller.signal.aborted
                && this.requestController === controller) streamingSpeech?.appendStreamingCue?.(cue);
            },
            streamingSpeech?.setSpeechCadence && ((gapMs, adjustment) => {
              if (!this.disposed && !this.cancelRequested && this.requestController === controller && !controller.signal.aborted) {
                if (adjustment && usesLocalAdaptation) streamingSpeech.setSpeechCadence?.(gapMs, adjustment);
                else if (gapMs > 0) streamingSpeech.setSpeechCadence?.(gapMs);
              }
            }),
            (policy) => {
              if (!firstTextObserved && !this.disposed && !this.cancelRequested && !controller.signal.aborted
                && this.requestController === controller && usesLocalAdaptation) {
                this.callbacks.onTurnStagePolicy?.(policy);
              }
            },
          )
        : await this.gateway.sendMessage(
            message,
            this.sessionId,
            responseStyle,
            controller.signal,
            options,
      );
      if (this.disposed) return;
      if (this.cancelRequested && await this.finishCancellation()) return;
      if (!firstTextObserved) receiveTextDelta(response.reply);
      responseFinalized = true;
      const textCompleteMs = Math.max(0, Math.round(performance.now() - startedAt));
      this.callbacks.onLatency?.(textCompleteMs);
      this.callbacks.onResponseTiming?.("text-complete", textCompleteMs);
      this.callbacks.onMemoryChange?.(response.memory_turns, response.memory_max_turns);
      this.callbacks.onSummaryChange?.(response.session_summary_available);
      this.callbacks.onAIContext?.(response.ai_context ?? null);
      if (response.memory_candidate) this.callbacks.onMemoryCandidate?.(response.memory_candidate);
      if (this.callbacks.onCompleteAssistantMessage) {
        this.callbacks.onCompleteAssistantMessage(response.reply);
      } else {
        this.callbacks.onMessage("assistant", response.reply);
      }
      if (response.saved_memory) {
        try {
          await this.loadPersistentMemories(controller.signal);
          this.callbacks.onMemoryNotice?.("明示された内容を、この端末の長期記憶へ保存しました。");
        } catch (error: unknown) {
          this.callbacks.onError(`長期記憶は保存されましたが、一覧を更新できませんでした。${this.getPublicError(error)}`);
        }
      }
      if (response.learning_notice) {
        this.callbacks.onMemoryNotice?.(response.learning_notice);
        // A missing refresh never makes a successful turn appear unsent.
        void this.loadPersistentMemories(controller.signal).catch(() => undefined);
      }
      if (this.cancelRequested && await this.finishCancellation()) return;
      this.callbacks.onContinuityChange?.(response.continuity);
      this.callbacks.onTurnCommitted?.(response, message);
      this.callbacks.onCharacterState(performanceEmotionToState(response.performance.emotion));
      this.callbacks.onPerformancePlan?.(response.performance);
      if (this.speechOutput) {
        if (streamingSpeech) {
          streamingSpeech.completeStreaming(response.reply, response.performance);
        } else {
          this.speechOutput.speak(response.reply, response.performance, reportSpeechStarted);
        }
      } else {
        const displayMs = Math.min(7000, Math.max(2800, response.reply.length * 55));
        this.idleTimer = globalThis.setTimeout(() => {
          if (!this.disposed && !this.busy) this.callbacks.onCharacterState("idle");
        }, displayMs);
      }
    } catch (error: unknown) {
      if (this.disposed) return;
      responseInvalidated = !responseFinalized;
      if (!responseFinalized && error instanceof DialogueApiError && error.code === "dialogue_cancelled") {
        // A server terminal explicitly says this turn did not commit. It also
        // settles a concurrent manual stop whose acknowledgement may be late.
        this.resetAfterCancellation();
        if (!this.cancelRequested) this.callbacks.onRejectedDraft?.(message);
        this.callbacks.onCancelled?.();
        return;
      }
      if (this.cancelRequested) {
        const cancelled = await this.finishCancellation();
        if (cancelled) return;
      }
      streamingSpeech?.discard(true);
      this.callbacks.onDiscardPartialAssistantMessage?.();
      let messageForUser = this.getPublicError(error);
      if (!responseFinalized && error instanceof DialogueApiError && error.code && UNCERTAIN_CONNECTION.has(error.code)) {
        this.health = null;
        messageForUser = "返答を受け取れませんでした。送信済みか確認できないため、自動では送り直しません。";
        this.callbacks.onConnectionChange(null, messageForUser);
      }
      if (!responseFinalized && error instanceof DialogueApiError && rejectedBeforeCommit(error.code)) {
        this.callbacks.onRejectedDraft?.(message);
        if (error.code === "dialogue_provider_changed") {
          this.health = null;
          this.callbacks.onConnectionChange(null, messageForUser);
        } else if (this.health && (error.code === "local_engine_offline" || error.code === "local_model_missing")) {
          this.health = { ...this.health, status: "configuration_error", message: messageForUser };
          this.callbacks.onConnectionChange(this.health);
        }
      }
      this.callbacks.onError(messageForUser);
      this.callbacks.onCharacterState("error");
      this.idleTimer = globalThis.setTimeout(() => {
        if (!this.disposed && !this.busy) this.callbacks.onCharacterState("idle");
      }, 5000);
    } finally {
      if (this.requestController === controller) this.requestController = null;
      this.busy = false;
      this.cancelRequested = false;
      this.cancellationRequest = null;
      if (!this.disposed) this.callbacks.onBusyChange(false);
    }
  }

  private async finishCancellation(): Promise<boolean> {
    try {
      const response = await this.cancellationRequest;
      if (this.disposed) return true;
      if (response?.cancelled) {
        this.callbacks.onCancelled?.();
        this.resetAfterCancellation();
        return true;
      }
      this.cancelRequested = false;
      this.callbacks.onMemoryNotice?.("応答は既に完了していたため、停止せず表示します。");
      this.callbacks.onCharacterState("thinking");
      return false;
    } catch (error: unknown) {
      if (!this.disposed) {
        this.callbacks.onError(`Backendへ停止を通知できませんでした。${this.getPublicError(error)}`);
        this.resetAfterCancellation();
      }
      return true;
    }
  }

  private resetAfterCancellation(): void {
    if (this.speechOutput?.discard) {
      this.speechOutput.discard(true);
    } else {
      this.speechOutput?.stop();
    }
    this.clearIdleTimer();
    this.callbacks.onDiscardPartialAssistantMessage?.();
    this.callbacks.onCharacterState("idle");
  }

  private async performReset(): Promise<void> {
    this.busy = true;
    this.speechOutput?.stop();
    this.clearIdleTimer();
    this.callbacks.onClearError();
    this.callbacks.onBusyChange(true);

    const controller = new AbortController();
    const previousSessionId = this.sessionId;
    this.requestController = controller;
    try {
      await this.gateway.resetSession(previousSessionId, controller.signal);
      if (this.disposed) return;
      this.sessionId = this.createSessionId();
      this.callbacks.onConversationReset?.();
      this.callbacks.onMemoryChange?.(0, this.health?.session_memory_max_turns ?? 10);
      this.callbacks.onSummaryChange?.(false);
      this.callbacks.onCharacterState("idle");
    } catch (error: unknown) {
      if (this.disposed) return;
      this.callbacks.onError(this.getPublicError(error));
      this.callbacks.onCharacterState("error");
    } finally {
      if (this.requestController === controller) this.requestController = null;
      this.busy = false;
      if (!this.disposed) this.callbacks.onBusyChange(false);
    }
  }

  private canMutateMemory(): boolean {
    if (this.busy || this.memoryBusy || this.disposed || this.connectionController) return false;
    if (this.health?.persistent_memory_enabled !== true) {
      this.callbacks.onError("Backendへ接続できていないため、長期記憶を変更できません。");
      return false;
    }
    return true;
  }

  private async performMemoryMutation(
    mutation: (signal: AbortSignal) => Promise<unknown>,
    notice: string | null = null,
  ): Promise<void> {
    this.memoryBusy = true;
    this.callbacks.onPersistentMemoryBusyChange?.(true);
    this.callbacks.onClearError();
    this.callbacks.onMemoryError?.(null);
    const controller = new AbortController();
    try {
      const result = await mutation(controller.signal);
      if (this.disposed) return;
      const successNotice = notice ?? (typeof result === "string" ? result : null);
      if (successNotice) this.callbacks.onMemoryNotice?.(successNotice);
      try {
        await this.loadPersistentMemories(controller.signal);
      } catch (error: unknown) {
        if (!this.disposed) this.reportMemoryError(
          successNotice ? "保存済みの記憶一覧を更新できませんでした。「再読込」をお試しください。" : this.getPublicError(error),
        );
      }
    } catch (error: unknown) {
      if (!this.disposed) this.reportMemoryError(this.getPublicError(error));
    } finally {
      this.memoryBusy = false;
      if (!this.disposed) this.callbacks.onPersistentMemoryBusyChange?.(false);
    }
  }

  private reportMemoryError(message: string): void {
    if (this.callbacks.onMemoryError) this.callbacks.onMemoryError(message);
    else this.callbacks.onError(message);
  }

  private async loadPersistentMemories(signal?: AbortSignal): Promise<void> {
    const response = await this.gateway.listMemories(signal);
    if (!this.disposed) this.callbacks.onPersistentMemoriesChange?.(response.items);
  }

  private getPublicError(error: unknown): string {
    if (error instanceof DialogueApiError) {
      return error.requestId ? `${error.message}（Request ID: ${error.requestId}）` : error.message;
    }
    return "対話処理で予期しないエラーが発生しました。";
  }

  private clearIdleTimer(): void {
    if (this.idleTimer !== null) globalThis.clearTimeout(this.idleTimer);
    this.idleTimer = null;
  }
}

interface StreamingSpeechOutput {
  readonly beginStreaming: (onStarted?: () => void) => void;
  readonly appendStreamingText: (delta: string) => void;
  readonly appendStreamingCue?: (cue: SpeechStageCue) => void;
  readonly setSpeechCadence?: (gapMs: number, adjustment?: SpeechRateAdjustment) => void;
  readonly completeStreaming: (finalText: string, performance?: PerformancePlan) => void;
  readonly discard: (announce?: boolean) => void;
}

function resolveStreamingSpeech(
  gateway: DialogueGateway,
  speechOutput: SpeechOutput | null,
): StreamingSpeechOutput | null {
  if (
    !gateway.streamMessage ||
    !speechOutput?.beginStreaming ||
    !speechOutput.appendStreamingText ||
    !speechOutput.completeStreaming ||
    !speechOutput.discard
  ) {
    return null;
  }
  return {
    beginStreaming: (onStarted) => speechOutput.beginStreaming?.(onStarted),
    appendStreamingText: (delta) => speechOutput.appendStreamingText?.(delta),
    appendStreamingCue: (cue) => speechOutput.appendStreamingCue?.(cue),
    ...(speechOutput.setSpeechCadence && { setSpeechCadence: (...args) => speechOutput.setSpeechCadence?.(...args) }),
    completeStreaming: (finalText, performance) => speechOutput.completeStreaming?.(finalText, performance),
    discard: (announce) => speechOutput.discard?.(announce),
  };
}

function defaultSessionIdFactory(): string {
  return globalThis.crypto.randomUUID().replaceAll("-", "");
}

function isMemoryId(value: string): boolean {
  return /^[a-f0-9]{32}$/.test(value);
}
